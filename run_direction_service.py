#!/usr/bin/env python3
"""
Wrapper script to run Direction Service (Service A) as a standalone service.
This makes it easier to run from the project root.

Service A continuously monitors market structure and determines direction
(bullish/bearish/ranged) using 30-minute candles, publishing results to Redis.
"""

import asyncio
import sys
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Add src to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root / "src"))

# Import and run
from bot.services.smart_money.service_a_direction import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
