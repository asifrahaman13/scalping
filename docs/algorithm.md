# Smart Money Concept (SMC) Trading Algorithm

A microservices-based trading system implementing Smart Money Concept analysis for cryptocurrency futures trading on CoinDCX.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [Service A: Direction Determination](#service-a-direction-determination)
   - [Swing Point Detection Algorithm](#swing-point-detection-algorithm)
   - [Directional Trend Delta (DTD) Algorithm](#directional-trend-delta-dtd-algorithm)
   - [Swing Filtering by Market Direction](#swing-filtering-by-market-direction)
3. [Service B: Liquidation Zone Identification](#service-b-liquidation-zone-identification)
   - [POI Zone Creation Algorithm](#poi-zone-creation-algorithm)
   - [Break of Structure (BOS) Detection](#break-of-structure-bos-detection)
   - [Fair Value Gap (FVG) Detection](#fair-value-gap-fvg-detection)
4. [Service C: Trade Execution](#service-c-trade-execution)
   - [Reversal Pattern Detection](#reversal-pattern-detection)
   - [Execution by Market Type](#execution-by-market-type)
   - [Risk Management and Position Sizing](#risk-management-and-position-sizing)
5. [Core Modules Reference](#core-modules-reference)
6. [Configuration Reference](#configuration-reference)
7. [Data Flow and Pipeline](#data-flow-and-pipeline)

---

## Architecture Overview

The system consists of three independent microservices communicating via Redis:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                              MARKET DATA (CoinDCX API)                          │
│                                  Real-time OHLCV                                │
└─────────────────────────────────────────────────────────────────────────────────┘
                                        │
         ┌──────────────────────────────┼──────────────────────────────┐
         │                              │                              │
         ▼                              ▼                              ▼
┌─────────────────────┐     ┌─────────────────────┐     ┌─────────────────────┐
│   SERVICE A         │     │   SERVICE B         │     │   SERVICE C         │
│   Direction         │────▶│   Liquidation       │────▶│   Execution         │
│                     │     │                     │     │                     │
│ • Configurable      │     │ • Configurable      │     │ • Configurable      │
│   timeframe candles │     │   timeframe candles │     │   execution         │
│ • N candle window   │     │ • POI zones         │     │   timeframe candles │
│ • DTD algorithm     │     │ • FVG detection     │     │ • Pattern detection │
│ • Configurable      │     │ • Configurable      │     │ • Order execution   │
│   interval          │     │   interval          │     │ • Configurable      │
│                     │     │                     │     │   interval          │
└─────────────────────┘     └─────────────────────┘     └─────────────────────┘
         │                           │                           │
         └───────────────────────────┴───────────────────────────┘
                                     │
                              ┌──────┴──────┐
                              │    Redis    │
                              │   Pub/Sub   │
                              └─────────────┘
                                     │
                              ┌──────┴──────┐
                              │   MongoDB   │
                              │ Trade Store │
                              └─────────────┘
```

### Service Responsibilities

| Service | Timeframe | Interval | Input | Output |
|---------|-----------|----------|-------|--------|
| **A: Direction** | Configurable (default: 4h) | Configurable (default: 10 min) | Raw candles | Direction + Filtered swings |
| **B: Liquidation** | Configurable (default: 4h) | Configurable (default: 10 min) | Direction data | POI zones + FVG zones |
| **C: Execution** | Configurable (default: 15m) | Configurable (default: 3 min) | POI zones | Trade orders |

---

## Service A: Direction Determination

**File**: `src/bot/services/smart_money/service_a_direction.py`

**Purpose**: Analyzes market structure to determine trend direction (bullish, bearish, or ranged) and filters swing points accordingly.

### Swing Point Detection Algorithm

**File**: `src/bot/core/swing_analysis.py` → `find_swing_points()`

A swing point is a local extremum in price action. The algorithm identifies:

- **Swing High**: A candle whose high is greater than all candles within the lookback period on BOTH sides
- **Swing Low**: A candle whose low is less than all candles within the lookback period on BOTH sides

#### Algorithm Pseudocode

```python
def find_swing_points(df, lookback=3):
    """
    Find swing highs and swing lows in OHLCV data.
    
    Parameters:
        df: DataFrame with columns ['open', 'high', 'low', 'close', 'volume']
        lookback: Number of candles to check on each side (default: 3)
    
    Returns:
        Tuple of (swing_highs, swing_lows)
        Each is a list of (candle_index, price) tuples
    """
    swing_highs = []
    swing_lows = []
    
    # Need at least (lookback * 2 + 1) candles
    # Example: lookback=3 means we check 3 candles before and 3 after = 7 total
    if len(df) < lookback * 2 + 1:
        return swing_highs, swing_lows
    
    # Iterate through candles (excluding first and last 'lookback' candles)
    for i in range(lookback, len(df) - lookback):
        current_candle = df.iloc[i]
        
        # CHECK FOR SWING HIGH
        is_swing_high = True
        for j in range(-lookback, lookback + 1):
            if j != 0:  # Skip current candle
                neighbor_high = df.iloc[i + j]['high']
                if current_candle['high'] < neighbor_high:
                    is_swing_high = False
                    break
        
        if is_swing_high:
            swing_highs.append((i, current_candle['high']))
        
        # CHECK FOR SWING LOW
        is_swing_low = True
        for j in range(-lookback, lookback + 1):
            if j != 0:  # Skip current candle
                neighbor_low = df.iloc[i + j]['low']
                if current_candle['low'] > neighbor_low:
                    is_swing_low = False
                    break
        
        if is_swing_low:
            swing_lows.append((i, current_candle['low']))
    
    return swing_highs, swing_lows
```

#### Visual Example

```
Price
  │
  │    ┌──┐ Swing High (higher than 3 candles on each side)
  │   ╱    ╲
  │  ╱      ╲          ┌──┐
  │ ╱        ╲        ╱    ╲
  │╱          ╲      ╱      ╲
  │            ╲    ╱        ╲
  │             ╲  ╱          ╲
  │              ╲╱            ╲
  │              Swing Low      ╲
  │              (lower than     ╲
  │               3 candles       ╲
  │               on each side)
  └───────────────────────────────────▶ Time
     [1][2][3][4][5][6][7][8][9][10]
                 ▲
                 Swing Low at index 4
```

---

### Directional Trend Delta (DTD) Algorithm

**File**: `src/bot/core/swing_analysis.py` → `analyze_market_structure()`

The DTD algorithm measures the rate of price change normalized per hour to classify market direction.

#### Core Concept

Instead of counting patterns (HH/HL/LL/LH), DTD measures the **slope** of price movement:

- **Positive slope** → Price is trending up → BULLISH
- **Negative slope** → Price is trending down → BEARISH
- **Near-zero slope** → Price is flat → RANGED

#### Algorithm Steps

```
┌────────────────────────────────────────────────────────────────────────────────┐
│ STEP 1: DETECT RAW SWING POINTS                                                │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│   Input: N candles of configurable timeframe data (configured via              │
│          redis.validation_candles and redis.analysis_timeframe)              │
│   Output: List of swing_highs, List of swing_lows                              │
│                                                                                │
│   swing_highs = [(idx1, price1), (idx2, price2), ...]                          │
│   swing_lows = [(idx1, price1), (idx2, price2), ...]                           │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       ▼
┌────────────────────────────────────────────────────────────────────────────────┐
│ STEP 2: DEFINE STRUCTURE BOUNDARIES                                            │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│   Start Point = FIRST swing low (earliest in time)                             │
│   End Point = LAST swing high (most recent)                                    │
│                                                                                │
│   start_index, start_price = swing_lows[0]                                     │
│   end_index, end_price = swing_highs[-1]                                       │
│                                                                                │
│   candle_span = end_index - start_index                                        │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       ▼
┌────────────────────────────────────────────────────────────────────────────────┐
│ STEP 3: CALCULATE DTD PER CANDLE                                               │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│   price_change_percent = (end_price - start_price) / start_price × 100         │
│   delta_per_candle = price_change_percent / candle_span                        │
│                                                                                │
│   Example:                                                                     │
│   - start_price = 0.0669, end_price = 0.0830                                   │
│   - candle_span = 107 - 8 = 99 candles                                         │
│   - price_change = (0.0830 - 0.0669) / 0.0669 × 100 = 24.07%                   │
│   - delta_per_candle = 24.07% / 99 = 0.2432% per candle                        │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       ▼
┌────────────────────────────────────────────────────────────────────────────────┐
│ STEP 4: CONVERT TO PER-HOUR RATE                                               │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│   delta_per_hour = delta_per_candle / candle_time_hours                        │
│                                                                                │
│   The candle_time_hours is configured via redis.candle_time_hours            │
│   and matches the analysis timeframe. Examples:                                │
│   - 15m candles: candle_time_hours = 0.25                                      │
│   - 30m candles: candle_time_hours = 0.5                                      │
│   - 1h candles: candle_time_hours = 1.0                                        │
│   - 4h candles: candle_time_hours = 4.0                                        │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       ▼
┌────────────────────────────────────────────────────────────────────────────────┐
│ STEP 5: CLASSIFY DIRECTION                                                     │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│   threshold = 0.05% per hour (configurable: dtd_threshold_per_hour)            │
│                                                                                │
│   if delta_per_hour >= +threshold:                                             │
│       direction = "bullish"                                                    │
│   elif delta_per_hour <= -threshold:                                           │
│       direction = "bearish"                                                    │
│   else:                                                                        │
│       direction = "ranged"                                                     │
│                                                                                │
│   Example: 0.4864% >= 0.05% → BULLISH                                          │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Mathematical Formulas

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                         DTD CALCULATION FORMULAS                                │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│   price_change_percent = ((end_price - start_price) / start_price) × 100       │
│                                                                                 │
│   delta_per_candle = price_change_percent / (end_index - start_index)          │
│                                                                                 │
│   delta_per_hour = delta_per_candle / candle_time_hours                        │
│                                                                                 │
│   ┌─────────────────────────────────────────────────────────────────────────┐   │
│   │ Combined Formula:                                                       │   │
│   │                                                                         │   │
│   │              (end_price - start_price)         100                      │   │
│   │ DTD/hour = ─────────────────────────────── × ──────────────────         │   │
│   │                   start_price               candle_span × candle_hours  │   │
│   │                                                                         │   │
│   └─────────────────────────────────────────────────────────────────────────┘   │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

#### Configuration Parameters

| Parameter | Config Path | Default | Description |
|-----------|-------------|---------|-------------|
| `candle_time_hours` | `redis.candle_time_hours` | 4.0 | Duration of one candle in hours (matches analysis_timeframe) |
| `dtd_threshold_per_hour` | `redis.dtd_threshold_per_hour` | 0.005 | Minimum % change per hour for trend classification |
| `min_swing_count` | `redis.min_swing_count` | 2 | Min valid swing highs AND lows required for bullish/bearish |
| `validation_candles` | `redis.validation_candles` | 70 | Number of candles to analyze (N candles × timeframe duration) |
| `analysis_timeframe` | `redis.analysis_timeframe` | "4h" | Timeframe for market structure analysis (Service A & B) |

#### Minimum Swing Count Validation

After applying directional filtering, the market is **downgraded to RANGED** if:
- Less than `min_swing_count` valid swing highs, OR
- Less than `min_swing_count` valid swing lows

This ensures that a trend classification has enough structural confirmation.

#### Trend Exhaustion Filter

After passing the minimum swing count, the trend is checked for exhaustion:

**BULLISH Exhaustion Check:**
```
first_high = filtered_highs[0].price
last_high = filtered_highs[-1].price
trend_range = last_high - first_high
exhaustion_level = last_high - (trend_range × 0.4)

For each candle AFTER last_high:
    if candle.low < exhaustion_level:
        → DOWNGRADE TO RANGED (trend exhausted)
```

**BEARISH Exhaustion Check:**
```
first_low = filtered_lows[0].price
last_low = filtered_lows[-1].price
trend_range = first_low - last_low
exhaustion_level = last_low + (trend_range × 0.4)

For each candle AFTER last_low:
    if candle.high > exhaustion_level:
        → DOWNGRADE TO RANGED (trend exhausted)
```

| Parameter | Config Path | Default | Description |
|-----------|-------------|---------|-------------|
| `trend_exhaustion_threshold` | `redis.trend_exhaustion_threshold` | 0.4 | 40% retracement = trend exhausted |

#### Real-World Examples

**Example 1: BULLISH Market**
```
Symbol: HOLOUSDT
Start: 0.0669 at candle index 8
End: 0.0830 at candle index 107
Candle span: 99 candles

Price change: (0.0830 - 0.0669) / 0.0669 × 100 = 24.07%
Delta per candle: 24.07% / 99 = 0.2432%
Delta per hour: 0.2432% / 0.5 = 0.4864%

Classification: 0.4864% >= 0.05% → BULLISH ✓
```

**Example 2: RANGED Market**
```
Symbol: LUMIAUSDT
Start: 0.1061 at candle index 21
End: 0.1085 at candle index 114
Candle span: 93 candles

Price change: (0.1085 - 0.1061) / 0.1061 × 100 = 2.26%
Delta per candle: 2.26% / 93 = 0.0243%
Delta per hour: 0.0243% / 0.5 = 0.0486%

Classification: 0.0486% < 0.05% → RANGED ✓
```

**Example 3: BEARISH Market**
```
Symbol: XYZUSDT
Start: 0.5000 at candle index 5
End: 0.4200 at candle index 100
Candle span: 95 candles

Price change: (0.4200 - 0.5000) / 0.5000 × 100 = -16.00%
Delta per candle: -16.00% / 95 = -0.1684%
Delta per hour: -0.1684% / 0.5 = -0.3368%

Classification: -0.3368% <= -0.05% → BEARISH ✓
```

---

### Swing Filtering by Market Direction

**File**: `src/bot/core/swing_analysis.py` → `apply_bullish_criteria()`, `apply_bearish_criteria()`

After determining the market direction, swing points are filtered to identify **significant** levels:

| Direction | Filtering Applied | Valid Highs | Valid Lows |
|-----------|-------------------|-------------|------------|
| **BULLISH** | Yes | Higher Highs (each > ALL previous) | Unbroken lows (no subsequent break) |
| **BEARISH** | Yes | Unbroken highs (no subsequent break) | Lower Lows (each < ALL previous) |
| **RANGED** | No | Raw swings (all detected) | Raw swings (all detected) |

#### Bullish Market Filtering

```python
def apply_bullish_criteria(df, swing_highs, swing_lows):
    """
    Filter swings for bullish market structure.
    
    BULLISH HIGHS RULE:
    - A swing high is valid if NO PREVIOUS swing high is higher
    - This ensures we're tracking Higher Highs (HH) pattern
    - Each valid high must be the highest seen so far
    
    BULLISH LOWS RULE:
    - A swing low is valid if NO SUBSEQUENT candle broke below it
    - This ensures the low represents unbroken support
    - These are Higher Lows (HL) that haven't been violated
    """
    bullish_highs = []
    bullish_lows = []
    
    # FILTER HIGHS: Each must be higher than ALL previous swing highs
    for i, (idx, price) in enumerate(swing_highs):
        is_valid = True
        for j in range(i):  # Check all previous swing highs
            if swing_highs[j][1] > price:  # Previous high is higher
                is_valid = False
                break
        if is_valid:
            bullish_highs.append((idx, price))
    
    # FILTER LOWS: Must not be broken by any subsequent candle
    for idx, price in swing_lows:
        unbroken = True
        for check_idx in range(idx + 1, len(df)):  # Check all subsequent candles
            if df.iloc[check_idx]['low'] < price:  # Low was broken
                unbroken = False
                break
        if unbroken:
            bullish_lows.append((idx, price))
    
    return bullish_highs, bullish_lows
```

**Visual Explanation - Bullish Filtering**:

```
Price                                              
  │                                           ✓ Valid HH (highest so far)
  │                                          ╱╲
  │                               ✓ Valid HH╱  ╲
  │                              ╱╲        ╱    ╲
  │                    ✓ Valid ╱  ╲      ╱      ╲
  │           ✓ Valid ╱╲     ╱    ╲    ╱        ╲
  │          ╱╲     ╱  ╲   ╱      ╲  ╱          ╲
  │         ╱  ╲   ╱    ╲ ╱ ✗     ╲╱            ╲
  │        ╱    ╲ ╱      ╲ Lower                 ╲
  │       ╱      ╲        than                    ╲
  │      ╱       ╲        previous                 ╲
  │     ╱    ✓ Unbroken support                     ╲
  │    ╱     (no subsequent candle broke below)      ╲
  │   ╱                                               ╲
  └───────────────────────────────────────────────────────▶ Time

  Legend:
  ✓ Valid - Included in filtered swings
  ✗ Invalid - Excluded (not Higher High)
```

#### Bearish Market Filtering

```python
def apply_bearish_criteria(df, swing_highs, swing_lows):
    """
    Filter swings for bearish market structure.
    
    BEARISH HIGHS RULE:
    - A swing high is valid if NO SUBSEQUENT candle broke above it
    - This ensures the high represents unbroken resistance
    - These are Lower Highs (LH) that haven't been violated
    
    BEARISH LOWS RULE:
    - A swing low is valid if NO PREVIOUS swing low is lower
    - This ensures we're tracking Lower Lows (LL) pattern
    - Each valid low must be the lowest seen so far
    """
    bearish_highs = []
    bearish_lows = []
    
    # FILTER HIGHS: Must not be broken by any subsequent candle
    for idx, price in swing_highs:
        unbroken = True
        for check_idx in range(idx + 1, len(df)):  # Check all subsequent candles
            if df.iloc[check_idx]['high'] > price:  # High was broken
                unbroken = False
                break
        if unbroken:
            bearish_highs.append((idx, price))
    
    # FILTER LOWS: Each must be lower than ALL previous swing lows
    for i, (idx, price) in enumerate(swing_lows):
        is_valid = True
        for j in range(i):  # Check all previous swing lows
            if swing_lows[j][1] < price:  # Previous low is lower
                is_valid = False
                break
        if is_valid:
            bearish_lows.append((idx, price))
    
    return bearish_highs, bearish_lows
```

**Visual Explanation - Bearish Filtering**:

```
Price
  │  ╲
  │   ╲    ✓ Unbroken resistance
  │    ╲  ╱╲  (no subsequent candle broke above)
  │     ╲╱  ╲                    ✗ Broken
  │          ╲    ✓ Unbroken   ╱╲   later
  │           ╲  ╱╲           ╱  ╲
  │            ╲╱  ╲         ╱    ╲
  │                 ╲       ╱      ╲
  │                  ╲     ╱        ╲
  │                   ╲   ╱ ✗ Not    ╲ ✓ Valid LL
  │                    ╲ ╱  lowest    ╲  (lowest so far)
  │                     ╲    yet       ╲
  │                    ╱╲               ╲
  │                   ╱  ╲               ╲
  │            ✓ Valid LL                 ╲
  │            (lowest so far)
  └───────────────────────────────────────────▶ Time

  Legend:
  ✓ Valid - Included in filtered swings
  ✗ Invalid - Excluded
```

---

### Redis Output from Service A

Service A publishes direction data with key format: `smc:direction:{symbol}`

```json
{
  "symbol": "BTCUSDT",
  "direction": "bullish",
  "timestamp": "2026-01-25T12:00:00Z",
  "timeframe": "4h",
  "candles_analyzed": 70,
  "filtered_highs": [
    {"index": 10, "price": 42500.0},
    {"index": 25, "price": 43200.0},
    {"index": 45, "price": 44100.0}
  ],
  "filtered_lows": [
    {"index": 15, "price": 41800.0},
    {"index": 30, "price": 42100.0}
  ],
  "last_candle": {
    "timestamp": "2026-01-25T12:00:00",
    "open": 44000.0,
    "high": 44150.0,
    "low": 43950.0,
    "close": 44100.0,
    "volume": 1250.5
  }
}
```

---

## Service B: Liquidation Zone Identification

**File**: `src/bot/services/smart_money/service_b_liquidation.py`

**Purpose**: Identifies Point of Interest (POI) zones where smart money is likely to place orders.

### POI Zone Creation Algorithm

**File**: `src/bot/core/poi_zones.py` → `create_poi_zones_from_swings()`

POI zones are price ranges derived from swing candles where institutional orders are likely concentrated.

#### Zone Selection Logic

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                           POI ZONE SELECTION                                   │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  1. RESISTANCE ZONES (from swing highs):                                       │
│     - Sort all swing highs by PRICE (descending - highest first)               │
│     - Select TOP N (default: 2) highest swing highs                            │
│     - Create resistance zone from each candle                                  │
│                                                                                │
│  2. SUPPORT ZONES (from swing lows):                                           │
│     - Sort all swing lows by PRICE (ascending - lowest first)                  │
│     - Select BOTTOM N (default: 2) lowest swing lows                           │
│     - Create support zone from each candle                                     │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Zone Boundary Calculation by Direction

The zone boundaries differ based on market direction:

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    BULLISH / BEARISH MARKETS                                   │
│                    (Full Candle Range Zones)                                   │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  Resistance Zone:                         Support Zone:                        │
│                                                                                │
│      zone_high = candle.high                  zone_high = candle.high          │
│           ┌─────────────┐                          ┌─────────────┐             │
│           │  UPPER WICK │                          │             │             │
│           ├─────────────┤                          │    BODY     │             │
│           │             │                          │             │             │
│           │    BODY     │                          ├─────────────┤             │
│           │             │                          │  LOWER WICK │             │
│           ├─────────────┤                          └─────────────┘             │
│           │  LOWER WICK │                      zone_low = candle.low           │
│           └─────────────┘                                                      │
│      zone_low = candle.low                                                     │
│                                                                                │
│  Full candle range provides wider zones for trending markets                   │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘

┌────────────────────────────────────────────────────────────────────────────────┐
│                         RANGED MARKETS                                         │
│                    (Wick-Only Precision Zones)                                 │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  Resistance Zone (Upper Wick):            Support Zone (Lower Wick):           │
│                                                                                │
│      zone_high = candle.high                                                   │
│           ┌─────────────┐                          ┌─────────────┐             │
│           │  UPPER WICK │ ← Resistance             │             │             │
│           │  zone_low = │   Zone                   │    BODY     │             │
│           │  max(O, C)  │                          │             │             │
│           ├═════════════┤                          ├═════════════┤             │
│           │             │                          │  min(O, C)  │ ← Support   │
│           │    BODY     │                          │  = zone_high│   Zone      │
│           │             │                          │  LOWER WICK │             │
│           ├─────────────┤                          └─────────────┘             │
│           │  LOWER WICK │                      zone_low = candle.low           │
│           └─────────────┘                                                      │
│                                                                                │
│  Wick-only zones are tighter, representing precise rejection areas             │
│                                                                                │
│  RATIONALE:                                                                    │
│  - Upper wick = Area where SELLERS rejected higher prices                      │
│  - Lower wick = Area where BUYERS rejected lower prices                        │
│  - In ranged markets, these wick areas are more significant                    │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Algorithm Implementation

```python
def create_poi_zones_from_swings(
    df,
    swing_highs,        # List of (index, price) tuples
    swing_lows,         # List of (index, price) tuples
    max_resistance_zones=2,
    max_support_zones=2,
    direction="ranged"
):
    """
    Create POI zones from swing candles.
    
    Zone boundaries depend on market direction:
    - Bullish/Bearish: Full candle range [low, high]
    - Ranged: Wick ranges only
      - Resistance: [max(open, close), high] (upper wick)
      - Support: [low, min(open, close)] (lower wick)
    """
    poi_zones = []
    use_wick_zones = (direction == "ranged")
    
    # RESISTANCE ZONES from highest swing highs
    if swing_highs:
        # Sort by price descending, take top N
        sorted_highs = sorted(swing_highs, key=lambda x: x[1], reverse=True)
        top_highs = sorted_highs[:max_resistance_zones]
        
        for swing_idx, swing_price in top_highs:
            candle = df.iloc[swing_idx]
            
            if use_wick_zones:
                # Ranged: Upper wick range [body_top, high]
                body_top = max(candle['open'], candle['close'])
                zone_low = body_top
                zone_high = candle['high']
            else:
                # Trending: Full candle range [low, high]
                zone_low = candle['low']
                zone_high = candle['high']
            
            poi_zones.append({
                "swing_idx": swing_idx,
                "swing_price": swing_price,
                "zone_type": "resistance",
                "zone_low": zone_low,
                "zone_high": zone_high
            })
    
    # SUPPORT ZONES from lowest swing lows
    if swing_lows:
        # Sort by price ascending, take bottom N
        sorted_lows = sorted(swing_lows, key=lambda x: x[1])
        bottom_lows = sorted_lows[:max_support_zones]
        
        for swing_idx, swing_price in bottom_lows:
            candle = df.iloc[swing_idx]
            
            if use_wick_zones:
                # Ranged: Lower wick range [low, body_bottom]
                body_bottom = min(candle['open'], candle['close'])
                zone_low = candle['low']
                zone_high = body_bottom
            else:
                # Trending: Full candle range [low, high]
                zone_low = candle['low']
                zone_high = candle['high']
            
            poi_zones.append({
                "swing_idx": swing_idx,
                "swing_price": swing_price,
                "zone_type": "support",
                "zone_low": zone_low,
                "zone_high": zone_high
            })
    
    return poi_zones
```

---

### Break of Structure (BOS) Detection

A Break of Structure occurs when price closes beyond a swing level, indicating a shift in market momentum.

#### Algorithm

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    BULLISH BREAK OF STRUCTURE                                  │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  Condition: A candle CLOSES ABOVE a swing high level                           │
│             AND the candle is bullish (close > open)                           │
│                                                                                │
│  Result: The candle BEFORE the BOS becomes a POI (support zone)                │
│                                                                                │
│  Price                                                                         │
│    │              ┌───┐ BOS Candle                                             │
│    │              │ ↑ │ (closes above swing high)                              │
│    │   Swing High─┼───┼─────────────────────────                               │
│    │             ╱│   │                                                        │
│    │            ╱ └───┘                                                        │
│    │       ┌───┐ ← POI Candle (support zone)                                   │
│    │       │   │   Candle before BOS                                           │
│    │      ╱└───┘                                                               │
│    │     ╱                                                                     │
│    └───────────────────────────────────────▶ Time                              │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘

┌────────────────────────────────────────────────────────────────────────────────┐
│                    BEARISH BREAK OF STRUCTURE                                  │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  Condition: A candle CLOSES BELOW a swing low level                            │
│             AND the candle is bearish (close < open)                           │
│                                                                                │
│  Result: The candle BEFORE the BOS becomes a POI (resistance zone)             │
│                                                                                │
│  Price                                                                         │
│    │     ╲                                                                     │
│    │      ╲┌───┐                                                               │
│    │       │   │ ← POI Candle (resistance zone)                                │
│    │       └───┘   Candle before BOS                                           │
│    │            ╲┌───┐                                                         │
│    │   Swing Low─┼───┼─────────────────────────                                │
│    │             │ ↓ │ BOS Candle                                              │
│    │             └───┘ (closes below swing low)                                │
│    │                                                                           │
│    └───────────────────────────────────────▶ Time                              │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

---

### Fair Value Gap (FVG) Detection

**File**: `src/bot/core/fvg_analysis.py` → `find_fair_value_gaps()`

An FVG (Fair Value Gap) is a Smart Money Concept that identifies areas of **imbalanced price action** where aggressive institutional buying or selling creates a **gap** in price. These gaps often act as **magnets** where price tends to return to "fill" the imbalance before continuing in the original direction.

---

#### 🔑 Core Concept: The 3-Candle Structure

An FVG is identified using a **3-candle pattern**:

| Candle | Name | Role |
|--------|------|------|
| **C1** | Reference Candle | The candle **2 bars before** the current candle. Its high/low creates the gap boundary. |
| **C2** | Displacement Candle | The candle **1 bar before** current. This is where the aggressive move happens (ignored in gap calculation). |
| **C3** | Confirmation Candle | The **current candle**. Its high/low creates the other gap boundary. C3 becomes the POI. |

**Key Insight**: C2 (the displacement candle) is NOT used in the gap calculation—it's just the aggressive move that creates the gap between C1 and C3.

---

#### 📈 Bullish FVG (Creates Support Zone)

A **Bullish FVG** occurs when aggressive buying (C2) pushes price UP so fast that a gap forms BELOW C3.

**Conditions:**
1. **C2 is bullish**: `C2.close > C2.open` (green displacement candle - the strong up move)
2. **Gap exists BELOW C3**: `C3.low > C1.high` (price jumped UP, leaving a gap below)
3. **Gap size**: `gap_size = C3.low - C1.high` must be ≥ `α × ATR`

**Result**: The POI zone is created from **C3**, with `zone_type = "support"` (price may bounce here on retest)

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                              BULLISH FVG STRUCTURE                                  │
├─────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                     │
│  Price                                                                              │
│    │                                                                                │
│    │                                            ┌──────────┐                        │
│    │                                            │    C3    │ ← Confirmation candle  │
│    │                                            │  (POI)   │   (becomes POI zone)   │
│    │                                            │          │                        │
│    │                                            └──────────┘                        │
│    │                                            │          │ ← C3.low (gap_top)     │
│    │                           ╔════════════════╧══════════╧════════════╗           │
│    │                           ║           F V G   G A P               ║           │
│    │                           ║   (Unfilled buying pressure zone)     ║           │
│    │                           ║   gap_size = C3.low - C1.high         ║           │
│    │                           ╚════════════════╤══════════╤════════════╝           │
│    │                                            │          │ ← C1.high (gap_bottom) │
│    │  ┌─────────┐            ┌─────────┐        │          │                        │
│    │  │         │            │    ↑    │        │          │                        │
│    │  │   C1    │            │   C2    │ Bullish│          │                        │
│    │  │         │            │ (green) │ move UP│          │                        │
│    │  │Reference│            │Displace-│        │          │                        │
│    │  │ candle  │            │  ment   │        └──────────┘                        │
│    │  │         │            │         │                                            │
│    │  └─────────┘            └─────────┘                                            │
│    │                                                                                │
│    └─────────────────────────────────────────────────────────────────────▶ Time     │
│                                                                                     │
│  ✅ DETECTION LOGIC:                                                                │
│  • C2.close > C2.open (bullish displacement candle)                                 │
│  • C3.low > C1.high (gap exists BELOW C3)                                           │
│  • gap_size ≥ α × ATR (ATR-based threshold)                                         │
│                                                                                     │
│  📍 POI ZONE OUTPUT:                                                                │
│  • zone_type: "support"                                                             │
│  • poi_candle: C3 (the confirmation candle)                                         │
│  • When price retraces DOWN to this gap, it may find SUPPORT and bounce             │
│                                                                                     │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

---

#### 📉 Bearish FVG (Creates Resistance Zone)

A **Bearish FVG** occurs when aggressive selling (C2) pushes price DOWN so fast that a gap forms ABOVE C3.

**Conditions:**
1. **C2 is bearish**: `C2.close < C2.open` (red displacement candle - the strong down move)
2. **Gap exists ABOVE C3**: `C1.low > C3.high` (price dropped DOWN, leaving a gap above)
3. **Gap size**: `gap_size = C1.low - C3.high` must be ≥ `α × ATR`

**Result**: The POI zone is created from **C3**, with `zone_type = "resistance"` (price may reject here on retest)

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                              BEARISH FVG STRUCTURE                                  │
├─────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                     │
│  Price                                                                              │
│    │                                                                                │
│    │  ┌─────────┐            ┌─────────┐                                            │
│    │  │         │            │    ↓    │                                            │
│    │  │   C1    │            │   C2    │ Bearish                                    │
│    │  │         │            │  (red)  │ move DOWN                                  │
│    │  │Reference│            │Displace-│                                            │
│    │  │ candle  │            │  ment   │                                            │
│    │  │         │            │         │                                            │
│    │  └─────────┘            └─────────┘                                            │
│    │             │ ← C1.low (gap_top)                                               │
│    │             ╔════════════════════════════════════════════╗                     │
│    │             ║           F V G   G A P                   ║                     │
│    │             ║   (Unfilled selling pressure zone)        ║                     │
│    │             ║   gap_size = C1.low - C3.high             ║                     │
│    │             ╚════════════════════════════════════════════╝                     │
│    │                                            │          │ ← C3.high (gap_bottom) │
│    │                                            ├──────────┤                        │
│    │                                            │    C3    │ ← Confirmation candle  │
│    │                                            │  (POI)   │   (becomes POI zone)   │
│    │                                            │          │                        │
│    │                                            └──────────┘                        │
│    │                                                                                │
│    └─────────────────────────────────────────────────────────────────────▶ Time     │
│                                                                                     │
│  ✅ DETECTION LOGIC:                                                                │
│  • C2.close < C2.open (bearish displacement candle)                                 │
│  • C1.low > C3.high (gap exists ABOVE C3)                                           │
│  • gap_size ≥ α × ATR (ATR-based threshold)                                         │
│                                                                                     │
│  📍 POI ZONE OUTPUT:                                                                │
│  • zone_type: "resistance"                                                          │
│  • poi_candle: C3 (the confirmation candle)                                         │
│  • When price retraces UP to this gap, it may find RESISTANCE and reject            │
│                                                                                     │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

---

#### 🎯 Direction-Based FVG Detection

The algorithm selectively looks for FVGs based on market direction:

| Market Direction | FVGs Detected | Why |
|------------------|---------------|-----|
| **Bullish** | Bullish FVGs only | Looking for support zones to enter LONG |
| **Bearish** | Bearish FVGs only | Looking for resistance zones to enter SHORT |
| **Ranged** | Both Bullish AND Bearish | Trade both directions in range-bound markets |

---

#### 📊 Algorithm Implementation

```python
def find_fair_value_gaps(df, direction, atr_multiplier=0.15, atr_period=20, logger=None):
    """
    Find Fair Value Gap (FVG) events that create POI zones.
    
    Args:
        df: DataFrame with OHLCV data (must have at least 3 candles)
        direction: "bullish", "bearish", or "ranged"
        atr_multiplier: α multiplier for ATR-based gap validation (default: 0.15)
        atr_period: ATR period for gap size validation (default: 20)
        logger: Optional logger for debug output
    
    Returns:
        List of FVG-based POI zone dictionaries, or None if none found
    """
    if len(df) < 3:
        return None  # Need at least 3 candles for FVG detection
    
    # Calculate ATR for gap validation
    atr = calculate_atr(df, period=atr_period)
    min_gap_threshold = atr * atr_multiplier
    
    fvg_zones = []
    
    # Determine which FVG types to find based on direction
    find_bullish = direction in ("bullish", "ranged")
    find_bearish = direction in ("bearish", "ranged")
    
    for i in range(2, len(df)):  # Start from index 2 (third candle)
        c1 = df.iloc[i - 2]  # Reference candle
        c2 = df.iloc[i - 1]  # Displacement candle (the aggressive move)
        c3 = df.iloc[i]      # Confirmation candle
        
        # ═══════════════════════════════════════════════════════
        # BULLISH FVG CHECK (Upward gap - creates SUPPORT)
        # Gap exists BELOW C3: C3.low > C1.high
        # ═══════════════════════════════════════════════════════
        if find_bullish:
            c2_is_bullish = c2['close'] > c2['open']  # C2 must be bullish
            
            if c2_is_bullish:
                # Bullish FVG: C3.low > C1.high (gap below C3)
                gap_bottom = c1['high']  # Lower boundary
                gap_top = c3['low']      # Upper boundary
                gap_size = gap_top - gap_bottom
                
                if gap_size >= min_gap_threshold:
                    # Check if gap has been tested
                    is_tested = is_gap_tested_bullish(df, i, gap_top, gap_bottom)
                    
                    if not is_tested:
                        fvg_zones.append({
                            "fvg_type": "bullish",
                            "fvg_candle_idx": i,
                            "gap_size": gap_size,
                            "gap_top": gap_top,        # C3.low
                            "gap_bottom": gap_bottom,  # C1.high
                            "poi_candle": c3,
                            "zone_type": "support"     # Bullish FVG = support
                        })
        
        # ═══════════════════════════════════════════════════════
        # BEARISH FVG CHECK (Downward gap - creates RESISTANCE)
        # Gap exists ABOVE C3: C1.low > C3.high
        # ═══════════════════════════════════════════════════════
        if find_bearish:
            c2_is_bearish = c2['close'] < c2['open']  # C2 must be bearish
            
            if c2_is_bearish:
                # Bearish FVG: C1.low > C3.high (gap above C3)
                gap_bottom = c3['high']  # Lower boundary
                gap_top = c1['low']      # Upper boundary
                gap_size = gap_top - gap_bottom
                
                if gap_size >= min_gap_threshold:
                    # Check if gap has been tested
                    is_tested = is_gap_tested_bearish(df, i, gap_top, gap_bottom)
                    
                    if not is_tested:
                        fvg_zones.append({
                            "fvg_type": "bearish",
                            "fvg_candle_idx": i,
                            "gap_size": gap_size,
                            "gap_top": gap_top,        # C1.low
                            "gap_bottom": gap_bottom,  # C3.high
                            "poi_candle": c3,
                            "zone_type": "resistance"  # Bearish FVG = resistance
                        })
    
    return fvg_zones if fvg_zones else None
```

---

#### 📋 FVG Output Structure

Each detected FVG returns a dictionary with the following fields:

| Field | Type | Description |
|-------|------|-------------|
| `fvg_type` | str | `"bullish"` or `"bearish"` |
| `fvg_candle_idx` | int | Index of C3 (confirmation candle) in the DataFrame |
| `gap_size` | float | Absolute size of the gap in price units |
| `gap_top` | float | Upper boundary of the gap |
| `gap_bottom` | float | Lower boundary of the gap |
| `c1_low` / `c1_high` | float | C1's low (bullish) or high (bearish) boundary |
| `c3_high` / `c3_low` | float | C3's high (bullish) or low (bearish) boundary |
| `poi_candle` | Series | The full C3 candle data (becomes the POI zone) |
| `zone_type` | str | `"support"` (bullish) or `"resistance"` (bearish) |
| `atr` | float | ATR value used for validation |
| `atr_multiplier` | float | α multiplier used for threshold calculation |

---

#### 🔒 FVG Validation Rules

For an FVG to be considered **valid**, it must pass TWO validation checks:

##### 1. ATR-Based Gap Size Validation

Instead of using a fixed percentage of price, gap size is validated against ATR (Average True Range):

```
gap_size >= α × ATR(n)

Where:
- α = ATR multiplier (configurable, default: 0.15)
- n = ATR period (configurable, default: 20)
```

**Why ATR-based?**
- ATR adapts to market volatility automatically
- A gap in a volatile market needs to be larger to be significant
- A gap in a quiet market can be smaller but still meaningful
- Recommended α range: **0.10 to 0.25**

##### 2. Gap Must NOT Have Been Tested

A gap is considered **tested** (and therefore INVALID) if any subsequent candle has entered the gap zone. Once price has **touched** the gap, the imbalance is considered "filled" and the FVG loses its significance as a trade entry zone.

---

###### 🟢 Bullish FVG - Gap Tested Algorithm

For a **Bullish FVG**, the gap exists **ABOVE** C3 (between `C3.high` and `C1.low`).

**Gap Zone Boundaries:**
- `gap_top` = C1.low (upper boundary)
- `gap_bottom` = C3.high (lower boundary)

**Tested Condition:**
A bullish gap is TESTED if any subsequent candle's **LOW** has dropped INTO the gap zone.

```python
def is_gap_tested_bullish(df, fvg_candle_idx, gap_top, gap_bottom):
    """
    Check if a bullish FVG gap has already been tested.
    
    Args:
        df: DataFrame with OHLCV data
        fvg_candle_idx: Index of the FVG candle (C3)
        gap_top: Top of the gap (C1.low)
        gap_bottom: Bottom of the gap (C3.high)
    
    Returns:
        True if gap has been tested, False if gap is still valid
    """
    # Check all candles AFTER the FVG candle
    for j in range(fvg_candle_idx + 1, len(df)):
        candle = df.iloc[j]
        candle_low = candle["low"]
        
        # If any subsequent candle's LOW has entered the gap zone, it's tested
        # The LOW must be <= gap_top to have "touched" the gap from above
        if candle_low <= gap_top:
            return True  # TESTED - gap has been filled/touched
    
    return False  # NOT TESTED - gap is still valid for entry
```

**Visual Diagram:**

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                         BULLISH FVG - GAP TESTED CHECK                              │
├─────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                     │
│  SCENARIO A: UNTESTED (VALID)           │  SCENARIO B: TESTED (INVALID)             │
│                                         │                                           │
│  Subsequent candles stay ABOVE gap:     │  Subsequent candle's LOW enters gap:      │
│                                         │                                           │
│       ┌───┐  ┌───┐  ┌───┐               │       ┌───┐                               │
│       │   │  │   │  │   │ All lows      │       │   │                               │
│       └───┘  └───┘  └───┘ above gap_top │       └─┬─┘ ← candle.low                  │
│                          ↓              │         │                                 │
│  ════════════════════════════ gap_top   │  ═══════│══════════════════ gap_top       │
│  ║                          ║ (C1.low)  │  ║      ▼    TOUCHED!     ║               │
│  ║      FVG GAP ZONE        ║           │  ║      ●                 ║               │
│  ║      (untouched)         ║           │  ║      Price entered     ║               │
│  ║                          ║           │  ║      the gap zone      ║               │
│  ════════════════════════════ gap_bottom│  ══════════════════════════ gap_bottom    │
│       ┌───────┐               (C3.high) │       ┌───────┐                           │
│       │  C3   │                         │       │  C3   │                           │
│       │(POI)  │                         │       │(POI)  │                           │
│       └───────┘                         │       └───────┘                           │
│                                         │                                           │
│  CHECK: candle.low <= gap_top?          │  CHECK: candle.low <= gap_top?            │
│         NO for all candles              │         YES! (at least one)               │
│                                         │                                           │
│  RESULT: ✅ NOT TESTED → VALID FVG      │  RESULT: ❌ TESTED → INVALID FVG          │
│                                         │                                           │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

---

###### 🔴 Bearish FVG - Gap Tested Algorithm

For a **Bearish FVG**, the gap exists **BELOW** C3 (between `C1.high` and `C3.low`).

**Gap Zone Boundaries:**
- `gap_top` = C3.low (upper boundary)
- `gap_bottom` = C1.high (lower boundary)

**Tested Condition:**
A bearish gap is TESTED if any subsequent candle's **HIGH** has risen INTO the gap zone.

```python
def is_gap_tested_bearish(df, fvg_candle_idx, gap_top, gap_bottom):
    """
    Check if a bearish FVG gap has already been tested.
    
    Args:
        df: DataFrame with OHLCV data
        fvg_candle_idx: Index of the FVG candle (C3)
        gap_top: Top of the gap (C3.low)
        gap_bottom: Bottom of the gap (C1.high)
    
    Returns:
        True if gap has been tested, False if gap is still valid
    """
    # Check all candles AFTER the FVG candle
    for j in range(fvg_candle_idx + 1, len(df)):
        candle = df.iloc[j]
        candle_high = candle["high"]
        
        # If any subsequent candle's HIGH has entered the gap zone, it's tested
        # The HIGH must be >= gap_bottom to have "touched" the gap from below
        if candle_high >= gap_bottom:
            return True  # TESTED - gap has been filled/touched
    
    return False  # NOT TESTED - gap is still valid for entry
```

**Visual Diagram:**

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                         BEARISH FVG - GAP TESTED CHECK                              │
├─────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                     │
│  SCENARIO A: UNTESTED (VALID)           │  SCENARIO B: TESTED (INVALID)             │
│                                         │                                           │
│       ┌───────┐                         │       ┌───────┐                           │
│       │  C3   │                         │       │  C3   │                           │
│       │(POI)  │                         │       │(POI)  │                           │
│       └───────┘                         │       └───────┘                           │
│  ════════════════════════════ gap_top   │  ══════════════════════════ gap_top       │
│  ║                          ║ (C3.low)  │  ║      Price entered     ║               │
│  ║      FVG GAP ZONE        ║           │  ║      the gap zone      ║               │
│  ║      (untouched)         ║           │  ║      ●                 ║               │
│  ║                          ║           │  ║      ▲    TOUCHED!     ║               │
│  ════════════════════════════ gap_bottom│  ═══════│══════════════════ gap_bottom    │
│                          ↑    (C1.high) │         │                                 │
│       ┌───┐  ┌───┐  ┌───┐               │       ┌─┴─┐ ← candle.high                 │
│       │   │  │   │  │   │ All highs     │       │   │                               │
│       └───┘  └───┘  └───┘ below gap_bot │       └───┘                               │
│                                         │                                           │
│  Subsequent candles stay BELOW gap:     │  Subsequent candle's HIGH enters gap:     │
│                                         │                                           │
│  CHECK: candle.high >= gap_bottom?      │  CHECK: candle.high >= gap_bottom?        │
│         NO for all candles              │         YES! (at least one)               │
│                                         │                                           │
│  RESULT: ✅ NOT TESTED → VALID FVG      │  RESULT: ❌ TESTED → INVALID FVG          │
│                                         │                                           │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

---

###### 📊 Summary Table

| FVG Type | Gap Location | How Price Tests It | Check Condition |
|----------|--------------|-------------------|-----------------|
| **Bullish** | ABOVE C3 (between C3.high and C1.low) | Price drops DOWN into gap | `candle.low <= gap_top` |
| **Bearish** | BELOW C3 (between C1.high and C3.low) | Price rises UP into gap | `candle.high >= gap_bottom` |

**Why Invalidate Tested Gaps?**

Once price has **touched** the gap zone:
1. The imbalance has been "filled" or partially filled
2. Institutional orders that created the gap have likely been executed
3. The zone loses its magnetic pull for price
4. Trading a tested gap increases risk of failed entries

---

#### ⚙️ Configuration

FVG detection parameters are configured in `config.yaml`:

```yaml
strategy:
  smart_money_execution:
    # Fair Value Gap (FVG) Detection Parameters
    # Gap validation: gap_size >= fvg_atr_multiplier × ATR(fvg_atr_period)
    fvg_atr_multiplier: 0.15  # α multiplier for ATR-based gap validation (0.1 - 0.25 recommended)
    fvg_atr_period: 20        # ATR period for FVG gap size validation
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `fvg_atr_multiplier` | 0.15 | α in the formula `gap >= α × ATR`. Higher = stricter filtering |
| `fvg_atr_period` | 20 | Number of candles for ATR calculation |

---

#### 💡 Why C3 Becomes the POI (Not the Gap)

In this implementation, the **confirmation candle (C3)** becomes the POI zone, not the gap itself. This is because:

1. **C3 represents the reaction**: The market's reaction to the displacement is captured in C3
2. **Tradeable zone**: C3's OHLC values provide clear boundaries for zone creation
3. **Consistency**: Aligns with how swing-based POIs use the candle that formed the swing

The gap between C1 and C3 is the **imbalance area**, but C3 is where we look for price to react when retesting

---

## Service C: Trade Execution

**File**: `src/bot/services/smart_money/service_c_execution.py`

**Purpose**: Monitors price action within POI zones and executes trades when reversal patterns form.

### Swing Point Pattern Detection

Service C uses a **single-candle swing point pattern** for trade entries. The pattern identifies a swing point (Candle A) within a POI zone where price shows clear rejection and subsequent respect of that level.

#### Long Entry Pattern (Bullish Swing Point in Support Zone)

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    LONG ENTRY - SWING POINT VALIDATION                         │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  STEP 1a: STRONG WICK VALIDATION                                               │
│  ───────────────────────────────                                               │
│  • Candle A must have STRONG lower wick (buyer rejection signal)               │
│  • lower_wick = min(open, close) - low                                         │
│  • wick_ratio = lower_wick / (high - low)                                      │
│  • wick_ratio must be >= strong_wick_ratio (default: 30%)                      │
│                                                                                │
│  STEP 1b: REJECTION GEOMETRY (BODY OUTSIDE, WICK INTO ZONE)                    │
│  ────────────────────────────────────────────────────────                      │
│  • SUPPORT zone [poi_low, poi_high]                                            │
│    - Candle A **body** must be completely ABOVE the zone:                      │
│      min(open, close) >= poi_high                                              │
│    - Candle A **lower wick** must tap INSIDE the zone:                         │
│      low ∈ [poi_low, poi_high]                                                 │
│  • This enforces a clean rejection: only the wick penetrates the zone,         │
│    the whole body stays outside (above) the support area.                      │
│                                                                                │
│  STEP 2: SWING VALIDATION - WICK RESPECT (Previous N candles)                    │
│  ────────────────────────────────────────────────────────────────              │
│  • Check N candles BEFORE Candle A (N = wick_respect_candles, default: 10)     │
│  • Wick level = candle_a.low + (lower_wick × wick_respect_ratio), default 50%  │
│  • ALL must have: low >= wick level (wick_respect_ratio configurable, def 0.5)│
│  • Confirms Candle A is a valid swing low point                                │
│                                                                                │
│            │                                                                   │
│        ┌───┴───┐      │                                                        │
│        │       │  ┌───┴──┐                                                     │
│        │       │  │      │   │     ┌────┐                                      │
│        └───┬───┘  │      │ ┌─┴──┐  │    │   All lows stay                      │
│            │      └──┬───┘ │    │  └─┬──┘   ABOVE 50% wick level               │
│                      │     └────┘    │                                         │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ 50% wick level             │
│                                           ┌───────┐                            │
│                                           │   A   │ ← body                     │
│  ─────────────────────────────────────────└───────┘───── Candle A low          │
│                                               │  ← Strong lower wick           │
│                                               │                                │
│                                                                                │
│  STEP 3: FAILED AUCTION - WICK RESPECT (All candles AFTER Candle A)             │
│  ──────────────────────────────────────────────────────────────────────        │
│  • ALL candles after Candle A must respect wick level (wick_respect_ratio)     │
│  • wick_level = candle_a.low + (lower_wick × wick_respect_ratio), default 0.5  │
│  • If any candle.low < wick_level → Pattern INVALID                            │
│                                                                                │
│                                                   │                            │
│                                               ┌───┴────┐                       │
│                                   │   ┌────┐  │        │                       │
│                               ┌───┴──┐│    │  │        │  All subsequent       │
│                               │      ││    │  └────────┘  lows stay ABOVE      │
│                               │      │└─┬──┘      │       50% wick level       │
│                               └──────┘  │                                      │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ 50% wick level             │
│                          ┌───────┐                                             │
│                          │   A   │ ← body                                      │
│  ────────────────────────└───────┘──────────────────── Candle A low            │
│                              │  ← Strong lower wick                            │
│                                                                                │
│                          ┌───────┐ ← Candle A body top                         │
│                          │       │                                             │
│  ─────────────────────── │ ─ ─ ─ │ ─────────────────── 50% body level          │
│                          │   A   │                                             │
│                          └───────┘ ← Candle A body bottom                      │
│                              │     All subsequent lows must stay ABOVE 50%     │
│                                                                                │
│  STEP 4: ZONE BREAKOUT CONFIRMATION (Optional - Configurable)                   │
│  ──────────────────────────────────────────────────────────────                │
│  • Most recent candle must close ABOVE the support zone                        │
│  • latest_candle.close > poi_high (zone upper boundary)                        │
│  • Confirms price has broken out in bullish direction                          │
│  • Can be disabled via config: zone_breakout_confirmation_enabled: false       │
│                                                                                │
│  RESULT IF ALL PASS:                                                           │
│  • Direction: LONG                                                             │
│  • Stop Loss: POI zone lower boundary (poi_low)                                │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Short Entry Pattern (Bearish Swing Point in Resistance Zone)

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    SHORT ENTRY - SWING POINT VALIDATION                        │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  STEP 1a: STRONG WICK VALIDATION                                               │
│  ───────────────────────────────                                               │
│  • Candle A must have STRONG upper wick (seller rejection signal)              │
│  • upper_wick = high - max(open, close)                                        │
│  • wick_ratio = upper_wick / (high - low)                                      │
│  • wick_ratio must be >= strong_wick_ratio (default: 30%)                      │
│                                                                                │
│  STEP 1b: REJECTION GEOMETRY (BODY OUTSIDE, WICK INTO ZONE)                    │
│  ────────────────────────────────────────────────────────                      │
│  • RESISTANCE zone [poi_low, poi_high]                                         │
│    - Candle A **body** must be completely BELOW the zone:                      │
│      max(open, close) <= poi_low                                               │
│    - Candle A **upper wick** must tap INSIDE the zone:                         │
│      high ∈ [poi_low, poi_high]                                                │
│  • This enforces a clean rejection: only the wick penetrates the zone,         │
│    the whole body stays outside (below) the resistance area.                   │
│                                                                                │
│  STEP 2: SWING VALIDATION - WICK RESPECT (Previous N candles)                    │
│  ────────────────────────────────────────────────────────────────              │
│  • Check N candles BEFORE Candle A (N = wick_respect_candles, default: 10)     │
│  • Wick level = candle_a.high - (upper_wick × wick_respect_ratio), default 50% │
│  • ALL must have: high <= wick level (wick_respect_ratio configurable, def 0.5) │
│  • Confirms Candle A is a valid swing high point                               │
│                                                                                │
│                                               │  ← Strong upper wick           │
│  ─────────────────────────────────────────────│───── Candle A high             │
│                                           ┌───────┐                            │
│                                           │   A   │ ← body                     │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─└───────┘─ ─ 50% wick level          │
│                      │     └────┘    │                                         │
│            │      └──┬───┘ │    │  └─┬──┘   All highs stay                      │
│        │       │  │      │ ┌─┴──┐  │    │   BELOW 50% wick level               │
│        │       │  │      │   │     ┌────┐                                      │
│        └───┬───┘  │      │                                                     │
│            │      └──────┘                                                     │
│                                                                                │
│  STEP 3: FAILED AUCTION - WICK RESPECT (All candles AFTER Candle A)             │
│  ──────────────────────────────────────────────────────────────────────        │
│  • ALL candles after Candle A must respect wick level (wick_respect_ratio)     │
│  • INCLUDES the developing candle (latest candle, still forming)                │
│  • wick_level = candle_a.high - (upper_wick × wick_respect_ratio), default 0.5  │
│  • If any candle.high > wick_level → Pattern INVALID                            │
│                                                                                │
│                                               │  ← Strong upper wick           │
│  ─────────────────────────────────────────────│───── Candle A high             │
│                                           ┌───────┐                            │
│                                           │   A   │ ← body                     │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─└───────┘─ ─ 50% wick level          │
│                               └──────┘  │                                      │
│                               │      │└─┬──┘      │  [Developing]              │
│                               │      ││    │  └────────┘  All subsequent       │
│                                   │   ┌────┐  │        │  highs stay BELOW     │
│                               ┌───┴──┐│    │  │        │  50% wick level       │
│                                       └────┘  └───┬────┘  (including developing)│
│                                                   │                            │
│                                                                                │
│  STEP 4: ZONE BREAKOUT CONFIRMATION (Optional - Configurable)                   │
│  ──────────────────────────────────────────────────────────────                │
│  • Most recent candle must close BELOW the resistance zone                     │
│  • latest_candle.close < poi_low (zone lower boundary)                         │
│  • Confirms price has broken out in bearish direction                          │
│  • Can be disabled via config: zone_breakout_confirmation_enabled: false       │
│                                                                                │
│  RESULT IF ALL PASS:                                                           │
│  • Direction: SHORT                                                            │
│  • Stop Loss: POI zone upper boundary (poi_high)                               │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

---

### Alternative Entry: Displacement Candle Pattern

A simpler, independent entry pattern that detects strong candles near the POI zone.

#### Configuration

| Parameter | Default | Description |
|-----------|---------|-------------|
| `displacement_enabled` | `true` | Enable/disable displacement entries |
| `displacement_scan_candles` | `3` | Number of recent candles to scan for pattern |
| `displacement_engulf_candles` | `5` | Number of previous candles (before candidate) that must be engulfed |
| `displacement_atr_period` | `14` | ATR period based on candle RANGE (high - low) |
| `displacement_atr_multiplier` | `1.5` | Body >= range_ATR × 1.5 (50% above average) |
| `displacement_zone_tolerance` | `0.0025` | Proximity tolerance (0.25% from zone) |
| `displacement_min_close_distance` | `0.002` | Min close distance outside zone (0.2%) |

#### Scan & Engulf Logic

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│              DISPLACEMENT PATTERN - SCAN & ENGULF VISUALIZATION                        │
│                                                                                        │
│  Config: displacement_scan_candles = 3, displacement_engulf_candles = 5                │
├────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                        │
│  Candles: [-8] [-7] [-6] [-5] [-4] [-3] [-2] [-1] [Current]                            │
│            └────┴────┴────┴────┘    ↑                                                  │
│            Must engulf these 5      │                                                  │
│                                     Scan this candle (-3)                              │
│                                                                                        │
│                 └────┴────┴────┴────┘    ↑                                             │
│                 Must engulf these 5      │                                             │
│                                          Scan this candle (-2)                         │
│                                                                                        │
│                      └────┴────┴────┴────┘    ↑                                        │
│                      Must engulf these 5      │                                        │
│                                               Scan this candle (-1)                    │
│                                                                                        │
├────────────────────────────────────────────────────────────────────────────────────────┤
│  ENGULFING REQUIREMENT BY DIRECTION:                                                   │
│                                                                                        │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                          BULLISH (Long Entry)                                   │   │
│  │  Displacement candle CLOSE must be ABOVE ALL HIGHS of previous 5 candles        │   │
│  │                                                                                 │   │
│  │      [-5] [-4] [-3] [-2] [-1]    [Displacement]                                 │   │
│  │       H    H    H    H    H          │                                          │   │
│  │       ↓    ↓    ↓    ↓    ↓          │                                          │   │
│  │  ─────────────────────────────  ←────┼──── Close must be ABOVE this line        │   │
│  │                                      │                                          │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│                                                                                        │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                          BEARISH (Short Entry)                                  │   │
│  │  Displacement candle CLOSE must be BELOW ALL LOWS of previous 5 candles         │   │
│  │                                                                                 │   │
│  │                                      │                                          │   │
│  │  ─────────────────────────────  ←────┼──── Close must be BELOW this line        │   │
│  │       ↑    ↑    ↑    ↑    ↑          │                                          │   │
│  │       L    L    L    L    L          │                                          │   │
│  │      [-5] [-4] [-3] [-2] [-1]    [Displacement]                                 │   │
│  │                                                                                 │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│                                                                                        │
│  SCAN TABLE:                                                                           │
│  ┌───────────────┬─────────────────────────────────────────────────────────────────┐   │
│  │ Scanning      │ Must Engulf These Candles                                       │   │
│  ├───────────────┼─────────────────────────────────────────────────────────────────┤   │
│  │    -1         │ -6, -5, -4, -3, -2                                              │   │
│  │    -2         │ -7, -6, -5, -4, -3                                              │   │
│  │    -3         │ -8, -7, -6, -5, -4                                              │   │
│  └───────────────┴─────────────────────────────────────────────────────────────────┘   │
│                                                                                        │
│  If ANY scanned candle passes engulfing + other conditions → Valid Entry              │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

#### Long Entry (Bullish Displacement)

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    DISPLACEMENT CANDLE - LONG ENTRY                            │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  REQUIREMENTS:                                                                 │
│  1. Candle must be BULLISH (close > open)                                      │
│  2. STRONG MOVE: body_size >= range_ATR × 1.5 (ATR based on high-low range)    │
│  3. ENGULFING: Close must be ABOVE ALL highs of previous N candles             │
│  4. Low must NOT go BELOW the zone (poi_low)                                   │
│  5. Low must be CLOSE to zone (within tolerance: 0.25% above zone high is OK)  │
│  6. Close must be ABOVE the zone + min_close_distance                          │
│  7. 50% RANGE RESPECT: ALL candles after displacement (INCLUDING developing) │
│     must have lows >= 50% of displacement candle range                         │
│                                                                                │
│                       ┌─────────┐                                              │
│                       │         │ ← Close above zone (min 0.2% margin)         │
│                       │  STRONG │                                              │
│                       │  BODY   │ ← body >= ATR × 1.5                          │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─  │ ─ ─ ─ ─│─ ─ ─ ─ ─ ─ ─ ─ ─  Tolerance (0.25% above)    │
│  ═══════════════════  │════════│═══════════════════ Zone High (poi_high)       │
│       SUPPORT         │        │ ← Low can be here (in zone)                   │
│        ZONE           │────────│   or slightly above (within tolerance)        │
│  ═══════════════════════════════════════════════════ Zone Low (poi_low)        │
│                        ✗ Low must NOT go below this line                       │
│                                                                                │
│  STEP 3: 50% RANGE RESPECT (All candles AFTER displacement)                    │
│  ──────────────────────────────────────────────────────────────                │
│  • Calculate: range = displacement_candle.high - displacement_candle.low        │
│  • 50% level = displacement_candle.low + (range × 0.5)                          │
│  • ALL candles after displacement (INCLUDING developing candle) must have:     │
│    low >= 50% range level                                                       │
│                                                                                │
│                       ┌─────────┐ ← Displacement candle                         │
│                       │         │   high                                        │
│                       │  STRONG │                                               │
│                       │  BODY   │                                               │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─└─────────┘─ ─ ─ ─ ─ ─ ─ ─ ─ 50% range level            │
│                       │         │                                               │
│                       │────────│ ← Displacement candle                          │
│                       │        │   low                                          │
│                       │        │                                                │
│                       All subsequent lows must stay ABOVE 50% level            │
│                                                                                │
│  RESULT:                                                                       │
│  • Direction: LONG                                                             │
│  • Stop Loss: displacement_candle.low (with buffer)                             │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Short Entry (Bearish Displacement)

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    DISPLACEMENT CANDLE - SHORT ENTRY                           │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  REQUIREMENTS:                                                                 │
│  1. Candle must be BEARISH (close < open)                                      │
│  2. STRONG MOVE: body_size >= range_ATR × 1.5 (ATR based on high-low range)    │
│  3. ENGULFING: Close must be BELOW ALL lows of previous N candles              │
│  4. High must NOT go ABOVE the zone (poi_high)                                 │
│  5. High must be CLOSE to zone (within tolerance: 0.25% below zone low is OK)  │
│  6. Close must be BELOW the zone - min_close_distance                          │
│  7. 50% RANGE RESPECT: ALL candles after displacement (INCLUDING developing)   │
│     must have highs <= 50% of displacement candle range                        │
│                                                                                │
│                        ✗ High must NOT go above this line                      │
│  ═══════════════════════════════════════════════════ Zone High (poi_high)      │
│      RESISTANCE       │────────│ ← High can be here (in zone)                  │
│        ZONE           │        │   or slightly below (within tolerance)        │
│  ═══════════════════  │════════│═══════════════════ Zone Low (poi_low)         │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─  │ ─ ─ ─ ─│─ ─ ─ ─ ─ ─ ─ ─ ─  Tolerance (0.25% below)    │
│                       │  STRONG │ ← body >= ATR × 1.5                          │
│                       │  BODY   │                                              │
│                       │         │ ← Close below zone (min 0.2% margin)         │
│                       └─────────┘                                              │
│                                                                                │
│  STEP 3: 50% RANGE RESPECT (All candles AFTER displacement)                    │
│  ──────────────────────────────────────────────────────────────                │
│  • Calculate: range = displacement_candle.high - displacement_candle.low        │
│  • 50% level = displacement_candle.high - (range × 0.5)                           │
│  • ALL candles after displacement (INCLUDING developing candle) must have:     │
│    high <= 50% range level                                                       │
│                                                                                │
│                       ┌─────────┐ ← Displacement candle                         │
│                       │         │   high                                         │
│  ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─│────────│─ ─ ─ ─ ─ ─ ─ ─ ─ 50% range level            │
│                       │  STRONG │                                               │
│                       │  BODY   │                                               │
│                       │         │ ← Displacement candle                          │
│                       └─────────┘   low                                          │
│                                                                                │
│                       All subsequent highs must stay BELOW 50% level           │
│                                                                                │
│  RESULT:                                                                       │
│  • Direction: SHORT                                                            │
│  • Stop Loss: displacement_candle.high (with buffer)                           │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Pattern Detection Priority

Execution checks in order; each pattern can be **enabled/disabled** in `config.yaml` under `strategy.smart_money_execution`:

| Order | Pattern | Config key | Default |
|-------|---------|------------|---------|
| 1 | **Breakout Candle (Zone-touch + close-through)** | `breakout_candle_enabled` | `true` |
| 2 | **Swing Point Pattern** | `swing_point_enabled` | `true` |

Only enabled patterns are tried; if one returns a valid signal, the rest are skipped for that zone.

---

### Breakout Candle Entry (Primary SMC Execution Pattern)

A simple entry trigger designed for “confirming” a move out of the POI zone using the **last N closed 15m candles** (excluding the latest/developing candle).

- **Bearish market (resistance)**: find a **bearish** candle whose **upper wick touches** the POI zone and whose **close is below** the zone:  
  \(\text{low} \le \text{poi\_high} \land \text{high} \ge \text{poi\_low}\) and \(\text{close} < \text{poi\_low}\) → **SHORT**
- **Bullish market (support)**: find a **bullish** candle whose **lower wick touches** the POI zone and whose **close is above** the zone:  
  \(\text{low} \le \text{poi\_high} \land \text{high} \ge \text{poi\_low}\) and \(\text{close} > \text{poi\_high}\) → **LONG**
- **Strength filter 1 (range vs ATR)**: candle range \((\text{high} - \text{low})\) must be at least `breakout_candle_atr_multiplier × ATR(breakout_candle_atr_period)`.
- **Strength filter 2 (body vs wicks)**: candle body fraction \(\frac{|\text{close}-\text{open}|}{\text{high}-\text{low}}\) must be **≥ `breakout_candle_min_body_ratio`** (e.g. 0.8 → body is ≥ 80% of the full range), to avoid long upper/lower wicks.
- **Respect filter (N candles before breakout)**:
  - **Bullish**: For the `breakout_candle_respect_candles` prior closed candles, **none** of their highs may cross ABOVE the support zone high beyond a small tolerance:  
    \(\text{high} \le \text{poi\_high} \times (1 + \text{breakout\_candle\_respect\_tolerance})\).
  - **Bearish**: For the `breakout_candle_respect_candles` prior closed candles, **none** of their lows may cross BELOW the resistance zone low beyond a small tolerance:  
    \(\text{low} \ge \text{poi\_low} \times (1 - \text{breakout\_candle\_respect\_tolerance})\).

#### Visual: Bullish Breakout Candle (Support Zone)

```text
Price ↑

          ▲                      prior candles respecting support
          │
   high   │         ┌────┐         ┌────┐        ┌────┐
          │         │    │         │    │        │    │
          │         │    │         │    │        │    │
   poi_high ────────┴────┴─────────┴────┴────────┴────┴────────  ← support zone TOP
          │          ↑  ↑           ↑  ↑         ↑  ↑
          │         wicks           wicks       wicks
          │        (all highs stay BELOW poi_high × (1+tolerance))
          │
          │                         ┌────┐  ← Breakout Candle
          │                         │    │  body mostly above zone
          │                         │    │
   poi_low ─────────────────────────┴────┴──────────────────────  ← support zone BOTTOM
          │                          ↑                            wick tail into zone
          │
          └──────────────────────────────────────────────→ Time
```

- All **prior N candles** before breakout:
  - Their **highs** must stay **below** `poi_high × (1 + breakout_candle_respect_tolerance)`.
- Breakout candle:
  - **Touches** the support zone with its lower wick (low within \([poi\_low, poi\_high]\)).
  - **Closes above** the zone (\(\text{close} > \text{poi\_high}\)).
  - Has **strong body**: `body / (high - low) ≥ breakout_candle_min_body_ratio`.
  - Has **range >= ATR×multiplier**.

#### Visual: Bearish Breakout Candle (Resistance Zone)

```text
Price ↑

          ▲                         ┌────┐  ← Breakout Candle
   high   │                         │    │  body mostly below zone
          │                         │    │
   poi_high ────────────────────────┴────┴──────────────────────  ← resistance zone TOP
          │                          ↓                            wick tail into zone
          │
   poi_low ────────┬────┬─────────┬────┬────────┬────┬──────────  ← resistance zone BOTTOM
          │        │    │         │    │        │    │
          │        │    │         │    │        │    │
          │        └────┘         └────┘        └────┘
          │         ↑  ↑           ↑  ↑         ↑  ↑
          │        wicks           wicks       wicks
          │   (all lows stay ABOVE poi_low × (1−tolerance))
          │
          └──────────────────────────────────────────────→ Time
```

- All **prior N candles** before breakout:
  - Their **lows** must stay **above** `poi_low × (1 - breakout_candle_respect_tolerance)`.
- Breakout candle:
  - **Touches** the resistance zone with its upper wick (high within \([poi\_low, poi\_high]\)).
  - **Closes below** the zone (\(\text{close} < \text{poi\_low}\)).
  - Has **strong body** (body ratio ≥ `breakout_candle_min_body_ratio`).
  - Has **range >= ATR×multiplier**.

**Risk rules for Breakout Candle**

- **Stop loss**: at the **other extreme** of the trigger candle  
  - Long: SL = candle.low  
  - Short: SL = candle.high
- **Take profit**: uses `breakout_candle_tp_multiplier` (or the breakout-specific adaptive TP table) depending on configuration.

#### Configuration

| Parameter | Default | Description |
|-----------|---------|-------------|
| `breakout_candle_enabled` | `false` | Enable/disable Breakout Candle |
| `breakout_candle_scan_candles` | `2` | Scan this many **closed** candles (excluding developing candle) |
| `breakout_candle_tp_multiplier` | `3.0` | Fixed TP multiplier used for Breakout Candle |

### Execution by Market Type

Different market directions result in different zone types and trade setups:

#### BULLISH Market Execution

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                         BULLISH MARKET EXECUTION                               │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  ZONE TYPES ACTIVE:                                                            │
│  • SUPPORT zones only (from swing lows and bullish FVGs)                       │
│  • Looking for LONG entries (buy dips)                                         │
│                                                                                │
│  POI ZONE CALCULATION:                                                         │
│  • Full candle range: [candle.low, candle.high]                                │
│  • Wider zones to capture the entire demand area                               │
│                                                                                │
│  TRADE SETUP:                                                                  │
│  • Entry: Long when price rejects support zone                                 │
│  • Stop Loss: POI zone lower boundary (zone_low)                               │
│  • Take Profit: Entry + (Entry - SL) × tp_multiplier                           │
│                                                                                │
│  Price                                                                         │
│    │         Trend direction ↗                                                 │
│    │                                  ╱╲                                       │
│    │                                 ╱  ╲                                      │
│    │                        ╱╲     ╱    ╲                                      │
│    │                       ╱  ╲   ╱                                            │
│    │              ╱╲     ╱    ╲ ╱  TP Target                                   │
│    │             ╱  ╲   ╱      ╲   ▲                                           │
│    │    ╱╲     ╱    ╲ ╱           │                                            │
│    │   ╱  ╲   ╱      ╲            │                                            │
│    │  ╱    ╲ ╱ ┌──────────────────┼────┐ Entry                                 │
│    │       ╲╱  │  SUPPORT ZONE    │    │                                       │
│    │           │  (POI)           │    │                                       │
│    │           └──────────────────┼────┘ SL (zone_low)                         │
│    │                              ▼                                            │
│    └───────────────────────────────────────▶ Time                              │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### BEARISH Market Execution

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                         BEARISH MARKET EXECUTION                               │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  ZONE TYPES ACTIVE:                                                            │
│  • RESISTANCE zones only (from swing highs and bearish FVGs)                   │
│  • Looking for SHORT entries (sell rallies)                                    │
│                                                                                │
│  POI ZONE CALCULATION:                                                         │
│  • Full candle range: [candle.low, candle.high]                                │
│  • Wider zones to capture the entire supply area                               │
│                                                                                │
│  TRADE SETUP:                                                                  │
│  • Entry: Short when price rejects resistance zone                             │
│  • Stop Loss: POI zone upper boundary (zone_high)                              │
│  • Take Profit: Entry - (SL - Entry) × tp_multiplier                           │
│                                                                                │
│  Price                                                                         │
│    │                              ▲                                            │
│    │           ┌──────────────────┼────┐ SL (zone_high)                        │
│    │           │  RESISTANCE ZONE │    │                                       │
│    │           │  (POI)           │    │                                       │
│    │  ╱╲       └──────────────────┼────┘ Entry                                 │
│    │ ╱  ╲ ╱╲                      │                                            │
│    │╱    ╲  ╲   ╱╲                │                                            │
│    │      ╲  ╲ ╱  ╲               │                                            │
│    │       ╲  ╲    ╲   ╱╲        ▼ TP Target                                   │
│    │        ╲  ╲    ╲ ╱  ╲                                                     │
│    │         ╲  ╲    ╲    ╲                                                    │
│    │          ╲  ╲         ╲                                                   │
│    │              Trend direction ↘                                            │
│    └───────────────────────────────────────▶ Time                              │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### RANGED Market Execution

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                         RANGED MARKET EXECUTION                                │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  ZONE TYPES ACTIVE:                                                            │
│  • BOTH support AND resistance zones                                           │
│  • Looking for mean-reversion trades (fade the extremes)                       │
│                                                                                │
│  POI ZONE CALCULATION:                                                         │
│  • Wick-only zones for precision:                                              │
│    - Resistance: [max(open, close), high] (upper wick)                         │
│    - Support: [low, min(open, close)] (lower wick)                             │
│  • Tighter zones = more precise entries                                        │
│                                                                                │
│  TRADE SETUPS:                                                                 │
│  • At SUPPORT: Long entry (buy the dip)                                        │
│  • At RESISTANCE: Short entry (sell the rally)                                 │
│                                                                                │
│  Price                                                                         │
│    │           ┌────────────────────┐ Resistance zone (upper wick)             │
│    │           │  Sell here         │                                          │
│    │   ╱╲      └────────────────────┘                                          │
│    │  ╱  ╲  ╱╲       ╱╲                                                        │
│    │ ╱    ╲╱  ╲     ╱  ╲    ╱╲                                                 │
│    │╱          ╲   ╱    ╲  ╱  ╲                                                │
│    │            ╲ ╱      ╲╱    ╲                                               │
│    │             ╲             ╲                                               │
│    │           ┌────────────────────┐ Support zone (lower wick)                │
│    │           │  Buy here          │                                          │
│    │           └────────────────────┘                                          │
│    │                                                                           │
│    │           Price oscillates between zones                                  │
│    └───────────────────────────────────────▶ Time                              │
│                                                                                │
│  RATIONALE FOR WICK-BASED ZONES:                                               │
│  • In ranging markets, precise levels matter more                              │
│  • Wicks represent actual rejection areas                                      │
│  • Upper wick = sellers rejected higher prices                                 │
│  • Lower wick = buyers rejected lower prices                                   │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

---

### Risk Management and Position Sizing

#### Stop Loss and Take Profit Calculation

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                    RISK MANAGEMENT CALCULATIONS                                │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  LONG TRADE:                                                                   │
│  ───────────                                                                   │
│  entry_price = current market price (live from API)                            │
│  sl_price = POI zone lower boundary (zone_low)                                 │
│  sl_distance = entry_price - sl_price                                          │
│  tp_price = entry_price + (sl_distance × tp_multiplier)                        │
│                                                                                │
│  Example (tp_multiplier = 1.0):                                                │
│  - Entry: $100.00                                                              │
│  - SL: $98.00 (zone_low)                                                       │
│  - SL distance: $2.00                                                          │
│  - TP: $100.00 + ($2.00 × 1.0) = $102.00                                       │
│  - Risk/Reward: 1:1                                                            │
│                                                                                │
│  SHORT TRADE:                                                                  │
│  ────────────                                                                  │
│  entry_price = current market price (live from API)                            │
│  sl_price = POI zone upper boundary (zone_high)                                │
│  sl_distance = sl_price - entry_price                                          │
│  tp_price = entry_price - (sl_distance × tp_multiplier)                        │
│                                                                                │
│  Example (tp_multiplier = 1.0):                                                │
│  - Entry: $100.00                                                              │
│  - SL: $102.00 (zone_high)                                                     │
│  - SL distance: $2.00                                                          │
│  - TP: $100.00 - ($2.00 × 1.0) = $98.00                                        │
│  - Risk/Reward: 1:1                                                            │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### Adaptive TP Multiplier (Reward:Risk from SL distance % of entry)

When `risk_management.tp_multiplier_by_pattern.<pattern>.enabled` is `true`, the TP multiplier is chosen **dynamically** from a configurable table based on **SL distance as a percentage of entry price**, instead of using the fixed `tp_multiplier_bullish` / `tp_multiplier_bearish` / `tp_multiplier_ranged` values.

**Logic (at execution time):**

1. **sl_distance** = absolute distance from entry to stop loss (same as used for TP).
2. **distance_pct** = (sl_distance / entry_price) × 100  (SL distance as % of entry).
3. **SL clamp (optional)**: if `max_sl_distance_pct_cap` is set and the computed SL distance is larger than the cap, Service C **moves SL closer** so that \(\text{distance\_pct} = \text{cap}\).\n+4. **Lookup**: use the **first** bracket where `distance_pct < max_sl_distance_pct`; its `tp_multiplier` is the R:R used. If no bracket matches, use `default_multiplier`.

**Rationale:** Tighter stops (smaller distance % of entry) imply higher R:R target. Wider stops (larger %) use a lower R:R.

**Example:** distance_pct = 0.25% → first bracket with `max_sl_distance_pct > 0.25` is 0.3 → `tp_multiplier = 3` (3:1 R:R).  
**Example:** distance_pct = 1.2% → no bracket matches → `default_multiplier = 1.3`.

**Config:** See `risk_management.adaptive_tp_multiplier.max_sl_distance_pct_cap` for the shared clamp, and `risk_management.tp_multiplier_by_pattern` for per-pattern tables. Brackets are specified as a list of `{max_sl_distance_pct, tp_multiplier}` where `max_sl_distance_pct` is in **percent** (e.g. 0.1 = 0.1%, 1 = 1%). Brackets are checked in ascending order.

When adaptive TP is **disabled**, the fixed TP multipliers per market type are used as before.

#### Position Sizing

```
┌────────────────────────────────────────────────────────────────────────────────┐
│                       POSITION SIZING                                          │
├────────────────────────────────────────────────────────────────────────────────┤
│                                                                                │
│  Configuration:                                                                │
│  trade_amount_usdt = 50.0  (from config.yaml)                                  │
│                                                                                │
│  Calculation:                                                                  │
│  quantity = trade_amount_usdt / entry_price                                    │
│                                                                                │
│  Example:                                                                      │
│  - trade_amount_usdt = $50                                                     │
│  - entry_price = $0.0830                                                       │
│  - quantity = 50 / 0.0830 = 602.41 units                                       │
│                                                                                │
│  Minimum quantity check:                                                       │
│  if quantity < 0.001:                                                          │
│      quantity = 0.001  # Exchange minimum                                      │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

---

## Core Modules Reference

All shared analysis logic resides in `src/bot/core/`:

### swing_analysis.py

| Function | Parameters | Returns | Description |
|----------|------------|---------|-------------|
| `find_swing_points` | `df, lookback=3` | `(swing_highs, swing_lows)` | Detect local extrema |
| `detect_swing_clustering` | `swings, threshold=0.5` | `bool` | Check if swings are too close |
| `apply_bullish_criteria` | `df, highs, lows` | `(filtered_highs, filtered_lows)` | Filter for HH/unbroken lows |
| `apply_bearish_criteria` | `df, highs, lows` | `(filtered_highs, filtered_lows)` | Filter for unbroken highs/LL |
| `count_swing_patterns` | `highs, lows` | `{"HH", "HL", "LL", "LH"}` | Count pattern occurrences |
| `analyze_market_structure` | `df, candle_time, threshold` | `{direction, swings, delta}` | DTD algorithm |

### poi_zones.py

| Function | Parameters | Returns | Description |
|----------|------------|---------|-------------|
| `create_poi_zones_from_swings` | `df, highs, lows, max_r=2, max_s=2, direction` | `List[zone_dict]` | Create POI zones with direction-aware boundaries |

### fvg_analysis.py

| Function | Parameters | Returns | Description |
|----------|------------|---------|-------------|
| `find_fair_value_gaps` | `df, direction, min_gap=0.0005` | `List[fvg_dict]` | Detect FVG patterns |

### redis_keys.py

| Function | Parameters | Returns | Description |
|----------|------------|---------|-------------|
| `get_direction_key` | `symbol, prefix` | `str` | Generate `{prefix}:direction:{symbol}` |
| `get_liquidation_key` | `symbol, prefix` | `str` | Generate `{prefix}:liquidation:{symbol}` |
| `get_execution_key` | `symbol, prefix` | `str` | Generate `{prefix}:execution:{symbol}` |

---

## Configuration Reference

### DTD Algorithm Parameters

```yaml
redis:
  analysis_timeframe: "4h"        # Timeframe for market structure analysis (configurable)
  candle_time_hours: 4.0          # Candle duration (matches analysis_timeframe, configurable)
  dtd_threshold_per_hour: 0.005  # Threshold for trend classification (configurable)
  validation_candles: 70          # Number of candles to analyze (configurable)
  analysis_interval_seconds: 600  # Service A & B execution interval (configurable)
  execution_interval_seconds: 180 # Service C execution interval (configurable)
  direction_ttl: 30000           # TTL for direction data in seconds (configurable)
  liquidation_ttl: 180000        # TTL for liquidation zone data in seconds (configurable)
```

### Pattern Detection Parameters

```yaml
strategy:
  smart_money_execution:
    candles_required: 10              # Total candles to fetch (configurable)
    analysis_candles: 8               # Candles for analysis (configurable)
    swing_point_enabled: true         # Enable/disable swing point pattern (checked first)
    displacement_enabled: false      # Enable/disable displacement pattern (checked second)
    breakout_candle_enabled: false  # Enable/disable Breakout Candle (checked third)
    pattern_detection_lookback: 3     # Candles to scan for patterns (configurable)
    strong_wick_ratio: 0.35           # Strong wick ratio for Candle A (configurable)
    wick_respect_candles: 10          # Number of candles BEFORE Candle A that must respect swing level (configurable)
    wick_respect_ratio: 0.5           # Ratio of wick for respect level in Steps 2 & 3 (0.5 = 50%, configurable)
    confirmation_margin_percent: 0.0015  # Confirmation buffer (configurable)
    wick_respect_tolerance: 0.0       # Tolerance for wick validation (configurable)
    zone_breakout_confirmation_enabled: false  # Enable/disable Step 4 (configurable)
    execution_timeframe: "15m"        # Execution timeframe (configurable: 5m, 15m, 30m, etc.)
    trade_amount_usdt: 10.0           # Position size in USDT (configurable)
    sl_type: "behind_candle"          # Stop loss type: "behind_candle" or "liquidity_zone" (configurable)
```

### Risk Management Parameters

```yaml
risk_management:
  # Fixed TP multipliers (used when adaptive_tp_multiplier.enabled is false)
  tp_multiplier_bullish: 1.5          # TP multiplier for bullish market
  tp_multiplier_bearish: 1.5         # TP multiplier for bearish market
  tp_multiplier_ranged: 1.5          # TP multiplier for ranged market

  # Shared clamp for SL distance % (applies to all patterns)
  adaptive_tp_multiplier:
    max_sl_distance_pct_cap: 0.85     # Hard cap (in %) for SL distance (% of entry)
    enforce_max_sl_distance_pct: false # Deprecated: cap only clamps TP lookup
    default_multiplier: 1.3          # Used when distance_pct >= last bracket
    brackets: []                     # Deprecated when tp_multiplier_by_pattern is used

  # Per-pattern TP multiplier tables (preferred)
  tp_multiplier_by_pattern:
    swing_point:
      enabled: true
      default_multiplier: 1.3
      brackets:
        - max_sl_distance_pct: 0.1
          tp_multiplier: 10
        # ...
    displacement:
      enabled: true
      default_multiplier: 1.3
      brackets:
        - max_sl_distance_pct: 0.1
          tp_multiplier: 10
        # ...
    breakout_candle:
      enabled: true
      default_multiplier: 1.3
      brackets:
        - max_sl_distance_pct: 0.1
          tp_multiplier: 10
        # ...
```

---

## Data Flow and Pipeline

```
┌──────────────────────────────────────────────────────────────────────────────────────────┐
│                                    COMPLETE PIPELINE                                     │
└──────────────────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────────────┐
│ PHASE 1: MARKET STRUCTURE ANALYSIS (Service A - Configurable interval)                 │
├─────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                         │
│  ┌───────────────────┐                                                                  │
│  │ CoinDCX API       │                                                                  │
│  │ GET /candles      │                                                                  │
│  │ Configurable      │                                                                  │
│  │ timeframe × N     │                                                                  │
│  │ candles           │                                                                  │
│  └─────────┬─────────┘                                                                  │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         SWING DETECTION                                          │   │
│  │  find_swing_points(df, lookback=3)                                               │   │
│  │  ├── Iterate through candles [3, len-3]                                          │   │
│  │  ├── Check if high > all neighbors → swing_high                                  │   │
│  │  └── Check if low < all neighbors → swing_low                                    │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         DTD CALCULATION                                          │   │
│  │  analyze_market_structure(df, candle_time=config, threshold=config)              │   │
│  │  ├── start = first swing low                                                     │   │
│  │  ├── end = last swing high                                                       │   │
│  │  ├── delta_per_candle = (end-start)/start × 100 / span                           │   │
│  │  ├── delta_per_hour = delta_per_candle / candle_time_hours                       │   │
│  │  └── direction = bullish|bearish|ranged                                          │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         SWING FILTERING                                          │   │
│  │  if direction == "bullish":                                                      │   │
│  │      apply_bullish_criteria() → HH + unbroken lows                               │   │
│  │  elif direction == "bearish":                                                    │   │
│  │      apply_bearish_criteria() → unbroken highs + LL                              │   │
│  │  else:                                                                           │   │
│  │      use raw swings                                                              │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌───────────────────┐                                                                  │
│  │ Redis SETEX       │                                                                  │
│  │ smc:direction:SYM │                                                                  │
│  │ TTL: Configurable (redis.direction_ttl, default: 30000s)                            │
│  └───────────────────┘                                                                  │
│                                                                                         │
└─────────────────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────────────┐
│ PHASE 2: LIQUIDATION ZONE ANALYSIS (Service B - Configurable interval)                 │
├─────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                         │
│  ┌───────────────────┐                                                                  │
│  │ Redis GET         │                                                                  │
│  │ smc:direction:SYM │                                                                  │
│  │ {direction, swings}│                                                                 │
│  └─────────┬─────────┘                                                                  │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         POI ZONE CREATION                                        │   │
│  │  create_poi_zones_from_swings(df, highs, lows, direction)                        │   │
│  │  ├── Sort highs by price desc → top 2 → resistance zones                         │   │
│  │  ├── Sort lows by price asc → bottom 2 → support zones                           │   │
│  │  ├── Zone boundaries:                                                            │   │
│  │  │   ├── bullish/bearish: full candle [low, high]                                │   │
│  │  │   └── ranged: wick only [body_edge, extreme]                                  │   │
│  │  └── Return list of zone dicts                                                   │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         BOS DETECTION                                            │   │
│  │  Find breaks of structure:                                                       │   │
│  │  ├── Bullish: candle closes above swing high → prev candle = support POI         │   │
│  │  └── Bearish: candle closes below swing low → prev candle = resistance POI       │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         FVG DETECTION                                            │   │
│  │  find_fair_value_gaps(df, direction)                                             │   │
│  │  ├── Bullish FVG: C1.low > C3.high → support zone                                │   │
│  │  └── Bearish FVG: C3.low > C1.high → resistance zone                             │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌───────────────────┐                                                                  │
│  │ Redis SETEX       │                                                                  │
│  │ smc:liquidation:SYM│                                                                 │
│  │ TTL: Configurable (redis.liquidation_ttl, default: 180000s)                          │
│  └───────────────────┘                                                                  │
│                                                                                         │
└─────────────────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────────────┐
│ PHASE 3: TRADE EXECUTION (Service C - Configurable interval)                            │
├─────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                         │
│  ┌───────────────────┐                                                                  │
│  │ Redis KEYS        │                                                                  │
│  │ smc:liquidation:* │                                                                  │
│  │ Get active symbols│                                                                  │
│  └─────────┬─────────┘                                                                  │
│            │                                                                            │
│            ▼                                                                            │
│  ┌───────────────────┐                                                                  │
│  │ CoinDCX API       │                                                                  │
│  │ GET /candles      │                                                                  │
│  │ Configurable      │                                                                  │
│  │ execution         │                                                                  │
│  │ timeframe × N     │                                                                  │
│  │ candles           │                                                                  │
│  └─────────┬─────────┘                                                                  │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         ZONE CHECK                                               │   │
│  │  For each POI zone:                                                              │   │
│  │  ├── Check if candle A or B touches zone                                         │   │
│  │  │   (poi_low <= candle.low <= poi_high OR                                       │   │
│  │  │    poi_low <= candle.high <= poi_high)                                        │   │
│  │  └── If touched → proceed to pattern validation                                  │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         PATTERN VALIDATION                                       │   │
│  │  _check_reversal_pattern(candle_a, candle_b, direction, df)                      │   │
│  │  ├── Step 1: Strong wick check (lower_wick/range >= strong_wick_ratio)             │   │
│  │  ├── Step 1.5: Swing validation (prev 5 candles respect level)                   │   │
│  │  ├── Step 2: Confirmation (B closes beyond A + margin)                           │   │
│  │  └── Step 3: Failed auction (all candles after A, including developing,        │   │
│  │              must respect wick level via wick_respect_ratio, default 50%)       │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼ (if pattern valid)                                                         │
│  ┌─────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         TRADE EXECUTION                                          │   │
│  │  ├── Get live price from API                                                     │   │
│  │  ├── Calculate SL = zone boundary                                                │   │
│  │  ├── Calculate TP = entry ± (SL_distance × tp_multiplier)                        │   │
│  │  ├── Calculate quantity = trade_amount / entry_price                             │   │
│  │  ├── Check for existing position                                                 │   │
│  │  └── Place MARKET order with SL/TP                                               │   │
│  └─────────────────────────────────────────────────────────────────────────────────┘   │
│            │                                                                            │
│            ▼                                                                            │
│  ┌───────────────────┐     ┌───────────────────┐                                       │
│  │ CoinDCX API       │     │ MongoDB           │                                       │
│  │ POST /order       │     │ trades collection │                                       │
│  │ Market + SL/TP    │     │ Store trade data  │                                       │
│  └───────────────────┘     └───────────────────┘                                       │
│                                                                                         │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## Files Structure

```
src/bot/
├── core/                              # Shared analysis modules
│   ├── __init__.py                    # Module exports
│   ├── swing_analysis.py              # DTD algorithm, swing filtering
│   ├── poi_zones.py                   # POI zone creation
│   ├── fvg_analysis.py                # Fair Value Gap detection
│   ├── technical_indicators.py        # ATR, volatility calculations
│   ├── redis_keys.py                  # Key generation utilities
│   └── logger.py                      # Logging configuration
├── services/
│   └── smart_money/
│       ├── service_a_direction.py     # Direction analysis service
│       ├── service_b_liquidation.py   # Liquidation zone service
│       └── service_c_execution.py     # Trade execution service
└── exchange/
    └── coindcx_api.py                 # CoinDCX API wrapper

scripts/
├── validate_step1_direction.py        # Direction algorithm validation
├── validate_step2_liquidation.py      # Liquidation zone validation
├── validate_step3_execution.py        # Execution logic validation
└── monitor_services.py                # Real-time service monitoring

config.yaml                            # All configuration parameters
```
