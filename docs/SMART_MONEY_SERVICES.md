# Smart Money Concept Services

This document explains how to run the Smart Money Concept trading system services.

## Overview

The Smart Money Concept implementation uses 3 microservices that communicate via Redis:

1. **Service A (Direction)**: Analyzes market structure to determine bullish/bearish/ranged trends
2. **Service B (Liquidation)**: Identifies liquidation zones and areas of interest based on direction
3. **Service C (Execution)**: Monitors for reversal patterns and executes trades

## Prerequisites

1. **Environment Setup**:
   ```bash
   cp .env.example .env
   # Edit .env with your actual CoinDCX API keys
   ```

2. **Redis Server**:
   ```bash
   sudo apt install redis-server
   sudo systemctl start redis-server
   sudo systemctl enable redis-server
   ```

## Running Individual Services

### Service A: Direction Service

Continuously monitors 150 1-hour candles for market structure analysis.

```bash
# Run Direction Service
python run_direction_service.py

# Or directly:
python -m bot.services.smart_money.service_a_direction
```

**What it does:**
- Fetches 150 1-hour candles for comprehensive swing analysis
- Identifies swing highs and swing lows across timeframe
- **Bullish**: Price breaks above recent swing high
- **Bearish**: Price breaks below swing low OR shows lower highs + lower lows
- **Ranged**: No clear structure break or trend
- Publishes direction data to Redis: `smc:direction:{symbol}`
- Runs every 10 minutes by default (configurable in config.yaml)

**Configuration:**
```yaml
redis:
  analysis_interval_seconds: 600  # 10 minutes (change this value)
```

### Service B: Liquidation Zone Service

Identifies liquidation zones based on direction data from Service A.

```bash
# Run Liquidation Zone Service
python run_liquidation_service.py

# Or directly:
python -m bot.services.smart_money.service_b_liquidation
```

**What it does:**
- Reads direction data from Service A: `smc:direction:{symbol}`
- Analyzes latest 180 candles to find impulse origin candle
- **Bullish:** Finds last bearish candle immediately before bullish impulse leg that creates Higher High
- **Bearish:** Finds last bullish candle immediately before bearish impulse leg that creates Lower Low
- Uses that candle's high/low range as the liquidation zone (with 0.02% tolerance)
- Publishes liquidation zone data to Redis: `smc:liquidation:{symbol}`

**Example Output:**
```json
{
  "symbol": "BTCUSDT",
  "direction": "bullish",
  "liquidation_zone": {
    "low": 88447.9,
    "high": 89432.9,
    "type": "support",
    "confidence": 0.8
  },
  "break_candle": {
    "open": 88626.1,
    "high": 89415.0,
    "low": 88465.6,
    "close": 88953.6
  }
}
```

### Service C: Execution Service (Coming Soon)

Will monitor 5-minute candles for reversal patterns and execute trades.

## Running All Services

For production use, you'll want to run all services simultaneously. Here are different approaches:

### Option 1: Individual Terminals/Tabs

Open separate terminals and run each service:

```bash
# Terminal 1: Direction Service
python run_direction_service.py

# Terminal 2: Liquidation Zone Service
python run_liquidation_service.py

# Terminal 3: Execution Service (when ready)
python run_execution_service.py
```

### Option 2: Using tmux/screen

Create a tmux session to manage multiple services:

```bash
# Install tmux if not available
sudo apt install tmux

# Start tmux session
tmux new -s smc-services

# Split window and run services
Ctrl-B %  # Split vertically
Ctrl-B "  # Split horizontally

# Navigate between panes with Ctrl-B + arrow keys
# Run services in each pane
```

### Option 3: Process Manager (Recommended for Production)

Use a process manager like `supervisor` or `systemd`:

```bash
# Install supervisor
sudo apt install supervisor

# Create supervisor config files for each service
sudo nano /etc/supervisor/conf.d/smc-direction.conf
```

Example supervisor config (`/etc/supervisor/conf.d/smc-direction.conf`):
```ini
[program:smc-direction]
directory=/home/asifr/code/scalping/scalping
command=/home/asifr/code/scalping/scalping/.venv/bin/python run_direction_service.py
user=asifr
autostart=true
autorestart=true
redirect_stderr=true
stdout_logfile=/home/asifr/code/scalping/scalping/logs/direction-service.log
```

## Monitoring Services

### Check Service Status

```bash
# Check if services are running
ps aux | grep python

# Check Redis keys
redis-cli keys "smc:*"
redis-cli get "smc:direction:BTCUSDT"
```

### View Logs

```bash
# Service logs are in logs/ directory
tail -f logs/service_a_direction.log
tail -f logs/direction-service.log  # if using supervisor
```

### Monitor Redis Data

```bash
# Connect to Redis
redis-cli

# Monitor direction data
keys smc:direction:*
get smc:direction:BTCUSDT
ttl smc:direction:BTCUSDT
```

## Configuration

Services use the same `config.yaml` file. Key settings:

```yaml
redis:
  host: "localhost"
  port: 6379
  db: 0
  key_prefix: "smc"
  direction_ttl: 300  # 5 minutes

market:
  symbols:
    - BTCUSDT
    - ETHUSDT
    # ... all symbols to monitor
```

## Troubleshooting

### Service Won't Start

**Issue**: `COINDCX_API_KEY and COINDCX_API_SECRET must be set`

**Solution**: Check your `.env` file:
```bash
cat .env
# Should contain:
# COINDCX_API_KEY=your_key_here
# COINDCX_API_SECRET=your_secret_here
```

### Redis Connection Issues

**Issue**: `ConnectionError: Error 111 connecting to localhost:6379`

**Solution**: Start Redis server:
```bash
sudo systemctl start redis-server
redis-cli ping  # Should return PONG
```

### High CPU/Memory Usage

**Issue**: Service uses too many resources when monitoring many symbols

**Solution**: Reduce the number of symbols in `config.yaml` or increase analysis interval

### API Rate Limits

**Issue**: CoinDCX API rate limit exceeded

**Solution**:
- Increase analysis interval in service configuration
- Reduce number of monitored symbols
- Check CoinDCX API documentation for rate limits

## Development

### Testing Individual Components

Use the validation scripts to test each service component:

```bash
# Test Direction Analysis
python scripts/validate_step1_direction.py --symbol BTCUSDT

# Test with Redis
python scripts/validate_step1_direction.py --symbol BTCUSDT --test-redis
```

### Debugging

Enable debug logging by modifying the logger level in the service:

```python
self.logger.setLevel(logging.DEBUG)
```

## Architecture

```
┌─────────────────┐    ┌──────────────────┐    ┌─────────────────┐
│  Service A      │ => │     Redis        │ => │  Service B      │
│  Direction      │    │                  │    │  Where          │
│  (1h candles)  │    │                  │    │  (Liquidation   │
└─────────────────┘    └──────────────────┘    │   Zones)        │
                                               └─────────────────┘
                                                        ||
                                                        \/
                                               ┌─────────────────┐
                                               │  Service C      │
                                               │  Execution      │
                                               │  (5m candles)   │
                                               └─────────────────┘
```

Each service runs independently and communicates via Redis, making the system fault-tolerant and scalable.