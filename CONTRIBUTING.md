# Contributing to Smart Money Concept Trading System

This guide provides comprehensive instructions for setting up the development environment, running the services, and contributing to the Smart Money Concept trading system.

## 🛠️ Development Setup

### Prerequisites

- **Python 3.8+** (recommended: 3.11+)
- **Redis Server** (for data storage and inter-service communication)
- **CoinDCX API credentials** (for live trading)
- **uv package manager** (recommended for dependency management)

### Installation

1. **Clone the repository**
   ```bash
   git clone <repository-url>
   cd scalping
   ```

2. **Install dependencies using uv**
   ```bash
   uv sync
   ```

3. **Set up MongoDB** (for trade data storage)
   ```bash
   # Install MongoDB
   sudo apt install mongodb  # Ubuntu/Debian
   # brew install mongodb/brew/mongodb-community  # macOS

   # Start MongoDB service
   sudo systemctl start mongod  # Linux systemd
   # brew services start mongodb/brew/mongodb-community  # macOS
   ```

4. **Set up environment variables**
   ```bash
   cp .env.example .env
   # Edit .env with your CoinDCX API credentials
   nano .env
   ```

4. **Verify Redis is running**
   ```bash
   redis-cli ping  # Should respond with "PONG"
   ```

## 🚀 Running the Services

### Quick Start Commands

**From Project Root** (`/home/asifr/code/scalping/scalping/`):
```bash
# Run all services together (recommended)
python src/run_all_services.py

# Run individual services
PYTHONPATH=src python src/bot/services/smart_money/service_a_direction.py
PYTHONPATH=src python src/bot/services/smart_money/service_b_liquidation.py
PYTHONPATH=src python src/bot/services/smart_money/service_c_execution.py
```

**From src/ Directory** (`/home/asifr/code/scalping/scalping/src/`):
```bash
# Run all services together
python run_all_services.py

# Run individual services
python bot/services/smart_money/service_a_direction.py
python bot/services/smart_money/service_b_liquidation.py
python bot/services/smart_money/service_c_execution.py
```

### Service Descriptions

#### Service A: Direction Analysis
- **Purpose**: Analyzes market structure and determines bullish/bearish/ranged direction
- **Timeframe**: Configurable (default: 4h, via `redis.analysis_timeframe`)
- **Output**: Direction data stored in Redis with configurable TTL (default: 5 minutes, via `redis.direction_ttl`)
- **Interval**: Configurable (default: 10 minutes, via `redis.analysis_interval_seconds`)

#### Service B: Liquidation Zones
- **Purpose**: Identifies Points of Interest (POI) using BOS and FVG analysis
- **Dependencies**: Requires direction data from Service A
- **Timeframe**: Configurable (default: 4h, via `redis.analysis_timeframe`)
- **Output**: POI zone data stored in Redis with configurable TTL (default: 30 minutes, via `redis.liquidation_ttl`)
- **Interval**: Configurable (default: 10 minutes, via `redis.analysis_interval_seconds`)

#### Service C: Pattern Execution
- **Purpose**: Monitors POI zones and executes trades on reversal patterns
- **Dependencies**: Requires POI zone data from Service B
- **Timeframe**: Configurable (default: 15-minute candles, via `strategy.smart_money_execution.execution_timeframe`)
- **Interval**: Configurable (default: 3 minutes, via `redis.execution_interval_seconds`)

## 🧪 Validation & Testing

### Validation Scripts

The system includes comprehensive validation scripts to test each service independently:

#### 1. Direction Validation (Service A)
```bash
# Validate direction analysis for specific symbols
uv run python scripts/validate_step1_direction.py --symbol BTCUSDT
python scripts/validate_step1_direction.py --symbol ETHUSDT --timeframe 4h

# Validate multiple symbols
python scripts/validate_step1_direction.py --symbol BTCUSDT --symbol ETHUSDT

# Test with Redis persistence
python scripts/validate_step1_direction.py --symbol BTCUSDT --test-redis
```

**What it validates:**
- Market structure analysis (HH/HL vs LH/LL)
- Swing point detection
- Direction determination logic
- Redis data persistence

#### 2. POI Zone Validation (Service B)
```bash
# Validate POI zone detection
uv run python scripts/validate_step2_liquidation.py --symbol BTCUSDT
python scripts/validate_step2_liquidation.py --symbol ETHUSDT --timeframe 4h

# Test FVG detection specifically
python scripts/validate_step2_liquidation.py --symbol ADAUSDT
```

**What it validates:**
- BOS (Break of Structure) detection
- FVG (Fair Value Gap) identification
- POI zone creation and filtering
- Directional zone filtering (support in bullish, resistance in bearish)

#### 3. Pattern Execution Validation (Service C)
```bash
# Validate pattern execution logic
python scripts/validate_step3_execution.py --symbol BTCUSDT
python scripts/validate_step3_execution.py --symbol ETHUSDT --timeframe 15m
```

