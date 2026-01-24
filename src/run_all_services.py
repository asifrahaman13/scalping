#!/usr/bin/env python3
"""
Script to run all Smart Money Concept services simultaneously.
This starts Service A (Direction), Service B (Liquidation), and Service C (Execution)
all running concurrently in the same process.

Services:
- Service A: Analyzes market structure and determines direction (bullish/bearish/ranged)
- Service B: Identifies POI zones based on direction from Service A
- Service C: Monitors symbols within POI zones and executes trades on reversal patterns

All services communicate via Redis for inter-service data sharing.
"""

import asyncio
import sys
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Add project root to path (since we're in src/)
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

# Import all service main functions
from bot.services.smart_money.service_a_direction import main as direction_main  # noqa: E402
from bot.services.smart_money.service_b_liquidation import main as liquidation_main  # noqa: E402
from bot.services.smart_money.service_c_execution import main as execution_main  # noqa: E402


async def run_all_services():
    """Run all three Smart Money Concept services concurrently."""
    print("🚀 Starting all Smart Money Concept Services...")
    print("=" * 60)
    print("📊 Service A (Direction): Analyzing market structure")
    print("🎯 Service B (Liquidation): Finding POI zones")
    print("💰 Service C (Execution): Monitoring and trading")
    print("=" * 60)

    try:
        # Run all services concurrently
        await asyncio.gather(
            direction_main(),
            liquidation_main(),
            execution_main(),
            return_exceptions=True,
        )
    except KeyboardInterrupt:
        print("\n⏹️  All services stopped by user")
    except Exception as e:
        print(f"❌ Error running services: {e}")
        return 1

    return 0


async def main():
    """Main entry point."""
    return await run_all_services()


if __name__ == "__main__":
    try:
        exit_code = asyncio.run(main())
        sys.exit(exit_code)
    except KeyboardInterrupt:
        print("\n⏹️  Services interrupted by user")
        sys.exit(0)
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        sys.exit(1)
