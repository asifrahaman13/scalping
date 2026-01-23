#!/usr/bin/env python3
"""
Wrapper script to run Liquidation Service (Service B) as a standalone service.
This makes it easier to run from the project root.

Service B continuously monitors direction data from Service A and identifies
liquidation zones where smart money might place orders.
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
from bot.services.smart_money.service_b_liquidation import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
