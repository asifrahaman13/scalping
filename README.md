# CoinDCX Futures Scalping Bot

A fully automated crypto futures scalping bot for CoinDCX that uses multiple technical indicators and confluence-based trading strategies.

## ⭐ Features

- **Multi-Indicator Confluence Trading**: Only trades when SuperTrend, VWAP, RSI, candlestick patterns, support/resistance, and volume all align
- **Multi-Timeframe Analysis**: Uses higher timeframe (30m) for signal generation and lower timeframe (5m) for precise entry timing
- **24/7 Automated Execution**: Runs continuously with automatic reconnection
- **Risk Management**: Automatic position sizing, stop loss, and take profit placement
- **Paper Trading Mode**: Test strategies without risking real funds
- **Backtesting Engine**: Validate strategies on historical data with date range support
- **Real-time WebSocket Support**: Low-latency price updates
- **Comprehensive Logging**: Track all trades and decisions
- **Order Execution Logging**: Automatically logs all order executions to Excel with full indicator metrics
- **Confidence Thresholds**: Min/max confidence filters to avoid overfitted or unrealistic signals

## 📋 Strategy Overview

The bot follows a strict confluence-based approach with multi-timeframe analysis:

1. **SuperTrend** (Primary Filter): Only trades in the direction of the SuperTrend
2. **VWAP Positioning**: Price must be near VWAP (not too far to avoid FOMO)
3. **RSI Confirmation**: RSI must be in acceptable range (45-60 for longs, 40-55 for shorts)
4. **Candlestick Patterns**: Detects bullish/bearish reversal patterns on entry timeframe (5m)
5. **Support/Resistance**: Entries near key S/R levels
6. **Volume Analysis**: Volume must confirm the direction
7. **Multi-Timeframe**: Uses 30m candles for signal generation, 5m candles for entry timing
8. **Confidence Filtering**: Min/max confidence thresholds to filter out overfitted signals

### Entry Rules

**LONG Entry Requirements:**

- ✅ SuperTrend is bullish (green) - **REQUIRED**
- ✅ Price above VWAP (0.3% to 1.0% distance) - **REQUIRED**
- ✅ RSI between 45-60 (sweet spot, not oversold/overbought) - **REQUIRED**
- ✅ Volume confirming direction (1.5x average) - **REQUIRED**
- ✅ Bullish candlestick pattern detected on 5m timeframe (preferred)
- ✅ Price bouncing from support or VWAP
- ✅ Confidence between min (65%) and max (81%) thresholds

**SHORT Entry Requirements:**

- ✅ SuperTrend is bearish (red) - **REQUIRED**
- ✅ Price below VWAP (-0.3% to -1.0% distance) - **REQUIRED**
- ✅ RSI between 40-55 (sweet spot) - **REQUIRED**
- ✅ Volume confirming direction (1.5x average) - **REQUIRED**
- ✅ Bearish candlestick pattern detected on 5m timeframe (preferred)
- ✅ Price rejecting from resistance
- ✅ Confidence between min (65%) and max (81%) thresholds

### Risk Management

- **Stop Loss**: 0.65% per trade (optimized for 5-minute scalping)
- **Take Profit**: 1.7% per trade (targeting 1:2.7 RRR)
- **Position Sizing**: Based on risk per trade (configurable)
- **Max Positions**: 1 open position at a time
- **Confidence Thresholds**: Min 65%, Max 81% (filters overfitted signals)

## 🚀 Installation

### Prerequisites

- Python 3.12+
- CoinDCX API credentials (for live trading)

### Setup

1. Clone the repository:

```bash
git clone <repository-url>
cd trade
```

2. Install dependencies using `uv`:

```bash
uv sync
```

3. Create a `.env` file (copy from `.env.example`):

```bash
cp .env.example .env
```

4. Add your CoinDCX API credentials to `.env`:

```
COINDCX_API_KEY=your_api_key_here
COINDCX_API_SECRET=your_api_secret_here
```

5. Configure the bot in `config.yaml` (see Configuration section)

## ⚙️ Configuration

Edit `config.yaml` to customize:

- **Trading Mode**: `paper` or `live`
- **Risk Parameters**: Stop loss, take profit, position sizing
- **Indicator Settings**: Periods, multipliers, thresholds
- **Market Settings**: Timeframe, symbols, leverage
- **Logging**: Log levels and file paths

### Key Configuration Options

```yaml
trading:
  mode: "paper"  # Start with paper trading!
  risk_per_trade: 0.01  # 1% risk per trade

risk_management:
  stop_loss_percent: 0.008  # 0.8%
  take_profit_percent: 0.017  # 1.7%
  risk_reward_ratio: 2.0

market:
  timeframe: "1m"  # 1-minute candles
  symbols: []  # Empty = trade all available futures
```

## 🎯 Usage

### Run the Bot

```bash
# Activate virtual environment (if using uv)
source .venv/bin/activate

# Run the bot
python -m src.main
```

### Paper Trading

The bot runs in paper trading mode by default. All trades are simulated and logged without using real funds.

### Live Trading

⚠️ **WARNING**: Only enable live trading after thorough backtesting and paper trading validation!

