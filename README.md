# Smart Money Concept Trading System

A sophisticated cryptocurrency trading system implementing the Smart Money Concept (SMC) methodology using a distributed microservices architecture. The system identifies high-probability trading opportunities based on market structure analysis, Point of Interest (POI) zones, and institutional trading patterns.

## 🎯 Overview

The Smart Money Concept trading system consists of three specialized microservices that work together to identify and execute trades based on institutional market behavior:

- **Service A (Direction)**: Analyzes market structure using swing points and determines bullish/bearish/ranged market direction
- **Service B (Liquidation)**: Identifies Points of Interest (POI) zones using Break of Structure (BOS) and Fair Value Gap (FVG) analysis
- **Service C (Execution)**: Monitors POI zones and executes trades when reversal patterns form within configurable timeframes

## ⭐ Key Features

- **Smart Money Concept Implementation**: Based on institutional trading patterns and market structure analysis
- **Microservices Architecture**: Distributed services communicating via Redis for scalability and reliability
- **Real-time Analysis**: Continuous monitoring of market structure and POI zones
- **Configurable Timeframes**: Support for multiple timeframe analysis (5m, 15m, 30m, 1h, etc.)
- **Advanced Pattern Recognition**: Detects swing points, BOS events, FVG formations, and reversal patterns
- **Risk Management**: Automatic position sizing, stop-loss, and take-profit placement
- **Comprehensive Validation**: Built-in validation scripts for testing and debugging
- **REST API Integration**: Direct integration with CoinDCX exchange API
- **Production Ready**: Designed for 24/7 operation with proper error handling and logging

## 🏗️ Architecture

```
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Service A     │    │   Service B     │    │   Service C     │
│   Direction     │───▶│  Liquidation    │───▶│   Execution     │
│   Analysis      │    │   POI Zones     │    │   Trading       │
│                 │    │                 │    │                 │
│ • Market Structure│  │ • BOS Detection │  │ • Pattern        │
│ • Swing Points    │  │ • FVG Analysis  │  │ • Order Execution│
│ • Direction       │  │ • POI Zones     │  │ • Risk Mgmt      │
│   Determination   │  │                 │  │                 │
└─────────────────┘    └─────────────────┘    └─────────────────┘
         │                       │                       │
         └───────────────────────┼───────────────────────┘
                                 │
                    ┌─────────────────┐
                    │     Redis       │
                    │   Data Store    │
                    └─────────────────┘
```

### Service A: Direction Analysis
- Analyzes configurable timeframe candles for market structure (default: 4h)
- Identifies swing highs/lows and break of structure events
- Determines overall market direction (bullish/bearish/ranged)
- Publishes direction data to Redis with configurable TTL

### Service B: Liquidation Zones
- Consumes direction data from Service A
- Analyzes market structure for BOS (Break of Structure) events
- Detects FVG (Fair Value Gap) formations
- Identifies and publishes POI (Point of Interest) zones to Redis

### Service C: Pattern Execution
- Monitors symbols with active POI zones from Service B
- Fetches configurable execution timeframe candles (default: 15m)
- Detects reversal patterns within POI zones
- Executes trades with automatic SL/TP placement
- Runs at configurable intervals (default: 3 minutes)

## 🚀 Quick Start

### Prerequisites
- Python 3.8+
- Redis server
- CoinDCX API credentials
- uv package manager (recommended)

### Installation
```bash
# Clone the repository
git clone <repository-url>
cd scalping

# Install dependencies
uv sync

# Copy environment template
cp .env.example .env

# Edit .env with your API credentials
nano .env
```

### MongoDB Setup (Optional)
```bash
# Install MongoDB for trade data storage
sudo apt install mongodb  # Ubuntu/Debian
sudo systemctl start mongod

# Trade data is automatically saved to MongoDB if enabled
```

### Configuration
Configuration is split into **4 files** under `configs/`:
- `configs/shared.yaml` (shared: redis connection, market symbols, risk, logging, exchange, mongodb, etc.)
- `configs/service_a.yaml` (Service A overrides)
- `configs/service_b.yaml` (Service B overrides)
- `configs/service_c.yaml` (Service C overrides)

### Running the System
```bash
# From project root - run all services together
uv run python src/run_all_services.py

# Or run individual services
uv run python src/bot/services/smart_money/service_a_direction.py
uv run python src/bot/services/smart_money/service_b_liquidation.py
uv run python src/bot/services/smart_money/service_c_execution.py
```

## 📊 Smart Money Concept Methodology

### Market Structure Analysis
- **Higher Highs (HH)**: Sequence of higher highs indicates bullish trend
- **Higher Lows (HL)**: Sequence of higher lows confirms bullish trend
- **Lower Highs (LH)**: Sequence of lower highs indicates bearish trend
- **Lower Lows (LL)**: Sequence of lower lows confirms bearish trend

### Break of Structure (BOS)
- **Bullish BOS**: Price breaks above previous swing high
- **Bearish BOS**: Price breaks below previous swing low
- BOS events create new POI zones for potential reversals

