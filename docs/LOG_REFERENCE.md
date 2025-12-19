# Trading Bot Log Reference

## Log Levels

### INFO Level (Current Setting)
You will see:
- ✅ Bot startup/shutdown messages
- ✅ Trading cycle start/end
- ✅ **Order placement messages** (when orders are placed)
- ✅ Trade execution confirmations
- ✅ Position updates
- ❌ Signal generation details (hidden)
- ❌ Why signals are rejected (hidden)

### DEBUG Level (Recommended for Troubleshooting)
You will see everything from INFO, plus:
- ✅ Signal generation attempts
- ✅ Why signals are rejected (market balance, breakout, aggression, etc.)
- ✅ Volume profile calculations
- ✅ Order flow analysis
- ✅ API requests/responses

## What Logs Appear When Orders Are Placed

### 1. Signal Generated (DEBUG level)
```
[SYMBOL] ✅ Signal generated: LONG @ 1.2345 SL=1.2300 TP=1.2400 Confidence=0.85
```

### 2. Order Placement (INFO level)
**Live Trading:**
```
🚀🚀🚀 Order placed: SYMBOL LONG Size=123.4567 @ 1.2345 SL=1.2300 TP=1.2400
```

**Paper Trading:**
```
🚀🚀🚀 [PAPER] Order placed: SYMBOL LONG Size=123.4567 @ 1.2345 SL=1.2300 TP=1.2400
```

### 3. Trade Execution Confirmation (INFO level)
```
🚀🚀🚀 ✅ Trade executed: SYMBOL LONG @ 1.2345
```

### 4. Position Updates (INFO level)
```
📊 Position update: SYMBOL LONG @ 1.2345 P&L=+$12.34 (+1.23%)
```

## Why You Might Not See Order Logs

If you only see "Starting trading cycle" and "Trading cycle completed" but no order logs, it means:

1. **No signals are being generated** - The strategy is not finding valid trading opportunities
2. **Signals are being rejected** - Signals are generated but fail validation (risk manager, position limits, etc.)

### Common Reasons Signals Are Rejected (DEBUG level shows these):

1. **Market not out of balance:**
   ```
   [SYMBOL] ❌ Market is balanced (not out of balance)
   ```

2. **No breakout detected:**
   ```
   [SYMBOL] ❌ No breakout on 5min (LONG): candle_size=0.0600 (need >0.4275), volume_ratio=0.70x (need >1.2x)
   ```

3. **No aggression trigger:**
   ```
   [SYMBOL] ❌ No aggression trigger on 1min
   ```

4. **Risk manager rejection:**
   ```
   [SYMBOL] ❌ Signal rejected by risk manager: Take profit 0.86% is below minimum 1.00%
   ```

5. **Position already open:**
   ```
   [SYMBOL] Cannot open position (max positions or already open)
   ```

## How to Enable Debug Logging

In `config.yaml`, change:
```yaml
logging:
  level: "DEBUG"  # Change from "INFO" to "DEBUG"
```

Then restart the bot to see detailed signal generation and rejection reasons.

## Log File Location

Logs are written to: `logs/bot.log`

You can tail the log file in real-time:
```bash
tail -f logs/bot.log
```

Or filter for order-related logs:
```bash
grep "🚀🚀🚀" logs/bot.log
```