**What it validates:**
- Reversal pattern detection
- POI zone monitoring
- Trade setup calculations (entry, SL, TP)
- Risk management logic

### Testing Tools

#### Direction & POI System Tester
```bash
# Test direction detection across multiple symbols
python scripts/test_direction_poi_system.py

# Quick test with first 3 symbols
python scripts/test_direction_poi_system.py --quick

# Test specific symbols
python scripts/test_direction_poi_system.py --symbols BTCUSDT ETHUSDT
```

#### Service Monitoring
```bash
# Monitor all service health and logs
python scripts/monitor_services.py

# Monitor with custom log level
LOG_LEVEL=DEBUG python scripts/monitor_services.py
```

### Configuration Validation
```bash
# Check service configuration
python scripts/check_service_config.py
```

## 🔧 Configuration

### Main Configuration File

Edit `config.yaml` to customize system behavior:

```yaml
# Trading parameters
trading:
  mode: "live"  # "live" or "paper"
  risk_per_trade: 0.01  # 1% risk per trade
  max_open_positions: 5
  cycle_interval: 10  # seconds between cycles

# Symbol selection
symbols:
  - BTCUSDT
  - ETHUSDT
  - ADAUSDT

# Strategy parameters
strategy:
  smart_money_execution:
    enabled: true
    execution_timeframe: "15m"  # Configurable: 5m, 15m, 30m, 1h, etc.
    candles_required: 10
    pattern_detection_lookback: 2

# Redis configuration
redis:
  host: "localhost"
  port: 6379
  analysis_timeframe: "4h"        # Configurable timeframe for Service A & B
  analysis_interval_seconds: 600  # Configurable interval for Service A & B (default: 10 min)
  execution_interval_seconds: 180  # Configurable interval for Service C (default: 3 min)
  direction_ttl: 30000           # Configurable TTL for direction data (default: 5 min)
  liquidation_ttl: 180000         # Configurable TTL for liquidation zones (default: 30 min)
  validation_candles: 70          # Configurable number of candles for analysis

# Risk management
risk_management:
  tp_multiplier: 2.0  # TP at 2x SL distance
  sl_min_percent: 0.002  # 0.2% minimum stop loss
  sl_max_percent: 0.06  # 6.0% maximum stop loss
```

### Environment Variables

Create `.env` file with your API credentials:

```bash
# CoinDCX API Credentials
COINDCX_API_KEY=your_api_key_here
COINDCX_API_SECRET=your_api_secret_here

# Optional: Redis configuration
REDIS_HOST=localhost
REDIS_PORT=6379
REDIS_PASSWORD=
```

## 🐛 Debugging & Troubleshooting

### Common Issues

#### 1. "ModuleNotFoundError: No module named 'bot'"
**Solution**: Use proper PYTHONPATH
```bash
# From project root
PYTHONPATH=src python src/bot/services/smart_money/service_a_direction.py

# Or cd to src first
cd src && python bot/services/smart_money/service_a_direction.py
```

#### 2. "config.yaml not found"
**Solution**: Run from correct directory or check config path
```bash
# From project root with PYTHONPATH
PYTHONPATH=src python src/bot/services/smart_money/service_a_direction.py

# From src directory
cd src && python bot/services/smart_money/service_a_direction.py
```

#### 3. "COINDCX_API_KEY not set"
**Solution**: Set API credentials in `.env` file
```bash
# Create .env file
cp .env.example .env
# Edit with your credentials
nano .env
```

#### 4. Redis connection errors
**Solution**: Ensure Redis is running
```bash
# Start Redis
sudo systemctl start redis-server

# Test connection
redis-cli ping
```

### Log Analysis

#### Service Logs
```bash
# Check service logs
tail -f logs/bot.log

# Filter by service
grep "service_a" logs/bot.log
grep "service_b" logs/bot.log
grep "service_c" logs/bot.log
```

#### Debug Mode
```bash
# Run with debug logging
LOG_LEVEL=DEBUG python src/run_all_services.py

# Or set in config.yaml
logging:
  level: "DEBUG"
```

### Performance Monitoring

#### Redis Data Inspection
```bash
# Check direction data
redis-cli KEYS "smc:direction:*"

# Check zone data
redis-cli KEYS "smc:zones:*"

# View specific data
redis-cli GET "smc:direction:BTCUSDT"
```

## 🧪 Testing Strategy

### Unit Testing
```bash
# Run specific tests (when implemented)
python -m pytest tests/

# Run with coverage
python -m pytest --cov=src tests/
```

### Integration Testing
```bash
# Test full pipeline
python scripts/test_direction_poi_system.py --symbols BTCUSDT ETHUSDT

# Validate all services
python scripts/validate_step1_direction.py --symbol BTCUSDT
python scripts/validate_step2_liquidation.py --symbol BTCUSDT
python scripts/validate_step3_execution.py --symbol BTCUSDT
```

