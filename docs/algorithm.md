# Smart Money Concept (SMC) Trading Algorithm

A microservices-based trading system implementing Smart Money Concept analysis for cryptocurrency futures trading on CoinDCX.

## Architecture Overview

The system consists of three independent microservices communicating via Redis:

```
┌─────────────────────┐     ┌─────────────────────┐     ┌─────────────────────┐
│   Service A         │     │   Service B         │     │   Service C         │
│   Direction         │────▶│   Liquidation       │────▶│   Execution         │
│   (30m candles)     │     │   (30m candles)     │     │   (15m candles)     │
└─────────────────────┘     └─────────────────────┘     └─────────────────────┘
         │                           │                           │
         └───────────────────────────┴───────────────────────────┘
                                     │
                              ┌──────┴──────┐
                              │    Redis    │
                              └─────────────┘
```

---

## Service A: Direction Determination

**Purpose**: Analyzes market structure to determine trend direction (bullish, bearish, or ranged).

### Directional Trend Delta (DTD) Algorithm

The DTD algorithm measures the rate of price change normalized per hour to classify market direction.

#### Algorithm Steps

```
Step 1 — Detect Raw Swing Points
├── Swing High: Candle high > all candles within lookback period (default: 3) on both sides
└── Swing Low: Candle low < all candles within lookback period on both sides

Step 2 — Define Structure Boundaries
├── Start Point: First swing low (price, index)
└── End Point: Last swing high (price, index)

Step 3 — Calculate DTD Per Candle
└── delta_per_candle = (end_price - start_price) / start_price × 100 / candle_span

Step 4 — Convert to Per-Hour Rate
└── delta_per_hour = delta_per_candle / candle_time_hours

Step 5 — Classify Direction
├── If delta_per_hour >= +threshold → BULLISH
├── If delta_per_hour <= -threshold → BEARISH
└── Else → RANGED
```

#### Configuration Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `candle_time_hours` | 0.5 | Duration of one candle in hours (30m = 0.5h) |
| `dtd_threshold_per_hour` | 0.05 | Minimum % per hour for trend classification |
| `validation_candles` | 120 | Number of candles to analyze |

#### Example Output

```
Start: 0.0669 (candle 8)
End: 0.0830 (candle 107)
Delta per candle: 0.2443%
Delta per hour: 0.4887%
Threshold: ±0.05%
Result: BULLISH (0.4887% >= 0.05%)
```

### Swing Filtering by Direction

After determining direction, swing points are filtered based on structure criteria:

| Direction | Valid Highs | Valid Lows |
|-----------|-------------|------------|
| **BULLISH** | Higher Highs (each > all previous) | Unbroken lows (no subsequent candle broke below) |
| **BEARISH** | Unbroken highs (no subsequent candle broke above) | Lower Lows (each < all previous) |
| **RANGED** | Raw swings (no filtering) | Raw swings (no filtering) |

#### Bullish Criteria
- **Valid Highs**: Each swing high must be higher than ALL previous swing highs (Higher Highs pattern)
- **Valid Lows**: No candle after the swing low closed below it (unbroken support)

#### Bearish Criteria
- **Valid Highs**: No candle after the swing high closed above it (unbroken resistance)
- **Valid Lows**: Each swing low must be lower than ALL previous swing lows (Lower Lows pattern)

### Redis Output

Service A publishes direction data with key format: `smc:direction:{symbol}`

```json
{
  "symbol": "BTCUSDT",
  "direction": "bullish",
  "timeframe": "30m",
  "timestamp": "2026-01-25T12:00:00Z",
  "filtered_highs": [
    {"index": 10, "price": 42500.0},
    {"index": 25, "price": 43200.0}
  ],
  "filtered_lows": [
    {"index": 15, "price": 41800.0},
    {"index": 30, "price": 42100.0}
  ],
  "delta_per_hour": 0.4887
}
```

---

## Service B: Liquidation Zone Identification

**Purpose**: Identifies Point of Interest (POI) zones where smart money is likely to place orders.

### POI Zone Creation

POI zones are created from filtered swing points received from Service A.

#### Zone Types

| Zone Type | Source | Description |
|-----------|--------|-------------|
| **Resistance** | Swing Highs | Areas where price may face selling pressure |
| **Support** | Swing Lows | Areas where price may find buying support |

#### Zone Boundaries by Direction

| Direction | Resistance Zone | Support Zone |
|-----------|-----------------|--------------|
| **Bullish/Bearish** | Full candle range: `[low, high]` | Full candle range: `[low, high]` |
| **Ranged** | Upper wick: `[max(open, close), high]` | Lower wick: `[low, min(open, close)]` |

The ranged market uses wick-based zones for tighter precision:
- **Resistance (Upper Wick)**: Area of seller rejection at the top of the candle
- **Support (Lower Wick)**: Area of buyer rejection at the bottom of the candle

### Fair Value Gap (FVG) Detection

FVG identifies price imbalances where aggressive buying/selling occurred:

