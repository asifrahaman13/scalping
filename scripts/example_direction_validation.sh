#!/bin/bash
# Example script for Step 1 Direction Validation
# This script demonstrates how to use the direction validation with real market data

echo "🎯 Smart Money Concept - Step 1 Direction Validation Example"
echo "=========================================================="
echo

# Check if .env file exists
if [ ! -f ".env" ]; then
    echo "❌ Error: .env file not found!"
    echo
    echo "Please create a .env file with your CoinDCX API credentials:"
    echo "cp .env.example .env"
    echo "# Then edit .env with your actual API keys"
    echo
    echo "Get your API keys from: https://coindcx.com/account/api"
    exit 1
fi

echo "✅ .env file found (API keys loaded automatically)"
echo

# Example 1: Basic direction analysis
echo "📊 Example 1: Analyzing BTCUSDT direction (30m timeframe)"
echo "----------------------------------------------------------"
python scripts/validate_step1_direction.py --symbol BTCUSDT
echo

# Example 2: Multiple symbols
echo "📊 Example 2: Analyzing multiple symbols"
echo "-----------------------------------------"
python scripts/validate_step1_direction.py --symbol BTCUSDT --symbol ETHUSDT
echo

# Example 3: Different timeframe
echo "📊 Example 3: Analyzing ETHUSDT on 15-minute timeframe"
echo "-------------------------------------------------------"
python scripts/validate_step1_direction.py --symbol ETHUSDT --timeframe 15m
echo

# Example 4: With Redis testing (if Redis is available)
echo "📊 Example 4: BTCUSDT with Redis storage testing"
echo "-------------------------------------------------"
if command -v redis-cli &> /dev/null && redis-cli ping &> /dev/null; then
    echo "✅ Redis server detected, testing with Redis..."
    python scripts/validate_step1_direction.py --symbol BTCUSDT --test-redis
else
    echo "⚠️  Redis server not available, skipping Redis test"
    echo "To test Redis functionality:"
    echo "  1. Install Redis: sudo apt install redis-server"
    echo "  2. Start Redis: sudo systemctl start redis-server"
    echo "  3. Run: python scripts/validate_step1_direction.py --symbol BTCUSDT --test-redis"
fi

echo
echo "🎉 Direction validation examples completed!"
echo
echo "The validation script provides detailed market structure analysis"
echo "showing whether each symbol is in a bullish, bearish, or ranged trend."