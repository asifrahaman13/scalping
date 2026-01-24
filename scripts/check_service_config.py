#!/usr/bin/env python3
"""
Check Service Configuration

Display current configuration for Smart Money Concept services.
"""

import sys
from pathlib import Path
from dotenv import load_dotenv
import yaml

# Load environment variables
load_dotenv()

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))


def load_config():
    """Load configuration from YAML file."""
    config_path = Path(__file__).parent.parent / "config.yaml"
    try:
        with open(config_path, "r") as file:
            return yaml.safe_load(file)
    except Exception as e:
        print(f"❌ Error loading config: {e}")
        return None


def main():
    """Display current service configuration."""
    print("🎯 Smart Money Concept Services - Configuration")
    print("=" * 60)

    config = load_config()
    if not config:
        return

    # Redis configuration
    redis_config = config.get("redis", {})
    print("🔴 Redis Configuration:")
    print(f"   Host: {redis_config.get('host', 'localhost')}")
    print(f"   Port: {redis_config.get('port', 6379)}")
    print(f"   Database: {redis_config.get('db', 0)}")
    print(f"   Key Prefix: {redis_config.get('key_prefix', 'smc')}")
    print(
        f"   Direction TTL: {redis_config.get('direction_ttl', 300)}s ({redis_config.get('direction_ttl', 300) // 60}min)"
    )
    print(
        f"   Liquidation TTL: {redis_config.get('liquidation_ttl', 600)}s ({redis_config.get('liquidation_ttl', 600) // 60}min)"
    )
    print(
        f"   Analysis Interval: {redis_config.get('analysis_interval_seconds', 600)}s ({redis_config.get('analysis_interval_seconds', 600) // 60}min)"
    )

    # Market configuration
    market_config = config.get("market", {})
    symbols = market_config.get("symbols", [])
    print("\n📊 Market Configuration:")
    print(f"   Timeframe: {market_config.get('timeframe', '15m')}")
    print(f"   Total Symbols: {len(symbols)}")
    print(f"   Sample Symbols: {symbols[:5]}...")

    # Trading configuration
    trading_config = config.get("trading", {})
    print("\n💰 Trading Configuration:")
    print(f"   Mode: {trading_config.get('mode', 'live')}")
    print(f"   Risk per Trade: {trading_config.get('risk_per_trade', 0.01) * 100}%")
    print(f"   Max Open Positions: {trading_config.get('max_open_positions', 5)}")
    print(f"   Cycle Interval: {trading_config.get('cycle_interval', 10)}s")

    print("\n✅ Configuration loaded successfully!")
    print(f"\nTo modify settings, edit: {Path(__file__).parent.parent / 'config.yaml'}")


if __name__ == "__main__":
    main()