```
Bullish FVG (Gap Up):
├── Candle[i-2].high < Candle[i].low
└── Creates a gap that price may return to fill

Bearish FVG (Gap Down):
├── Candle[i-2].low > Candle[i].high
└── Creates a gap that price may return to fill
```

### Zone Selection

Service B selects the most significant zones:
- **Top N swing highs** (highest prices) → Resistance zones
- **Bottom N swing lows** (lowest prices) → Support zones

Default: 2 resistance + 2 support zones per symbol.

### Redis Output

Service B publishes liquidation data with key format: `smc:liquidation:{symbol}`

```json
{
  "symbol": "BTCUSDT",
  "direction": "bullish",
  "timeframe": "30m",
  "timestamp": "2026-01-25T12:00:00Z",
  "poi_zones": [
    {
      "zone_type": "support",
      "zone_low": 41500.0,
      "zone_high": 41800.0,
      "swing_price": 41600.0,
      "swing_idx": 15
    }
  ],
  "fvg_zones": [
    {
      "zone_type": "bullish_fvg",
      "zone_low": 42000.0,
      "zone_high": 42200.0
    }
  ]
}
```

---

## Service C: Trade Execution

**Purpose**: Monitors price action within POI zones and executes trades when reversal patterns form.

### Execution Logic

Service C runs every 1 minute, checking for:
1. Symbols with active POI zones from Service B
2. Current price within a POI zone
3. Valid reversal pattern formation

### Pattern Detection

#### Long Entry (Bullish Reversal in Support Zone)

```
Required Pattern:
├── Candle A: Forms a swing low with significant lower wick
│   └── Lower wick shows buyer rejection (wick ratio > threshold)
├── Candle B: Closes above Candle A's high + confirmation margin
│   └── Confirms bullish momentum
└── Zone Validation: Both candles respect the support zone
```

#### Short Entry (Bearish Reversal in Resistance Zone)

```
Required Pattern:
├── Candle A: Forms a swing high with significant upper wick
│   └── Upper wick shows seller rejection (wick ratio > threshold)
├── Candle B: Closes below Candle A's low - confirmation margin
│   └── Confirms bearish momentum
└── Zone Validation: Both candles respect the resistance zone
```

### Risk Management

| Parameter | Description |
|-----------|-------------|
| `confirmation_margin_percent` | 0.15% - Additional buffer for confirmation |
| `wick_respect_tolerance` | 0% - Tolerance for wick zone validation |
| `min_wick_ratio` | 0% - Minimum wick size relative to candle range |
| `tp_multiplier` | 1.0x - Take profit at 1.0x stop loss distance |

### Position Sizing

```
Entry Price = Current market price
Stop Loss = Candle A low (long) or Candle A high (short)
Take Profit = Entry ± (SL distance × tp_multiplier)
Quantity = trade_amount_usdt / entry_price
```

### Trade Execution Flow

```
1. Fetch active POI zones from Redis (Service B output)
2. For each symbol with POI zones:
   ├── Fetch recent 15m candles
   ├── Check if current price is within any POI zone
   ├── Scan for reversal pattern in last N candles
   └── If pattern found:
       ├── Calculate entry, SL, TP
       ├── Place market order via API
       └── Store trade in MongoDB
```

---

## Core Modules

All shared analysis logic resides in `src/bot/core/`:

| Module | Functions | Description |
|--------|-----------|-------------|
| `swing_analysis.py` | `find_swing_points`, `analyze_market_structure`, `apply_bullish_criteria`, `apply_bearish_criteria` | Swing detection and DTD algorithm |
| `poi_zones.py` | `create_poi_zones_from_swings` | POI zone creation with direction-aware logic |
| `fvg_analysis.py` | `find_fair_value_gaps` | Fair Value Gap detection |
| `technical_indicators.py` | `calculate_atr`, `calculate_volatility_percent` | Technical indicator calculations |
| `redis_keys.py` | `get_direction_key`, `get_liquidation_key`, `get_execution_key` | Consistent Redis key generation |

---

## Configuration

All parameters are configurable via `config.yaml`:

### Redis Section

```yaml
redis:
  host: "localhost"
  port: 6379
  direction_ttl: 3000          # 50 minutes TTL for direction data
  liquidation_ttl: 1800        # 30 minutes TTL for liquidation data
  analysis_interval_seconds: 600  # 10 minutes between analyses
  validation_candles: 120      # Candles for analysis
  
  # DTD Algorithm
  candle_time_hours: 0.5       # 30-minute candles
  dtd_threshold_per_hour: 0.05 # ±0.05% threshold
```

### Strategy Section

```yaml
strategy:
  smart_money_execution:
    candles_required: 10
    analysis_candles: 8
    pattern_detection_lookback: 3
    confirmation_margin_percent: 0.0015
    execution_timeframe: "15m"
    trade_amount_usdt: 50.0
```

---

## Validation Scripts

Validation scripts allow testing the algorithms against live data:

