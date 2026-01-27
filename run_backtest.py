#!/usr/bin/env python3
"""
Simple runner script for SMC backtest.
Run from project root: python run_backtest.py
"""

import asyncio
import sys
from pathlib import Path

# Add scripts to path
scripts_dir = Path(__file__).parent / "scripts"
sys.path.insert(0, str(scripts_dir.parent / "src"))

# Import and run backtest (after path setup)
from scripts.backtest_smc import main  # noqa: E402

if __name__ == "__main__":
    print("🚀 Starting SMC Backtest...")
    print("=" * 80)
    asyncio.run(main())
