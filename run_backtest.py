#!/usr/bin/env python3
"""
Simple script to run backtests.
"""
import sys
import asyncio
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent / "src"))

from bot.backtesting.backtest_runner import main

if __name__ == "__main__":
    asyncio.run(main())

