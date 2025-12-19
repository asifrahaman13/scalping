# Aggressive 5-Minute Scalping Strategy Implementation

## Overview

This implementation is based on Fabio Valentino's world-class scalping strategy as described in the strategy transcript. The strategy focuses on:

1. **Market State Analysis**: Identifying when the market is out of balance (imbalanced)
2. **Location Finding**: Using volume profile to find optimal entry points (LVNs, POC, Value Area)
3. **Aggression Detection**: Detecting big orders (20-30 contracts) as entry triggers
4. **Multi-Timeframe**: 5 minutes for analysis, 1 minute for execution

## Strategy Components

### 1. Market State Detection (`analyze_market_state`)

The strategy only trades when the market is **OUT OF BALANCE**:
- Price must be outside the value area (with 0.2% buffer)
- Order flow must show imbalance (strong directional movement)
- Volume must support the move

**Key Principle**: "We only trade when market is out of balance. When you see aggression and out of balance, the market needs to search for new balance."

### 2. Location Finding (`find_entry_location`)

Uses volume profile to identify:
- **Low Volume Nodes (LVNs)**: Areas with low transaction volume (best entry points)
- **Point of Control (POC)**: Price level with highest volume (target)
- **Value Area**: Price range containing 70% of volume
- **Swing Points**: Local highs/lows for stop loss placement

**Entry Rules**:
- **Long**: Enter near LVN below current price or value area low
- **Short**: Enter near LVN above current price or value area high
- **Stop Loss**: Below/above swing points or big order aggression level
- **Take Profit**: Previous POC or value area boundary

### 3. Breakout Detection (`detect_breakout`)

On 5-minute timeframe:
- Wait for strong breakout candle (1.5x average size)
- Volume must be 1.5x average
- Candle must be in the expected direction

**Key Principle**: "Wait for the breakout candle. You put the stop loss here. You target either."

### 4. Aggression Trigger (`check_aggression_trigger`)

On 1-minute timeframe:
- Detect big orders (aggression):
  - **London Session**: 20+ contracts
  - **New York Session**: 30+ contracts
- Look for volume spikes (2x average volume)
- Confirm direction matches expected move

**Key Principle**: "When there is direction, location, and aggression your ability to predict is zero but your ability to read is 100."

### 5. Session Management

- **New York Session** (9:30 AM - 4:00 PM EST): Preferred for trend following
- **London Session** (8:00 AM - 4:30 PM GMT): Can work for mean reversion
- **Off Hours**: No trading

## Signal Generation Flow

```
1. Check if in valid trading session
   ↓
2. Analyze market state (balanced vs imbalanced)
   ↓ (if imbalanced)
3. Find entry location using volume profile
   ↓
4. Detect breakout on 5-minute timeframe
   ↓ (if breakout detected)
5. Check for aggression trigger on 1-minute timeframe
   ↓ (if aggression detected)
6. Generate signal with entry, stop loss, take profit
   ↓
7. Validate confidence threshold (default: 70%)
   ↓
8. Execute trade
```

## Key Strategy Rules

### Entry Requirements

1. ✅ Market must be OUT OF BALANCE (not balanced)
2. ✅ Clear direction (long or short)
3. ✅ Breakout detected on 5-minute timeframe
4. ✅ Aggression (big orders) detected on 1-minute timeframe
5. ✅ Entry location identified (LVN or value area)
6. ✅ Confidence >= minimum threshold (70%)

### Risk Management

- **Stop Loss**: 
  - Above/below big order aggression level
  - Or below/above swing points
  - Minimum 0.2%, Maximum 1%
  
- **Take Profit**: 
  - Previous balance area (POC)
  - Or value area boundary
  - Minimum 1%, Maximum 5%
  
- **Risk-Reward**: Minimum 1:2 ratio

### Position Management

- **Trailing Stop**: Activated after 0.5% profit
- **Trailing Distance**: 0.3% below/above current price
- **Take Profit Updates**: Adjusted to maintain risk-reward ratio

## Configuration

See `config.yaml.example` for full configuration options.

### Key Settings

```yaml
strategy:
  aggressive_scalping:
    enabled: true
    min_confidence: 0.7  # Minimum confidence (0-1)
    profile_window: 240  # Volume profile window
    london_filter: 20  # Big order filter for London
    new_york_filter: 30  # Big order filter for New York
```

## Implementation Details

### Order Flow Detection

Since we don't have access to actual order flow data (big orders/bubbles), the implementation approximates using:
- Volume spikes (2x average volume)
- Strong price movements with volume
- Volume-price divergence analysis

### Volume Profile

Uses rolling window of 240 candles (default) to build volume histogram:
- Identifies POC (Point of Control)
- Calculates Value Area (70% of volume)
- Finds Low Volume Nodes (LVNs)

### Market State

Determines if market is balanced or imbalanced by:
- Checking if price is outside value area
- Analyzing order flow imbalance
- Measuring directional strength

## Usage

1. **Setup Environment**:
   ```bash
   cp .env.example .env
   # Add your CoinDCX API credentials
   ```

2. **Configure Bot**:
   ```bash
   cp config.yaml.example config.yaml
   # Adjust settings as needed
   ```

3. **Run Bot**:
   ```bash
   python run_bot.py
   ```

## Important Notes

1. **Start with Paper Trading**: Always test in paper mode first
2. **Session Timing**: Strategy works best during New York session
3. **Market Conditions**: Requires volatile markets with good volume
4. **Risk Management**: Never risk more than you can afford to lose
5. **Monitoring**: Monitor bot closely, especially when starting

## Strategy Philosophy

As Fabio Valentino explains:
- "You are not predicting what the market is doing. You are waiting."
- "When you see aggression you don't have a huge stop loss... you can get protected exactly above the big sell aggression."
- "The probability that the market will reverse from [POC] 70% of the time. So we are going to take out the full position."

This strategy focuses on **reading** the market, not **predicting** it. It waits for clear signals (out of balance + location + aggression) before entering trades.

