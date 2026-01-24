#!/usr/bin/env python3
"""
Runner script for Smart Money Concept - Execution Service (Service C)

This service monitors symbols within POI zones and executes trades
when reversal patterns form in 5-minute candles.
"""

import asyncio
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent / "src"))

from bot.services.smart_money.service_c_execution import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