### Paper Trading Mode
```yaml
# In config.yaml
trading:
  mode: "paper"  # Set to "paper" for testing without real trades
```

## 📊 Performance Analysis

### Backtesting
```bash
# Run backtest for all configured symbols
uv run python scripts/backtest_simple.py

# Run backtest for specific symbols
uv run python scripts/backtest_simple.py --symbols BTCUSDT ETHUSDT

# Run with custom candle count (default: 120 4h candles)
uv run python scripts/backtest_simple.py --candles 200
```

**Backtest Features:**
- Reuses production Service A/B/C logic for consistency
- Outputs Excel file with trade details and timestamps (IST)
- Per-symbol, per-pattern, and per-market-direction statistics
- Tracks open trades that didn't hit SL/TP

**Output Location:** `logs/backtest_YYYYMMDD_HHMMSS.xlsx`

### Trade Analysis
```bash
# Analyze trade logs
python scripts/analyze_trades.py --days 30

# Export to CSV
python scripts/export_trades.py --format csv
```

## 🔄 Development Workflow

### Code Changes
1. **Create feature branch**
   ```bash
   git checkout -b feature/new-feature
   ```

2. **Make changes**
   ```bash
   # Edit code
   # Test changes
   python scripts/validate_step1_direction.py --symbol BTCUSDT
   ```

3. **Run validation**
   ```bash
   # Test all validation scripts
   ./validate_all.sh
   ```

4. **Commit changes**
   ```bash
   git add .
   git commit -m "feat: add new feature"
   ```

### Code Quality
```bash
# Run linting
ruff check src/
ruff format src/

# Type checking (if implemented)
mypy src/
```

## 📚 Key Concepts

### Smart Money Concept (SMC)
- **Market Structure**: HH/HL (bullish) vs LH/LL (bearish)
- **Break of Structure (BOS)**: Price breaking swing points
- **Fair Value Gap (FVG)**: Gaps created by institutional activity
- **Point of Interest (POI)**: Zones where price is likely to react

### Trading Logic
- **Service A**: Determines market direction using structure analysis
- **Service B**: Finds POI zones using BOS and FVG detection
- **Service C**: Executes trades when patterns form in POI zones

### Risk Management
- Position sizing based on risk percentage
- Stop loss at swing points
- Take profit at configurable risk multiples
- Maximum concurrent position limits

## 🏗️ Code Architecture

### Clean Code Principles

The codebase follows these design principles:

1. **Single Responsibility Principle (SRP)**: Each method does one thing only
2. **Abstraction**: Abstract interfaces (`*ServiceInterface`) define contracts
3. **Dataclasses**: Immutable configuration and result structures
4. **Code Reuse**: Validation scripts and backtest reuse service methods

### Service Structure

Each service follows this pattern:

```python
# Data classes for configuration and results
@dataclass
class ServiceConfig:
    param1: str
    param2: int

# Abstract interface
class ServiceInterface(ABC):
    @abstractmethod
    async def analyze_symbol(self, symbol: str) -> Result:
        pass

# Implementation
class Service(ServiceInterface):
    def __init__(self, config_path: str):
        self._config = self._parse_config()
    
    # Single-responsibility methods
    def _fetch_data(self) -> Data: ...
    def _process_data(self, data: Data) -> Result: ...
    def _publish_result(self, result: Result) -> None: ...
```

### Code Reuse in Backtest

The backtest script (`scripts/backtest_simple.py`) reuses service methods directly:

```python
# Initialize services for their methods
self._direction_service = DirectionService(config_path)
self._execution_service = ExecutionService(config_path)

# Reuse pattern detection
pattern = self._execution_service._detect_breakout_candle_in_zone(df, bias, poi_low, poi_high, symbol)

# Reuse TP multiplier calculation
tp_mult, _, _ = self._execution_service._get_pattern_tp_multiplier(pattern_type, sl_distance, entry_price)
```

For detailed architecture diagrams, see [docs/architecture.md](docs/architecture.md)

## 🤝 Support

### Documentation
- [README.md](README.md) - Project overview and setup
- [docs/algorithm.md](docs/algorithm.md) - Detailed algorithm documentation
- [docs/architecture.md](docs/architecture.md) - Service architecture and code structure

### Getting Help
1. Check existing documentation
2. Run validation scripts to diagnose issues
3. Review logs for error details
4. Test in paper trading mode first

### Reporting Issues
When reporting bugs or issues:
1. Include full error messages
2. Provide config.yaml (without API keys)
3. Include relevant log excerpts
4. Describe steps to reproduce
5. Note environment details (Python version, OS, etc.)

---

**Happy contributing! 🚀**

Remember: Always test in paper trading mode before deploying live strategies. The Smart Money Concept system is designed for sophisticated trading but requires careful validation and risk management.