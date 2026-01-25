#!/usr/bin/env python3
"""
Monitor Smart Money Concept Services

This script provides real-time monitoring of:
- Running services
- Redis data status
- Service health checks
"""

import asyncio
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import redis.asyncio as redis
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))


class ServiceMonitor:
    """Monitor for Smart Money Concept services."""

    def __init__(self):
        """Initialize the monitor."""
        # Redis setup
        self.redis_client = redis.Redis(
            host="localhost", port=6379, db=0, decode_responses=True
        )
        self.key_prefix = "smc"

    def _get_redis_key(self, symbol: str, service_type: str = "direction") -> str:
        """Generate Redis key for service data."""
        return f"{self.key_prefix}:{service_type}:{symbol}"

    async def check_redis_connection(self) -> bool:
        """Check if Redis is accessible."""
        try:
            await self.redis_client.ping()
            return True
        except Exception as e:
            print(f"❌ Redis connection failed: {e}")
            return False

    async def get_liquidation_data(self, symbol: str) -> dict | None:
        """Get liquidation data for a symbol."""
        try:
            key = f"{self.key_prefix}:liquidation:{symbol}"
            data = await self.redis_client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            print(f"Error getting liquidation data for {symbol}: {e}")
            return None

    async def get_direction_data(self, symbol: str) -> dict | None:
        """Get direction data for a symbol."""
        try:
            key = self._get_redis_key(symbol, "direction")
            data = await self.redis_client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            print(f"Error getting direction data for {symbol}: {e}")
            return None

    async def get_execution_data(self, symbol: str) -> dict | None:
        """Get execution data for a symbol."""
        try:
            key = self._get_redis_key(symbol, "execution")
            data = await self.redis_client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            print(f"Error getting execution data for {symbol}: {e}")
            return None

    def check_running_services(self) -> list:
        """Check which SMC services are currently running."""
        services = []
        try:
            # Check for running Python processes
            result = subprocess.run(
                ["pgrep", "-f", "python.*service"], capture_output=True, text=True
            )

            if result.returncode == 0:
                pids = result.stdout.strip().split("\n")
                for pid in pids:
                    if pid:
                        # Get process details
                        try:
                            cmd_result = subprocess.run(
                                ["ps", "-p", pid, "-o", "pid,cmd"],
                                capture_output=True,
                                text=True,
                            )
                            if cmd_result.returncode == 0:
                                line = cmd_result.stdout.strip().split("\n")[1]
                                if "direction" in line.lower():
                                    services.append(("Direction Service (A)", pid))
                                elif "liquidation" in line.lower():
                                    services.append(("Liquidation Service (B)", pid))
                                elif "execution" in line.lower():
                                    services.append(("Execution Service (C)", pid))
                        except (OSError, ValueError):
                            pass
        except Exception as e:
            print(f"Error checking running services: {e}")

        return services

    async def show_redis_status(self):
        """Show Redis status and stored data."""
        print("🔴 Redis Status:")
        print("-" * 40)

        if not await self.check_redis_connection():
            print("❌ Redis not accessible")
            return

        print("✅ Redis connected")

        # Count keys
        try:
            direction_keys = await self.redis_client.keys(
                f"{self.key_prefix}:direction:*"
            )
            liquidation_keys = await self.redis_client.keys(
                f"{self.key_prefix}:liquidation:*"
            )
            execution_keys = await self.redis_client.keys(
                f"{self.key_prefix}:execution:*"
            )

            print(f"📊 Direction keys: {len(direction_keys)}")
            print(f"📊 Liquidation keys: {len(liquidation_keys)}")
            print(f"📊 Execution keys: {len(execution_keys)}")

            if execution_keys:
                print("\n💰 Recent Trades:")
                # Show last 3 execution records
                for key in execution_keys[-3:]:
                    exec_data = await self.redis_client.get(key)
                    if exec_data:
                        try:
                            data = json.loads(exec_data)
                            symbol = data.get("symbol", "unknown")
                            direction = data.get("direction", "unknown").upper()
                            entry = data.get("entry_price", 0)
                            timestamp = data.get("timestamp", "unknown")
                            print(
                                f"    📊 {symbol}: {direction} @ ${entry:.4f} ({timestamp})"
                            )
                        except json.JSONDecodeError:
                            pass

            if direction_keys:
                print("\n📋 Sample Direction Data:")
                sample_key = direction_keys[0]
                sample_data = await self.redis_client.get(sample_key)
                if sample_data:
                    data = json.loads(sample_data)
                    print(f"   Symbol: {data['symbol']}")
                    print(f"   Direction: {data['direction'].upper()}")
                    print(f"   Timestamp: {data['timestamp']}")
                    ttl = await self.redis_client.ttl(sample_key)
                    print(f"   TTL: {ttl} seconds remaining")

        except Exception as e:
            print(f"Error getting Redis status: {e}")

    async def show_service_status(self):
        """Show running services status."""
        print("\n🔧 Service Status:")
        print("-" * 40)

        services = self.check_running_services()

        if not services:
            print("❌ No SMC services currently running")
            print("\nTo start services:")
            print("  python run_direction_service.py  # Service A (Direction)")
            print("  python run_liquidation_service.py  # Service B (Liquidation)")
            print("  python run_execution_service.py   # Service C (Execution)")
            return

        print("✅ Running Services:")
        for service_name, pid in services:
            print(f"   • {service_name} (PID: {pid})")

        print(f"\n📈 Total: {len(services)} service(s) running")

    async def show_recent_activity(self):
        """Show recent service activity."""
        print("\n📈 Recent Activity:")
        print("-" * 40)

        # Check some popular symbols
        symbols_to_check = ["BTCUSDT", "ETHUSDT", "ADAUSDT"]

        for symbol in symbols_to_check:
            direction_data = await self.get_direction_data(symbol)
            liquidation_data = await self.get_liquidation_data(symbol)
            execution_data = await self.get_execution_data(symbol)

            status_parts = []

            if direction_data:
                direction = direction_data["direction"].upper()
                status_parts.append(direction)
            else:
                status_parts.append("No direction")

            if liquidation_data:
                zone_type = liquidation_data.get("type", "unknown")
                status_parts.append(f"{zone_type} zone")
            else:
                status_parts.append("no zone")

            if execution_data:
                trade_direction = execution_data.get("direction", "unknown").upper()
                status_parts.append(f"⚡ {trade_direction} trade")

            print(f"   {symbol}: {' → '.join(status_parts)}")

    async def run_monitoring_loop(self):
        """Run continuous monitoring."""
        print("🎯 Smart Money Concept Services Monitor")
        print("=" * 60)
        print(f"Started at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("Press Ctrl+C to stop monitoring\n")

        try:
            while True:
                await self.show_service_status()
                await self.show_redis_status()
                await self.show_recent_activity()

                print("\n⏰ Next update in 30 seconds... (Ctrl+C to exit)")
                print("-" * 60)
                await asyncio.sleep(30)

        except KeyboardInterrupt:
            print("\n👋 Monitoring stopped by user")
        except Exception as e:
            print(f"\n❌ Monitoring error: {e}")

    async def show_quick_status(self):
        """Show quick status overview."""
        print("🎯 Smart Money Concept Services - Quick Status")
        print("=" * 50)

        # Check services
        services = self.check_running_services()
        if services:
            print(f"✅ Services running: {len(services)}")
            for service_name, pid in services:
                print(f"   • {service_name}")
        else:
            print("❌ No services running")

        # Check Redis
        redis_ok = await self.check_redis_connection()
        if redis_ok:
            direction_keys = await self.redis_client.keys(
                f"{self.key_prefix}:direction:*"
            )
            liquidation_keys = await self.redis_client.keys(
                f"{self.key_prefix}:liquidation:*"
            )
            print(
                f"✅ Redis connected ({len(direction_keys)} direction, {len(liquidation_keys)} liquidation keys)"
            )
        else:
            print("❌ Redis not accessible")

        print("\n🚀 Quick Actions:")
        print("  python run_direction_service.py     # Start Direction Service (A)")
        print("  python run_liquidation_service.py   # Start Liquidation Service (B)")
        print("  python run_execution_service.py     # Start Execution Service (C)")
        print("  python scripts/monitor_services.py  # Continuous monitoring")


async def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="Monitor Smart Money Concept Services")
    parser.add_argument(
        "--continuous",
        "-c",
        action="store_true",
        help="Run continuous monitoring (default: quick status)",
    )
    parser.add_argument("--symbol", "-s", help="Check specific symbol direction data")

    args = parser.parse_args()

    monitor = ServiceMonitor()

    if args.symbol:
        # Check specific symbol
        data = await monitor.get_direction_data(args.symbol.upper())
        if data:
            print(f"📊 {args.symbol.upper()} Direction Data:")
            print(f"   Direction: {data['direction'].upper()}")
            print(f"   Timestamp: {data['timestamp']}")
            print(f"   Timeframe: {data['timeframe']}")
        else:
            print(f"❌ No direction data found for {args.symbol.upper()}")

    elif args.continuous:
        # Continuous monitoring
        await monitor.run_monitoring_loop()
    else:
        # Quick status
        await monitor.show_quick_status()


if __name__ == "__main__":
    asyncio.run(main())
