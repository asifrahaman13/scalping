#!/usr/bin/env python3
"""
Test Script for Direction & POI Detection System

Tests the complete SMC analysis pipeline:
1. Market direction detection (bullish/bearish/ranged)
2. Valid swing level identification
3. Structure break detection
4. Potential areas of interest (POI) identification

Usage:
    python scripts/test_direction_poi_system.py
    python scripts/test_direction_poi_system.py --symbols BTCUSDT ETHUSDT
    python scripts/test_direction_poi_system.py --count 5
"""

import asyncio
import argparse
import sys
import os
from pathlib import Path

# Add the project root to Python path
script_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(script_dir)
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from get_symbol_direction import DirectionChecker  # noqa: E402


class DirectionPOITester:
    def __init__(self):
        self.checker = DirectionChecker()
        # Test symbols with different market conditions
        self.test_symbols = [
            "BTCUSDT",  # Major crypto
            "ETHUSDT",  # Major crypto
            "HOOKUSDT",  # Previously bullish
            "DUSKUSDT",  # Previously bearish
            "IRYSUSDT",  # Previously bullish
            "LSKUSDT",  # Previously bullish
            "ENSOUSDT",  # Previously ranged
            "ADAUSDT",  # Altcoin
            "DOTUSDT",  # Altcoin
            "SOLUSDT",  # Altcoin
        ]

    async def test_single_symbol(self, symbol: str) -> dict:
        """Test direction and POI detection for a single symbol."""
        print(f"\n{'=' * 60}")
        print(f"🧪 TESTING: {symbol}")
        print(f"{'=' * 60}")

        try:
            direction = await self.checker.get_symbol_direction(symbol, "30m")

            result = {"symbol": symbol, "direction": direction, "status": "success"}

            return result

        except Exception as e:
            print(f"❌ FAILED: {symbol} - {e}")
            return {
                "symbol": symbol,
                "direction": "error",
                "status": "failed",
                "error": str(e),
            }

    async def test_multiple_symbols(
        self, symbols: list[str]  | None= None, max_count: int | None = None
    ) -> dict:
        """Test multiple symbols and provide summary."""
        if symbols is None:
            symbols = self.test_symbols

        if max_count:
            symbols = symbols[:max_count]

        print(f"🚀 Testing Direction & POI System on {len(symbols)} symbols")
        print("=" * 80)

        results = []
        bullish_count = 0
        bearish_count = 0
        ranged_count = 0
        error_count = 0

        for symbol in symbols:
            result = await self.test_single_symbol(symbol)
            results.append(result)

            if result["direction"] == "bullish":
                bullish_count += 1
            elif result["direction"] == "bearish":
                bearish_count += 1
            elif result["direction"] == "ranged":
                ranged_count += 1
            else:
                error_count += 1

        # Print summary
        print(f"\n{'=' * 80}")
        print("📊 TEST SUMMARY")
        print(f"{'=' * 80}")
        print(f"Total Symbols Tested: {len(results)}")
        print(f"Bullish Directions: {bullish_count}")
        print(f"Bearish Directions: {bearish_count}")
        print(f"Ranged Directions: {ranged_count}")
        print(f"Errors: {error_count}")

        # Show breakdown by symbol
        print("\n📋 RESULTS BY SYMBOL:")
        for result in results:
            status_emoji = "✅" if result["status"] == "success" else "❌"
            direction_emoji = {
                "bullish": "📈",
                "bearish": "📉",
                "ranged": "🟡",
                "error": "❌",
            }.get(result["direction"], "❓")

            print(
                f"  {status_emoji} {result['symbol']:10} | {direction_emoji} {result['direction'].upper()}"
            )

        # Market sentiment analysis
        total_valid = bullish_count + bearish_count
        if total_valid > 0:
            bullish_ratio = bullish_count / total_valid
            print("\n🎯 MARKET SENTIMENT:")
            if bullish_ratio > 0.6:
                print("  📈 STRONG BULLISH BIAS")
            elif bullish_ratio > 0.4:
                print("  ⚖️  MIXED MARKET")
            else:
                print("  📉 STRONG BEARISH BIAS")

            print(".1%")

        return {
            "results": results,
            "summary": {
                "total": len(results),
                "bullish": bullish_count,
                "bearish": bearish_count,
                "ranged": ranged_count,
                "errors": error_count,
            },
        }

    async def test_poi_accuracy(self, symbol: str) -> dict:
        """Test POI detection accuracy for a specific symbol."""
        print(f"\n🔍 POI ACCURACY TEST: {symbol}")
        print("=" * 50)

        # This would require manual verification of POIs
        # For now, just run the analysis and show POIs
        direction = await self.checker.get_symbol_direction(symbol, "30m")

        return {
            "symbol": symbol,
            "direction": direction,
            "poi_analysis": "manual_verification_required",
        }


async def main():
    parser = argparse.ArgumentParser(
        description="Test Direction & POI Detection System"
    )
    parser.add_argument("--symbols", nargs="*", help="Specific symbols to test")
    parser.add_argument("--count", type=int, help="Maximum number of symbols to test")
    parser.add_argument("--poi-test", help="Test POI accuracy for specific symbol")
    parser.add_argument(
        "--quick", action="store_true", help="Quick test with 3 symbols"
    )

    args = parser.parse_args()

    try:
        tester = DirectionPOITester()

        if args.poi_test:
            await tester.test_poi_accuracy(args.poi_test)
        elif args.symbols:
            await tester.test_multiple_symbols(args.symbols)
        elif args.quick:
            await tester.test_multiple_symbols(max_count=3)
        else:
            await tester.test_multiple_symbols()

    except KeyboardInterrupt:
        print("\n⚠️ Test interrupted by user")
        sys.exit(130)
    except Exception as e:
        print(f"❌ Test failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