1. Set `mode: "live"` in `config.yaml`
2. Ensure API credentials are correct
3. Start with small position sizes
4. Monitor closely

## 📊 Backtesting

The bot includes a comprehensive backtesting module with date range support. See [docs/BACKTEST_GUIDE.md](docs/BACKTEST_GUIDE.md) for detailed documentation.

### Quick Start

```bash
# Run backtest with date range from config.yaml
python tests/run_backtest.py

# Test specific symbols with date range
python tests/run_backtest.py --symbols BTCUSDT ETHUSDT --start-date 2024-12-01 --end-date 2024-12-07

# Test with custom balance and timeframe
python tests/run_backtest.py --symbol BTCUSDT --balance 10000 --days 7 --timeframe 30m
```

### Key Features

- **Date Range Support**: Specify exact start and end dates in config or command line
- **Multi-Timeframe**: Supports different timeframes for signal generation and entry timing
- **Shared Balance Mode**: Realistic simulation with shared balance across symbols
- **Comprehensive Metrics**: Win rate, profit factor, drawdown, and more
- **Excel Export**: Results exported to Excel for analysis

## 📁 Project Structure

```
trade/
├── config.yaml              # Bot configuration
├── pyproject.toml           # Project dependencies
├── README.md                 # This file
├── src/
│   ├── main.py              # Entry point
│   └── bot/
│       ├── core/            # Core modules
│       │   ├── logger.py
│       │   ├── risk_manager.py
│       │   ├── signal_engine.py
│       │   └── order_logger.py  # Order execution logging
│       ├── indicators/      # Technical indicators
│       │   ├── supertrend.py
│       │   ├── vwap.py
│       │   ├── rsi.py
│       │   ├── volume.py
│       │   ├── sr_levels.py
│       │   └── candle_patterns.py
│       ├── exchange/        # Exchange integration
│       │   ├── coindcx_api.py
│       │   └── order_manager.py
│       ├── strategies/      # Trading strategies
│       │   └── scalping_strategy.py
│       ├── backtesting/     # Backtesting engine
│       │   ├── backtester.py
│       │   └── shared_balance.py
│       └── main.py          # Bot orchestrator
├── tests/                   # Backtesting scripts
│   └── run_backtest.py      # Main backtest runner
├── logs/                    # Log files (created automatically)
│   └── order_executions.xlsx  # Order execution log (Excel)
└── res/                     # Backtest results (Excel files)
```

## 📝 Logging

The bot logs all activities:

- **Console**: Real-time output
- **File**: `logs/bot.log` (rotating)
- **Trades**: `logs/trades.log` (all trade executions)
- **Order Executions**: `logs/order_executions.xlsx` (Excel file with all order details and indicator metrics)

The order execution log includes:

- Order details (type, price, quantity, SL/TP)
- All indicator values at execution time (RSI, SuperTrend, VWAP, Volume, Candle Patterns)
- Signal confidence and reasons
- Position sizing and margin information

Log levels can be configured in `config.yaml`.

## ⚠️ Important Notes

1. **Start with Paper Trading**: Always test in paper mode first
2. **Backtest Thoroughly**: Validate strategies on historical data
3. **Risk Management**: Never risk more than you can afford to lose
4. **API Security**: Keep your API keys secure and use read-only keys if possible
5. **Market Conditions**: The bot works best in trending markets with good volume
6. **Monitoring**: Monitor the bot regularly, especially when starting

## 🔧 Troubleshooting

### Common Issues

1. **No trades executing**: Check that all confluence conditions are met (see logs)
2. **API errors**: Verify API credentials and permissions
3. **WebSocket disconnections**: The bot will auto-reconnect
4. **Insufficient data**: Ensure enough historical candles are available

### Debug Mode

Set logging level to `DEBUG` in `config.yaml`:

```yaml
logging:
  level: "DEBUG"
```

## 📚 CoinDCX API Documentation

Refer to the official CoinDCX API documentation:

- https://docs.coindcx.com/#markets-details

**Note**: The API endpoints in the code may need adjustment based on the actual CoinDCX API structure. Review the official documentation and update `coindcx_api.py` accordingly.

## 🤝 Contributing

Contributions are welcome! Please:

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Test thoroughly
5. Submit a pull request

## 📄 License

This project is for educational purposes. Use at your own risk.

## ⚠️ Disclaimer

**This software is provided "as is" without warranty of any kind. Trading cryptocurrencies involves substantial risk of loss. Past performance does not guarantee future results. Always trade responsibly and never risk more than you can afford to lose.**

## 🎯 Strategy Summary (Quick Reference)

- Follow SuperTrend direction (PRIMARY FILTER - REQUIRED)
- Enter near VWAP (0.3-1.0% distance - REQUIRED)
- Confirm with RSI (45-60 for longs, 40-55 for shorts - REQUIRED)
- Confirm with volume (1.5x average - REQUIRED)
- Prefer candlestick pattern confirmation on 5m timeframe
- Confidence must be between 65% and 81%
- Use 30m candles for signals, 5m candles for entry timing
- Always set SL (0.65%) and TP (1.7%) immediately
- All orders logged to Excel with full metrics

---

**Happy Trading! 🚀**
