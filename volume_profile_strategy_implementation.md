# Trend-Based Volume Profile Strategy - Directional Touch Entries

## Strategy Overview
This strategy implements a **simplified trend + touch methodology** for volume profile trading. Instead of complex momentum analysis and retests, it focuses on **directional price approaches** to **trend-based institutional levels**.

## Key Strategy Components

### 1. Trend Period Identification
- **Clear Trends Only**: Identify periods with **significant institutional uptrends or downtrends** (not random volume accumulations)
- **Trend Threshold**: Only create levels from periods with meaningful price movement (>0.5% over trend window)
- **Volume Profile Creation**: Generate POC/VAL/VAH levels specifically for these trend periods
- **Level Storage**: Maintain separate collections for uptrend and downtrend levels

### 2. Price Approach Detection
- **Directional Monitoring**: Track if price is **moving toward** any stored institutional level
- **Approach Validation**: Ensure price is genuinely approaching (decreasing distance to level)
- **Multi-Level Scanning**: Check all trend-based levels simultaneously for touch opportunities

### 3. Touch-Based Entry Logic
- **From Above + Touch = LONG**: If price approached from above and touches VAL/VAH/POC → **LONG entry**
- **From Below + Touch = SHORT**: If price approached from below and touches VAL/VAH/POC → **SHORT entry**
- **Immediate Execution**: Enter at **current price** immediately upon touch detection
- **No Waiting**: No retest confirmation needed - touch = entry

### 3. Entry Strategy - Directional Touch with Rejection Confirmation

#### **LONG Entry (3-Step Process):**
1. **Approach Detection**: Price approaches from **ABOVE** a trend-based institutional level
2. **Touch Confirmation**: Price comes within tolerance distance of the level
3. **Rejection Confirmation**: Wait for price to **reverse upward** (fail to go lower)
4. **Entry Trigger**: Enter LONG at **current price** only after confirmed rejection

#### **SHORT Entry (3-Step Process):**
1. **Approach Detection**: Price approaches from **BELOW** a trend-based institutional level
2. **Touch Confirmation**: Price comes within tolerance distance of the level
3. **Rejection Confirmation**: Wait for price to **reverse downward** (fail to go higher)
4. **Entry Trigger**: Enter SHORT at **current price** only after confirmed rejection

#### **Key Principle:**
- **Rejection Confirmation Required**: Price must show rejection behavior before entry
- **Failed Breakout = Entry**: Only enter when price approaches but fails to continue
- **Direction-Based Logic**: Approach direction determines entry direction
- **Confirmation Improves Quality**: Eliminates entries where price just touches and continues

### 4. Risk Management - Historical Institutional Barrier Principle

#### Stop Loss Placement:
- **Rule**: "Stop-loss goes BEHIND a heavy volume barrier"
- **Logic**: Place stop loss behind **any** historical institutional resistance/support level
- **Implementation**:
  - For LONG trades: Stop loss below the next historical resistance level (VAH or POC above entry)
  - For SHORT trades: Stop loss above the next historical support level (VAL or POC below entry)
  - Use **any** historical institutional level as a barrier, not just current profile

#### Take Profit Placement:
- **Rule**: "Take profit goes BEFORE a heavy volume barrier"
- **Logic**: Exit before price reaches the next historical institutional support/resistance
- **Implementation**:
  - For SHORT trades: Take profit at the next historical support level (VAL or POC below entry)
  - For LONG trades: Take profit at the next historical resistance level (VAH or POC above entry)
  - Target **any** historical institutional level opposite to trade direction

### 5. Trade Filters and Validation

#### Minimum Distance Filter:
- Entry must be at least 0.5% away from target historical POC level
- Prevents entries too close to target institutional zone

#### Historical Level Validation:
- Ensure target POC has been identified from historical analysis
- Validate that price has genuinely separated from the target POC
- Confirm target POC is still relevant (within retention period)

#### Multi-Level Context:
- Use most relevant historical VAL/VAH pair for the target POC
- Ensure entry direction aligns with historical imbalance context
- Validate risk-reward using historical barrier levels

### 6. Implementation Architecture

#### Data Requirements:
- **Primary Data**: 1-minute OHLCV candles (240+ candles for historical analysis)
- **Rolling Volume Profiles**: Multiple profiles calculated over different time windows
- **Historical Level Storage**: Per-symbol storage of institutional levels with retention logic
- **Real-time Updates**: Continuous recalculation of historical levels as new candles form

#### Core Components:
1. **HistoricalLevelTracker**: Maintains rolling institutional levels from multiple timeframes
2. **MultiPOCVolumeProfileCalculator**: Computes POC/VAL/VAH from various historical windows
3. **MarketStateAnalyzer**: Determines balance/imbalance against ALL historical value areas
4. **MultiPOCEntrySignalGenerator**: Identifies entries targeting any historical POC level
5. **HistoricalBarrierRiskManager**: Calculates stops/targets using all historical institutional levels
6. **LevelRetentionManager**: Manages level cleanup and relevance over time

#### Signal Generation Algorithm:

```python
def generate_signal(symbol, current_price, df_1m):
    # Step 1: Update trend-based levels for this symbol
    update_trend_levels(symbol, df_1m)

    # Step 2: Get recent prices for approach analysis
    recent_prices = df_1m['close'].tail(10).values

    # Step 3: Check all trend levels for touch opportunities
    for level_data in all_trend_levels:
        for level_price in [level_data['poc'], level_data['val'], level_data['vah']]:
            # Step 3a: Check if price is approaching/touching this level
            if not check_price_approaching_level(current_price, level_price, recent_prices):
                continue

            # Step 3b: Get approach direction
            approach_direction = get_approach_direction(current_price, level_price, recent_prices)
            if approach_direction == "unknown":
                continue

            # Step 3c: CONFIRMATION - Has price been rejected at this level?
            if not confirm_level_rejection(current_price, level_price, recent_prices, approach_direction):
                # Price is touching but hasn't shown rejection yet - wait
                continue

            # Step 4: Determine entry direction based on approach
            if approach_direction == "from_above":
                direction = "long"    # Rejection from above = LONG
            elif approach_direction == "from_below":
                direction = "short"   # Rejection from below = SHORT
            else:
                continue

            # Step 5: Calculate risk management
            stop_loss = calculate_stop_loss_for_touch(direction, current_price, level_price)
            take_profit = calculate_take_profit_for_touch(direction, current_price, level_price)

            # Step 6: Validate risk-reward
            risk = abs(current_price - stop_loss)
            reward = abs(take_profit - current_price)
            if reward / risk < 1.0:
                continue

            # Step 7: Return signal
            return {
                'direction': direction,
                'entry_price': current_price,
                'stop_loss': stop_loss,
                'take_profit': take_profit,
                'touched_level': level_price,
                'approach_direction': approach_direction,
                'trend_type': level_data['trend_type']
            }

    return None  # No confirmed rejection signals found
```

### 7. Technical Implementation Details

#### Historical Volume Profile Calculation:
- Rolling window analysis over multiple timeframes (50, 75, 100, 150, 200, 240 candles)
- Histogram binning approach with 30 price bins per profile
- Level aggregation and deduplication across time windows
- Retention logic to maintain level relevance over time

#### Directional Touch with Rejection Confirmation:
- Identify trend periods with significant institutional activity (>0.5% moves)
- Create POC/VAL/VAH levels specifically from these trend periods
- Monitor price approach direction to all stored levels simultaneously
- Wait for rejection confirmation before triggering entry (price fails to continue through level)
- Only enter after confirmed rejection behavior at the institutional level

#### Historical Institutional Barrier Risk Management:
- Stop losses placed behind any historical institutional level
- Take profits targeted at next historical institutional barrier
- Multi-level risk-reward validation using historical context
- Dynamic barrier selection based on trade direction and entry level

### 8. Performance Monitoring

#### Key Metrics to Track:
- Win rate at POC retests
- Average profit/loss per trade
- Maximum drawdown
- Profit factor
- Volume profile accuracy over time

#### Validation Checks:
- Backtesting against historical data
- Forward testing in live conditions
- Volume profile stability analysis

### 9. Configuration Parameters

```yaml
# Volume Profile Strategy Configuration
aggressive_scalping:
  enabled: true
  min_confidence: 0.85
  analysis_timeframe: "1m"      # ALL analysis on 1m
  execution_timeframe: "1m"     # ALL execution on 1m

  # Historical Analysis
  historical_window: 240        # 240 candles for historical analysis
  level_retention_period: 100   # Keep levels for 100 candles

  # Volume Profile Settings
  profile_timeframe: "1m"       # ALL profiling on 1m
  lookback_candles: 50          # Current profile window
  profile_bins: 30              # Price bins for histogram
  value_area_percentage: 0.70   # 70% of volume defines value area
  hvn_threshold_multiplier: 1.5 # High volume node threshold
  lvn_threshold_multiplier: 0.5 # Low volume node threshold

  # Entry Conditions
  min_separation_percent: 0.005    # 0.5% minimum separation from POC
  min_distance_from_poc: 0.005     # 0.5% minimum distance for entry
  max_wait_time_candles: 20        # Maximum candles to wait for retest

  # Risk Management
  stop_loss_buffer_percent: 0.001  # 0.1% buffer for stops
  take_profit_buffer_percent: 0.001 # 0.1% buffer for targets
  max_risk_reward_ratio: 3.0        # Maximum risk-reward ratio

  # Data Requirements
  analysis_candles: 240         # 1m candles for analysis (~4 hours)
  profile_candles: 240          # Historical analysis window
  execution_candles: 50         # Recent candles for execution
```

### 10. Simplified Algorithm: Trend-Based Directional Touch

#### The Core Strategy:
- **Trend Periods**: Only create levels from periods with **clear institutional trends** (>0.5% significant moves)
- **Directional Approach**: Monitor which direction price approaches institutional levels
- **Touch Logic**:
  - **From Above + Touch** → **LONG** (expecting support/bounce)
  - **From Below + Touch** → **SHORT** (expecting resistance/rejection)
- **Immediate Entry**: Enter at **current price** instantly upon touch detection

#### Key Principles Implemented:
1. **Trend-Only Levels**: Institutional levels created exclusively from significant trend periods
2. **Directional Logic**: Entry direction based solely on approach direction
3. **Rejection Confirmation**: Wait for price to fail going further (rejection confirmation)
4. **Multi-Level Scanning**: All trend-based levels actively monitored simultaneously

#### Why This Algorithm Works:
- **Institutional Relevance**: Only uses levels from periods with clear institutional activity
- **Quality Confirmation**: Rejection confirmation filters out weak touches
- **Higher Probability**: Only enters when price shows actual rejection behavior
- **Risk Reduction**: Eliminates entries where price just touches and continues through

This implementation plan provides a complete framework for coding the **enhanced volume profile strategy** with **historical institutional level tracking**, adapted for 1-minute timeframe execution. The strategy now captures institutional activity from multiple time periods, allowing entries at **any historical POC level** that still holds institutional significance, significantly expanding the strategy's effectiveness beyond single-profile analysis.