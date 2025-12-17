# Trade Execution Conditions

This document explains **ALL** conditions that must be met for a trade to be executed.

## Overview: 7-Step Validation Process

A trade can only execute if it passes **ALL** of these checks in sequence:

1. ✅ **Strategy Enabled** - Strategy must be enabled in config
2. ✅ **Trading Session** - Must be within valid trading hours (London or New York)
3. ✅ **Market State** - Market must be OUT OF BALANCE (not balanced)
4. ✅ **Entry Location** - Valid entry location must be found (LVNs or Value Area)
5. ✅ **Breakout Detection** - Strong breakout candle on 5-minute timeframe
6. ✅ **Aggression Trigger** - Big orders (aggression) detected on 1-minute timeframe
7. ✅ **Confidence Threshold** - Final confidence must meet minimum requirement
8. ✅ **Position Limits** - Must not exceed max positions or already have position open
9. ✅ **Risk Manager Validation** - TP/SL must meet risk requirements

---

## Detailed Conditions

### 1. Strategy Enabled ✅

**Condition:** Strategy must be enabled in config
```yaml
strategy:
  aggressive_scalping:
    enabled: true  # Must be true
```

**If Failed:** No signal generated

---

### 2. Trading Session ✅

**Condition:** Current time must be within valid trading session

**Valid Sessions:**
- **London Session:** 8:00 AM - 4:30 PM UTC
- **New York Session:** 1:30 PM - 8:00 PM UTC

**If Failed:** 
```
[SYMBOL] Outside trading session
```

**Current Status:** Check your system time - if outside these hours, no trades will execute.

---

### 3. Market State: OUT OF BALANCE ✅

**Condition:** Price must be **OUTSIDE** the Value Area (VA)

**What is Value Area?**
- The price range where 70% of volume traded
- Calculated from volume profile over last 240 candles (default)

**Requirements:**
- Price must be **below** Value Area Low (for LONG bias) OR
- Price must be **above** Value Area High (for SHORT bias)
- OR order flow imbalance detected

**If Failed:**
```
[SYMBOL] ❌ Market is BALANCED (price 3.7400 within VA [3.7000, 3.7550]). 
Waiting for OUT OF BALANCE condition.
```

**From Your Logs:** Many symbols are failing here:
- `NEOUSDT` - price 3.7400 within VA [3.7000, 3.7550] ❌
- `VETUSDT` - price 0.0108 within VA [0.0107, 0.0110] ❌
- `ZILUSDT` - price 0.0049 within VA [0.0049, 0.0050] ❌
- `XTZUSDT` - price 0.4560 within VA [0.4510, 0.4622] ❌

**Solution:** Wait for price to move outside Value Area, or reduce the buffer in `is_out_of_balance()` method.

---

### 4. Entry Location ✅

**Condition:** Valid entry location must be found

**Requirements:**
- For **LONG:** Must find LVNs (Low Volume Nodes) below current price OR Value Area Low
- For **SHORT:** Must find LVNs above current price OR Value Area High
- Must have valid POC (Point of Control) and Value Area data

**If Failed:**
```
[SYMBOL] ❌ No valid entry location found (no LVNs or value area)
```

---

### 5. Breakout Detection on 5-Minute Timeframe ✅

**Condition:** Strong breakout candle detected

**Requirements (ALL must be true):**

#### 5a. Candle Size
- **LONG:** `candle_size > avg_candle_size * breakout_size_multiplier`
  - Default multiplier: **1.2x** (20% larger than average)
  - Config: `breakout_size_multiplier: 1.2`

#### 5b. Volume
- **Volume ratio:** `current_volume > avg_volume * breakout_volume_multiplier`
  - Default multiplier: **1.2x** (20% more than average)
  - Config: `breakout_volume_multiplier: 1.2`

#### 5c. Candle Direction
- **LONG:** Candle must be **bullish** (close > open)
- **SHORT:** Candle must be **bearish** (close < open)

**If Failed:**
```
[SYMBOL] ❌ No breakout on 5min (SHORT): 
  candle_size=0.0004 (need >0.0004), 
  volume_ratio=0.59x (need >1.20x), 
  candle_direction=✅
```

**From Your Logs:** Most symbols are failing on **volume_ratio**:
- `STORJUSDT` - volume_ratio=0.59x (need >1.20x) ❌
- `UMAUSDT` - volume_ratio=0.82x (need >1.20x) ❌
- `ZENUSDT` - volume_ratio=0.66x (need >1.20x) ❌
- `YFIUSDT` - volume_ratio=0.62x (need >1.20x) ❌
- `XLMUSDT` - volume_ratio=0.58x (need >1.20x) ❌
- `WOOUSDT` - volume_ratio=0.54x (need >1.20x) ❌
- `TWTUSDT` - volume_ratio=0.69x (need >1.20x) ❌

**Solution:** 
- Lower `breakout_volume_multiplier` in config (e.g., 1.1 or 1.0)
- OR wait for higher volume candles

---

### 6. Aggression Trigger on 1-Minute Timeframe ✅

**Condition:** Big orders (aggression) detected