| Script | Purpose |
|--------|---------|
| `scripts/validate_step1_direction.py` | Test Service A's DTD algorithm |
| `scripts/validate_step2_liquidation.py` | Test Service B's POI zone creation |
| `scripts/validate_step3_execution.py` | Test Service C's pattern detection |

### Usage

```bash
# Validate direction analysis for a specific symbol
uv run python scripts/validate_step1_direction.py --symbol BTCUSDT

# Validate liquidation zones
uv run python scripts/validate_step2_liquidation.py --symbol BTCUSDT

# Validate execution logic
uv run python scripts/validate_step3_execution.py --symbol BTCUSDT
```

---

## Running the Services

### Prerequisites

1. Redis server running on localhost:6379
2. CoinDCX API credentials in `.env` file
3. Python 3.11+ with `uv` package manager

### Start All Services

```bash
# Start all three services
uv run python src/run_all_services.py

# Or start individually:
uv run python src/bot/services/smart_money/service_a_direction.py
uv run python src/bot/services/smart_money/service_b_liquidation.py
uv run python src/bot/services/smart_money/service_c_execution.py
```

### Monitor Services

```bash
# Monitor service output
uv run python scripts/monitor_services.py
```

---

## Data Flow Summary

```
┌──────────────────────────────────────────────────────────────────────────┐
│                         MARKET DATA (CoinDCX API)                        │
└──────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  SERVICE A: Direction Analysis                                           │
│  ┌─────────────────┐   ┌─────────────────┐   ┌─────────────────────────┐ │
│  │ Fetch 120       │──▶│ DTD Algorithm   │──▶│ Filter Swings           │ │
│  │ 30m candles     │   │ (Trend Delta)   │   │ (by direction)          │ │
│  └─────────────────┘   └─────────────────┘   └─────────────────────────┘ │
│                                                         │                │
│  Output: direction, filtered_highs, filtered_lows       │                │
└─────────────────────────────────────────────────────────┼────────────────┘
                                                          │
                                    ┌─────────────────────┘
                                    ▼
                              ┌──────────┐
                              │  Redis   │
                              └──────────┘
                                    │
                                    ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  SERVICE B: Liquidation Zone Analysis                                    │
│  ┌─────────────────┐   ┌─────────────────┐   ┌─────────────────────────┐ │
│  │ Read Direction  │──▶│ Create POI      │──▶│ Detect FVG              │ │
│  │ from Redis      │   │ Zones           │   │ Zones                   │ │
│  └─────────────────┘   └─────────────────┘   └─────────────────────────┘ │
│                                                         │                │
│  Output: poi_zones, fvg_zones                           │                │
└─────────────────────────────────────────────────────────┼────────────────┘
                                                          │
                                    ┌─────────────────────┘
                                    ▼
                              ┌──────────┐
                              │  Redis   │
                              └──────────┘
                                    │
                                    ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  SERVICE C: Trade Execution                                              │
│  ┌─────────────────┐   ┌─────────────────┐   ┌─────────────────────────┐ │
│  │ Read POI Zones  │──▶│ Check Price     │──▶│ Detect Reversal         │ │
│  │ from Redis      │   │ in Zone         │   │ Pattern                 │ │
│  └─────────────────┘   └─────────────────┘   └─────────────────────────┘ │
│                                    │                                     │
│                                    ▼                                     │
│                         ┌─────────────────┐                              │
│                         │ Execute Trade   │                              │
│                         │ (Market Order)  │                              │
│                         └─────────────────┘                              │
│  Output: Trade execution via CoinDCX API                                 │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## Algorithm Summary Table

| Component | Algorithm | Key Formula |
|-----------|-----------|-------------|
| **Swing Detection** | Local min/max | High/Low > all neighbors within lookback |
| **Direction** | DTD | `delta_per_hour = (end-start)/start × 100 / span / candle_hours` |
| **Classification** | Threshold | `≥+0.05%` = Bullish, `≤-0.05%` = Bearish, else Ranged |
| **POI Zones** | Swing Candle Range | Bullish/Bearish: Full candle, Ranged: Wick only |
| **FVG** | Gap Detection | `candle[i-2].high < candle[i].low` (bullish) |
| **Entry** | Pattern + Confirmation | Candle B closes beyond Candle A + margin |

---

## Files Structure

```
src/bot/
├── core/                    # Shared analysis modules
│   ├── swing_analysis.py    # DTD algorithm, swing filtering
│   ├── poi_zones.py         # POI zone creation
│   ├── fvg_analysis.py      # Fair Value Gap detection
│   ├── technical_indicators.py
│   └── redis_keys.py        # Key generation utilities
├── services/
│   └── smart_money/
│       ├── service_a_direction.py    # Direction service
│       ├── service_b_liquidation.py  # Liquidation service
│       └── service_c_execution.py    # Execution service
└── exchange/
    └── coindcx_api.py       # CoinDCX API wrapper

scripts/
├── validate_step1_direction.py   # Direction validation
├── validate_step2_liquidation.py # Liquidation validation
├── validate_step3_execution.py   # Execution validation
└── monitor_services.py           # Service monitoring

config.yaml                  # All configuration parameters
```
