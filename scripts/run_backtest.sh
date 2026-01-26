#!/bin/bash
# Simple script to run SMC backtest

cd "$(dirname "$0")/.." || exit 1

echo "🚀 Starting SMC Backtest..."
echo ""

# Run the backtest script
python3 scripts/backtest_smc.py