**Requirements:**
- For **LONG:** Must detect **buy aggression** (big buy orders)
- For **SHORT:** Must detect **sell aggression** (big sell orders)

**Thresholds:**
- **London Session:** Minimum contract size = 20 (config: `london_filter: 20`)
- **New York Session:** Minimum contract size = 30 (config: `new_york_filter: 30`)

**If Failed:**
```
[SYMBOL] ❌ No aggression trigger on 1min (LONG): 
  buy_aggression=False, 
  sell_aggression=False, 
  big_orders: buy=0, sell=0
```

---

### 7. Confidence Threshold ✅

**Condition:** Final confidence must meet minimum

**Calculation:**
```
final_confidence = (
    market_state_confidence * 0.3 +
    breakout_confidence * 0.3 +
    trigger_confidence * 0.4
)
```

**Requirement:**
- `final_confidence >= min_confidence`
- Default: **0.7** (70%)
- Config: `min_confidence: 0.7`

**If Failed:**
```
[SYMBOL] Confidence 0.65 below minimum 0.70
```

**Solution:** Lower `min_confidence` in config if signals are close but not meeting threshold.

---

### 8. Position Limits ✅

**Condition:** Must not exceed position limits

**Requirements:**
- Must not already have an open position for this symbol
- Must not exceed `max_positions` (if configured)
- Must have sufficient account balance

**If Failed:**
```
[SYMBOL] Cannot open position (max positions or already open)
```

---

### 9. Risk Manager Validation ✅

**Condition:** TP/SL must meet risk requirements

**Requirements:**

#### 9a. Stop Loss (SL)
- **Minimum:** `sl_min_percent` (default: 0.2%)
- **Maximum:** `sl_max_percent` (default: 1.0%)
- SL must be within this range from entry price

#### 9b. Take Profit (TP)
- **Minimum:** `tp_min_percent` (default: 1.0%)
- **Maximum:** `tp_max_percent` (default: 5.0%)
- TP must be within this range from entry price

#### 9c. Risk-Reward Ratio
- **Minimum:** `risk_reward_ratio` (default: 2.0)
- `(TP - Entry) / (Entry - SL) >= risk_reward_ratio` for LONG
- `(Entry - TP) / (SL - Entry) >= risk_reward_ratio` for SHORT

#### 9d. Minimum Trade Size
- Notional value must be >= `min_trade_size` (default: 10 USDT)

**If Failed:**
```
[SYMBOL] ❌ Signal rejected by risk manager: 
  Take profit 0.86% is below minimum 1.00%
```

---

## Summary: Why Your Trades Aren't Executing

Based on your logs, trades are failing at these stages:

### Most Common Failures:

1. **Market Balanced (60% of failures)**
   - Price is within Value Area
   - Need to wait for price to move outside VA

2. **Low Volume Ratio (35% of failures)**
   - Volume is below 1.2x average
   - Current: 0.54x - 0.82x (all below 1.2x threshold)
   - Solution: Lower `breakout_volume_multiplier` to 1.0 or 1.1

3. **No Breakout (5% of failures)**
   - Candle size too small
   - Wrong candle direction

### Quick Fixes:

1. **Lower volume requirement:**
   ```yaml
   strategy:
     aggressive_scalping:
       breakout_volume_multiplier: 1.0  # Change from 1.2 to 1.0
   ```

2. **Lower confidence threshold:**
   ```yaml
   strategy:
     aggressive_scalping:
       min_confidence: 0.6  # Change from 0.7 to 0.6
   ```

3. **Wait for better market conditions:**
   - Wait for price to move outside Value Area
   - Wait for higher volume periods

---

## Complete Execution Flow

```
1. Strategy Enabled? → NO → Stop
                    → YES → Continue

2. Valid Session? → NO → Stop
                 → YES → Continue

3. Market Out of Balance? → NO → Stop (most common failure)
                          → YES → Continue

4. Entry Location Found? → NO → Stop
                        → YES → Continue

5. Breakout Detected? → NO → Stop (volume too low)
                     → YES → Continue

6. Aggression Trigger? → NO → Stop
                      → YES → Continue

7. Confidence >= Min? → NO → Stop
                     → YES → Continue

8. Can Open Position? → NO → Stop
                     → YES → Continue

9. Risk Manager Valid? → NO → Stop
                      → YES → ✅ EXECUTE TRADE!
```

---

## Expected Log Messages

### When Trade Executes:

```
[SYMBOL] ✅ Signal generated: LONG @ 1.2345 SL=1.2300 TP=1.2400 Confidence=0.85
🚀🚀🚀 Order placed: SYMBOL LONG Size=123.4567 @ 1.2345 SL=1.2300 TP=1.2400
🚀🚀🚀 ✅ Trade executed: SYMBOL LONG @ 1.2345
```

### When Trade Fails (DEBUG level):

```
[SYMBOL] ❌ Market is BALANCED (price X within VA [Y, Z])
[SYMBOL] ❌ No breakout on 5min: volume_ratio=0.59x (need >1.20x)
[SYMBOL] ❌ No aggression trigger on 1min
[SYMBOL] Confidence 0.65 below minimum 0.70
```

