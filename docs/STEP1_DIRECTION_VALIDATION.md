# Step 1: Direction Determination Validation

This document explains how to use the direction validation script to analyze real market data from CoinDCX.

## Overview

The direction validation script fetches real 1-hour candle data (150 candles) from CoinDCX API and analyzes market structure using swing point analysis to determine direction based on structure breaks.

## Prerequisites

1. **API Keys**: Create a `.env` file in the project root with your CoinDCX API credentials:
   ```bash
   cp .env.example .env
   # Edit .env file with your actual API keys:
   COINDCX_API_KEY=your_actual_api_key_here
   COINDCX_API_SECRET=your_actual_api_secret_here
   ```

   The validation script automatically loads API keys from the `.env` file.

2. **Redis** (optional): For testing Redis storage functionality:
   ```bash
   # Install and start Redis
   sudo apt install redis-server
   sudo systemctl start redis-server
   ```

## Usage

### Basic Usage

Analyze BTCUSDT direction on 1-hour timeframe:
```bash
python scripts/validate_step1_direction.py --symbol BTCUSDT
```

### Multiple Symbols

Analyze multiple symbols:
```bash
python scripts/validate_step1_direction.py --symbol BTCUSDT --symbol ETHUSDT
# or shorthand:
python scripts/validate_step1_direction.py -s BTCUSDT -s ETHUSDT
```

### Different Timeframes

Use different timeframes (default is 1h):
```bash
# 15-minute candles
python scripts/validate_step1_direction.py -s BTCUSDT -t 15m

# 1-hour candles
python scripts/validate_step1_direction.py -s ETHUSDT -t 1h
```

### Test Redis Integration

Include Redis storage/retrieval testing:
```bash
python scripts/validate_step1_direction.py -s BTCUSDT --test-redis
```

## Output Explanation

The script provides detailed analysis including:

1. **Recent Candles**: Shows the last 5 candles with OHLCV data
2. **Structure Analysis**: Displays highs and lows progression
3. **Pattern Detection**: Identifies higher highs/lows vs lower highs/lows
4. **Direction Result**: Final determination (BULLISH/BEARISH/RANGED)

### Example Output

```
🚀 Validating Direction Analysis for BTCUSDT
================================================================================
📡 Fetching 1-hour candle data for BTCUSDT...
✅ Received 50 candles

🔍 Manual Market Structure Analysis for BTCUSDT
============================================================
📊 Recent 1-hour candles (last 5):
Timestamp: 2024-01-23 14:30:00, O: 45123.45, H: 45234.56, L: 45012.34, C: 45189.23, V: 123.45
[... more candles ...]

📈 Structure Analysis:
   Highs progression: [45234.56 45345.67 45456.78 45567.89 45678.90]
   Lows progression: [45012.34 45123.45 45234.56 45345.67 45456.78]

🔎 Pattern Detection:
   Higher Highs: True
   Higher Lows: True
   Lower Highs: False
   Lower Lows: False

✅ RESULT: BULLISH structure (higher highs + higher lows)

🔧 Testing DirectionService logic...

📊 Comparison:
   Manual Analysis: BULLISH
   Service Analysis: BULLISH
✅ Results match!
```

## Direction Logic

The analysis uses market structure principles:

- **BULLISH**: Higher highs AND higher lows (uptrend)
- **BEARISH**: Lower highs AND lower lows (downtrend)
- **RANGED**: Mixed patterns (sideways/consolidation)

## Troubleshooting

### API Key Errors
```
❌ Validation failed: COINDCX_API_KEY and COINDCX_API_SECRET must be set
```
**Solution**: Set the environment variables as shown in prerequisites.

### No Data Received
```
❌ No candle data received for BTCUSDT
```
**Solution**:
- Check symbol format (should be like BTCUSDT, not BTC-USDT)
- Verify API keys have correct permissions
- Check internet connection

### Redis Connection Errors
```
Error connecting to Redis
```
**Solution**:
- Ensure Redis server is running: `sudo systemctl status redis-server`
- Check Redis configuration in `config.yaml`

## Integration with Services

This validation script tests the same logic used by `Service A (Direction Service)` in the Smart Money Concept implementation. The service continuously monitors market direction and publishes results to Redis for other services to consume.