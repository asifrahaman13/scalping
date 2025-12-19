# Backtesting Guide

## Overview

The backtesting module allows you to test the aggressive scalping strategy on historical data to understand performance before going live.

## Features

- **Historical Data Simulation**: Tests strategy on past market data
- **Performance Metrics**: Comprehensive statistics including win rate, profit factor, Sharpe ratio, drawdown
- **Trade Analysis**: Detailed trade-by-trade breakdown
- **Multi-Symbol Support**: Test multiple symbols simultaneously
- **Date Range Support**: Test specific time periods

## Usage

### Basic Usage

```bash
# Backtest a single symbol for last 30 days
python run_backtest.py --symbol BTCUSDT --days 30

# Backtest multiple symbols
python run_backtest.py --symbols BTCUSDT ETHUSDT SOLUSDT --days 30

# Backtest with specific date range
python run_backtest.py --symbol BTCUSDT --start-date 2024-01-01 --end-date 2024-01-31

# Backtest all symbols from config.yaml
python run_backtest.py --days 30
```

### Command Line Options

- `--symbol`: Single symbol to backtest (e.g., BTCUSDT)
- `--symbols`: Multiple symbols (space-separated)
- `--start-date`: Start date in YYYY-MM-DD format
- `--end-date`: End date in YYYY-MM-DD format
- `--days`: Number of days to backtest (default: 30)
- `--config`: Path to config file (default: config.yaml)

### Examples

```bash
# Test BTCUSDT for last 7 days
python run_backtest.py --symbol BTCUSDT --days 7

# Test multiple coins for specific period
python run_backtest.py --symbols BTCUSDT ETHUSDT --start-date 2024-12-01 --end-date 2024-12-07

# Test with custom config
python run_backtest.py --symbol BTCUSDT --days 30 --config my_config.yaml
```

## Performance Metrics

The backtest provides comprehensive metrics:

### Balance Metrics
- **Initial Balance**: Starting capital
- **Final Balance**: Ending capital
- **Total P&L**: Profit/Loss in USDT
- **Total Return**: Percentage return

### Trade Statistics
- **Total Trades**: Number of trades executed
- **Winning Trades**: Number of profitable trades
- **Losing Trades**: Number of losing trades
- **Win Rate**: Percentage of winning trades

### Performance Indicators
- **Profit Factor**: Gross profit / Gross loss (higher is better, >1.0 is profitable)
- **Sharpe Ratio**: Risk-adjusted return (higher is better, >1.0 is good)
- **Max Drawdown**: Largest peak-to-trough decline
- **Average Win**: Average profit per winning trade
- **Average Loss**: Average loss per losing trade
- **Largest Win**: Best single trade
- **Largest Loss**: Worst single trade

## Understanding Results

### Good Performance Indicators
- ✅ **Win Rate**: >50% (for scalping, 40-60% is typical)
- ✅ **Profit Factor**: >1.5 (indicates profitable strategy)
- ✅ **Sharpe Ratio**: >1.0 (good risk-adjusted returns)
- ✅ **Max Drawdown**: <20% (manageable risk)
- ✅ **Consistent Daily P&L**: Steady performance

### Warning Signs
- ⚠️ **Low Win Rate**: <30% (may indicate strategy issues)
- ⚠️ **Profit Factor**: <1.0 (losing strategy)
- ⚠️ **High Drawdown**: >30% (excessive risk)
- ⚠️ **Large Losses**: Average loss much larger than average win

## Example Output

```
============================================================
BACKTEST RESULTS: BTCUSDT
============================================================
Period: 2024-12-01 to 2024-12-31

Balance:
  Initial: $10,000.00
  Final:   $12,450.00
  P&L:     $2,450.00 (+24.50%)

Trades:
  Total:   45
  Wins:    28 (62.2%)
  Losses:  17

Performance:
  Profit Factor:  2.15
  Sharpe Ratio:   1.85
  Max Drawdown:   $850.00 (8.50%)

Win/Loss Stats:
  Avg Win:  $245.50
  Avg Loss: $115.20
  Largest Win:  $1,250.00
  Largest Loss: $450.00
============================================================
```

## Tips for Effective Backtesting

1. **Test Multiple Time Periods**: Test during different market conditions (bull, bear, sideways)

2. **Test Multiple Symbols**: Different coins may have different performance characteristics

3. **Review Trade Logs**: Look at individual trades to understand what's working

4. **Compare Configurations**: Test different parameter settings to optimize performance

5. **Consider Market Conditions**: Results may vary based on volatility and trends

6. **Start Small**: Test with shorter periods first, then expand

## Limitations

- **Slippage**: Real trading has slippage, backtest assumes perfect execution
- **Liquidity**: Assumes all orders fill at expected prices
- **Market Impact**: Large orders may affect prices (not modeled)
- **API Delays**: Real-time data delays not simulated
- **Emotional Factors**: No psychological pressure in backtesting

## Next Steps

After backtesting:

1. **Analyze Results**: Review metrics and identify strengths/weaknesses
2. **Optimize Parameters**: Adjust strategy settings based on results
3. **Paper Trade**: Test in paper trading mode before going live
4. **Start Small**: Begin with small position sizes when going live
5. **Monitor Closely**: Watch performance and adjust as needed

## Troubleshooting

### No Trades Generated
- Check if market conditions meet strategy requirements
- Verify data availability for the time period
- Check confidence threshold settings

### Poor Performance
- Review individual trades to understand failures
- Check if market conditions match strategy assumptions
- Consider adjusting risk parameters

### Data Issues
- Ensure API credentials are set in .env
- Check internet connection
- Verify date ranges are valid