### Fair Value Gap (FVG)
- **Bullish FVG**: Gap between candles where C1.low > C3.high
- **Bearish FVG**: Gap between candles where C1.high < C3.low
- FVG areas act as magnetic zones for price action

### Reversal Patterns
- **Bullish Reversal**: 2-candle pattern with swing low confirmation
- **Bearish Reversal**: 2-candle pattern with swing high confirmation
- Patterns must form within active POI zones

## 🔧 Configuration

### Strategy Configuration
```yaml
strategy:
  smart_money_execution:
    enabled: true
    candles_required: 10
    analysis_candles: 8
    pattern_detection_lookback: 2
    strong_wick_ratio: 0.35
    confirmation_margin_percent: 0.0015
    wick_respect_tolerance: 0.0
    execution_timeframe: "15m"  # Configurable: 5m, 15m, 30m, etc.
```

### Risk Management
```yaml
trading:
  risk_per_trade: 0.01
  max_open_positions: 5
  cycle_interval: 10
```

### Redis Configuration
```yaml
redis:
  host: "localhost"
  port: 6379
  db: 0
  analysis_timeframe: "4h"        # Configurable timeframe for Service A & B
  analysis_interval_seconds: 600  # Configurable interval for Service A & B (default: 10 min)
  execution_interval_seconds: 180 # Configurable interval for Service C (default: 3 min)
  direction_ttl: 30000           # Configurable TTL for direction data (default: 5 min)
  liquidation_ttl: 180000         # Configurable TTL for liquidation zones (default: 30 min)
  validation_candles: 70         # Configurable number of candles for analysis
```

## 🧪 Validation & Testing

### Validation Scripts
```bash
# Validate Service A (Direction Analysis)
uv run python scripts/validate_step1_direction.py --symbol BTCUSDT

# Validate Service B (POI Zone Detection)
uv run python scripts/validate_step2_liquidation.py --symbol ETHUSDT

# Validate Service C (Pattern Execution)
uv run python scripts/validate_step3_execution.py --symbol ADAUSDT
```

### Testing Tools
```bash
# Test direction detection for multiple symbols
python scripts/test_direction_poi_system.py

# Monitor service health and logs
python scripts/monitor_services.py
```

## 📈 Trading Logic

### Entry Conditions
**Long Position (Bullish Reversal):**
- Market direction: Bullish (from Service A)
- Active POI zone: Support zone (from Service B)
- Pattern: 2-candle bullish reversal within zone
- Candle A: Swing low (no lower lows in previous 5 candles)
- Candle B: Closes 0.15% above Candle A's high
- Risk management: SL at swing low, TP at 2x risk distance

**Short Position (Bearish Reversal):**
- Market direction: Bearish (from Service A)
- Active POI zone: Resistance zone (from Service B)
- Pattern: 2-candle bearish reversal within zone
- Candle A: Swing high (no higher highs in previous 5 candles)
- Candle B: Closes 0.15% below Candle A's low
- Risk management: SL at swing high, TP at 2x risk distance

### Position Management
- **Stop Loss**: Placed at pattern swing point (A high/low)
- **Take Profit**: 2x the stop loss distance (configurable)
- **Max Positions**: Limited to prevent overexposure
- **Risk per Trade**: Configurable percentage of account balance

## 📋 API Reference

### Service A Endpoints
- **Direction Analysis**: Analyzes market structure and publishes direction
- **Redis Keys**: `smc:direction:{symbol}` with direction data
- **Update Frequency**: Configurable interval (default: 10 minutes, via `redis.analysis_interval_seconds`)

### Service B Endpoints
- **POI Zone Detection**: Finds BOS and FVG zones
- **Redis Keys**: `smc:zones:{symbol}` with zone data
- **Dependencies**: Requires direction data from Service A

### Service C Endpoints
- **Pattern Execution**: Monitors zones and executes trades
- **Dependencies**: Requires zone data from Service B
- **Execution Frequency**: Configurable interval (default: 3 minutes, via `redis.execution_interval_seconds`)

## 🔒 Security & Risk Management

- **API Key Security**: Keys stored in environment variables only
- **Position Limits**: Maximum concurrent positions enforced
- **Risk Controls**: Per-trade risk limits and total exposure limits
- **Error Handling**: Comprehensive error handling and recovery
- **Logging**: All actions logged for audit and debugging

## 🤝 Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for detailed setup and development instructions.

## 📄 License

This project is licensed under the MIT License - see the LICENSE file for details.

## ⚠️ Disclaimer

This software is for educational and research purposes only. Trading cryptocurrencies involves substantial risk of loss and is not suitable for every investor. The developers are not responsible for any financial losses incurred through the use of this software. Always test thoroughly in paper trading mode before deploying with real funds.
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
├── configs/                 # Split configs (shared + per-service)
│   ├── shared.yaml
│   ├── service_a.yaml
│   ├── service_b.yaml
│   └── service_c.yaml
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
# Trading strategies implemented directly in services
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

Log levels can be configured in `configs/shared.yaml`.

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

Set logging level to `DEBUG` in `configs/shared.yaml`:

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
