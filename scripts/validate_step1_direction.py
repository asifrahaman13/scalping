#!/usr/bin/env python3
"""
Validation Script for Step 1: Direction Determination

This script validates Service A (Direction Service) functionality by:
1. Fetching real 1-hour candle data from CoinDCX API
2. Running market structure analysis on live market data
3. Displaying results for manual verification
4. Testing Redis storage/retrieval (optional)

Usage:
    python scripts/validate_step1_direction.py --symbol BTCUSDT --test-redis
    python scripts/validate_step1_direction.py --symbol ETHUSDT --timeframe 1h
    python scripts/validate_step1_direction.py -s BTCUSDT -s ETHUSDT -t 15m

Requirements:
    Create .env file with COINDCX_API_KEY and COINDCX_API_SECRET
    Redis server running (for --test-redis option)

The script automatically loads API keys from .env file in the project root.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path
import pandas as pd
import redis.asyncio as redis
import yaml
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.core.logger import setup_logger
from bot.exchange.coindcx_api import CoinDCXAPI
from bot.services.smart_money.service_a_direction import DirectionService

# Import core analysis modules (shared logic)
from bot.core.swing_analysis import (
    find_swing_points,
    analyze_market_structure,
    apply_bullish_criteria,
    apply_bearish_criteria,
)


class DirectionValidator:
    """Validator for Step 1: Direction Determination"""

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize the validator."""
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        self.logger = setup_logger(
            name="direction_validator",
            log_level="DEBUG",
            log_file="logs/direction_validator.log",
        )

        # Initialize components
        self._setup_api()
        self._setup_redis()

        # Create DirectionService instance for testing
        self.direction_service = DirectionService(config_path)

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _setup_api(self):
        """Setup CoinDCX API for data fetching."""
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        base_url = self.config.get("exchange", {}).get(
            "base_url", "https://api.coindcx.com"
        )
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

    def _setup_redis(self):
        """Setup async Redis client."""
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )

    def _analyze_market_structure_manual(
        self, df: pd.DataFrame, symbol: str, timeframe: str, limit: int = 250
    ) -> str:
        """
        Manual implementation of market structure analysis for validation.
        This mirrors the logic in DirectionService but with detailed logging.
        """
        print(f"\n🔍 Manual Market Structure Analysis for {symbol}")
        print("=" * 60)

        validation_candles = self.config["redis"]["validation_candles"]
        if len(df) < validation_candles:
            print(
                f"❌ Insufficient data: {len(df)} candles (need {validation_candles})"
            )
            return "insufficient_data"

        # Display recent candles
        print("📊 Recent 1-hour candles (last 5):")
        recent_df = df.tail(5)
        for idx, row in recent_df.iterrows():
            print(f"  Close: {row['close']:.8f}, Volume: {row['volume']:.2f}")

        # Find swing points for proper market structure analysis
        swing_highs, swing_lows = self._find_swing_points(df)

        print("\n📈 Structure Analysis:")
        print(f"   Swing Highs found: {len(swing_highs)}")
        print(f"   Swing Lows found: {len(swing_lows)}")

        if len(swing_highs) >= 2:
            recent_highs = [price for _, price in swing_highs[-3:]]
            print(f"   Recent Swing Highs: {recent_highs}")

        if len(swing_lows) >= 2:
            recent_lows = [price for _, price in swing_lows[-3:]]
            print(f"   Recent Swing Lows: {recent_lows}")

        # Apply direction-specific swing analysis
        print(f"\n🎯 FILTERED SWING ANALYSIS ({timeframe}):")
        print("=" * 60)

        raw_highs, raw_lows = self._find_swing_points(df)
        print(f"📊 Raw swings: {len(raw_highs)} highs, {len(raw_lows)} lows")

        # Print all raw swing highs
        if raw_highs:
            print("\n📈 ALL RAW SWING HIGHS:")
            for i, (idx, price) in enumerate(raw_highs, 1):
                hours_ago = (len(df) - idx) * 0.5  # Assuming 30m candles
                print(f"  High #{i}: {price:.8f} at candle index {idx}")

        # Print all raw swing lows
        if raw_lows:
            print("\n📉 ALL RAW SWING LOWS:")
            for i, (idx, price) in enumerate(raw_lows, 1):
                hours_ago = (len(df) - idx) * 0.5  # Assuming 30m candles
                print(f"  Low #{i}: {price:.8f} at candle index {idx}")

        # Use Directional Trend Delta (DTD) algorithm
        print("\n🔍 DIRECTIONAL TREND DELTA (DTD) ANALYSIS:")
        # Get DTD parameters from config
        candle_time_hours = self.config["redis"].get("candle_time_hours", 0.5)
        dtd_threshold = self.config["redis"].get("dtd_threshold_per_hour", 0.05)
        result = analyze_market_structure(
            df, candle_time_hours=candle_time_hours, threshold_per_hour=dtd_threshold
        )

        direction = result["direction"]
        delta_per_candle = result["delta_per_candle"]
        delta_per_hour = result["delta_per_hour"]
        start_price = result["start_price"]
        end_price = result["end_price"]
        start_index = result["start_index"]
        end_index = result["end_index"]

        print(f"   Start: {start_price:.6f} (candle {start_index})")
        print(f"   End: {end_price:.6f} (candle {end_index})")
        print(f"   Delta per candle: {delta_per_candle:.4f}%")
        print(f"   Delta per hour: {delta_per_hour:.4f}%")
        print(f"   Threshold: ±{dtd_threshold}% per hour")

        print("\n📊 MARKET CLASSIFICATION:")

        # Get minimum swing count and exhaustion threshold from config
        min_swing_count = self.config["redis"].get("min_swing_count", 2)
        trend_exhaustion_threshold = self.config["redis"].get(
            "trend_exhaustion_threshold", 0.4
        )

        # Log classification reason and filter swings based on direction
        if direction == "bullish":
            print(f"   ✅ BULLISH (DTD={delta_per_hour:.4f}% >= {dtd_threshold}%)")
            criteria_type = "bullish"
            # Filter using bullish criteria: HH + unbroken lows (HL)
            filtered_highs, filtered_lows = apply_bullish_criteria(
                df, raw_highs, raw_lows
            )
            print("\n📊 Filtered swings (bullish criteria):")
            print(f"   Higher Highs: {len(filtered_highs)}")
            print(f"   Higher Lows (unbroken): {len(filtered_lows)}")

            # Validate minimum swing count
            if (
                len(filtered_highs) < min_swing_count
                or len(filtered_lows) < min_swing_count
            ):
                print(
                    f"\n⚠️ DOWNGRADED TO RANGED: Not enough valid swings "
                    f"(need {min_swing_count} highs AND {min_swing_count} lows, "
                    f"got {len(filtered_highs)} highs, {len(filtered_lows)} lows)"
                )
                direction = "ranged"
                criteria_type = "ranged (downgraded - insufficient swings)"

            # Check for trend exhaustion (only if still bullish)
            if direction == "bullish" and len(filtered_highs) >= 2:
                first_high_price = filtered_highs[0][1]
                last_high_idx = filtered_highs[-1][0]
                last_high_price = filtered_highs[-1][1]
                trend_range = last_high_price - first_high_price
                exhaustion_level = last_high_price - (
                    trend_range * trend_exhaustion_threshold
                )

                print("\n🔍 TREND EXHAUSTION CHECK:")
                print(f"   First High: {first_high_price:.8f}")
                print(f"   Last High: {last_high_price:.8f} (candle {last_high_idx})")
                print(f"   Trend Range: {trend_range:.8f}")
                print(
                    f"   Exhaustion Level: {exhaustion_level:.8f} ({trend_exhaustion_threshold * 100:.0f}% retracement)"
                )

                exhaustion_found = False
                for check_idx in range(last_high_idx + 1, len(df)):
                    candle_low = df.iloc[check_idx]["low"]
                    if candle_low < exhaustion_level:
                        print(
                            f"\n⚠️ DOWNGRADED TO RANGED: Trend exhaustion detected "
                            f"(candle {check_idx} low {candle_low:.8f} < exhaustion level {exhaustion_level:.8f})"
                        )
                        direction = "ranged"
                        criteria_type = "ranged (downgraded - trend exhausted)"
                        exhaustion_found = True
                        break

                if not exhaustion_found:
                    print("   ✅ No exhaustion - trend still valid")

        elif direction == "bearish":
            print(f"   ✅ BEARISH (DTD={delta_per_hour:.4f}% <= -{dtd_threshold}%)")
            criteria_type = "bearish"
            # Filter using bearish criteria: unbroken highs (LH) + LL
            filtered_highs, filtered_lows = apply_bearish_criteria(
                df, raw_highs, raw_lows
            )
            print("\n📊 Filtered swings (bearish criteria):")
            print(f"   Lower Highs (unbroken): {len(filtered_highs)}")
            print(f"   Lower Lows: {len(filtered_lows)}")

            # Validate minimum swing count
            if (
                len(filtered_highs) < min_swing_count
                or len(filtered_lows) < min_swing_count
            ):
                print(
                    f"\n⚠️ DOWNGRADED TO RANGED: Not enough valid swings "
                    f"(need {min_swing_count} highs AND {min_swing_count} lows, "
                    f"got {len(filtered_highs)} highs, {len(filtered_lows)} lows)"
                )
                direction = "ranged"
                criteria_type = "ranged (downgraded - insufficient swings)"

            # Check for trend exhaustion (only if still bearish)
            if direction == "bearish" and len(filtered_lows) >= 2:
                first_low_price = filtered_lows[0][1]
                last_low_idx = filtered_lows[-1][0]
                last_low_price = filtered_lows[-1][1]
                trend_range = first_low_price - last_low_price
                exhaustion_level = last_low_price + (
                    trend_range * trend_exhaustion_threshold
                )

                print("\n🔍 TREND EXHAUSTION CHECK:")
                print(f"   First Low: {first_low_price:.8f}")
                print(f"   Last Low: {last_low_price:.8f} (candle {last_low_idx})")
                print(f"   Trend Range: {trend_range:.8f}")
                print(
                    f"   Exhaustion Level: {exhaustion_level:.8f} ({trend_exhaustion_threshold * 100:.0f}% retracement)"
                )

                exhaustion_found = False
                for check_idx in range(last_low_idx + 1, len(df)):
                    candle_high = df.iloc[check_idx]["high"]
                    if candle_high > exhaustion_level:
                        print(
                            f"\n⚠️ DOWNGRADED TO RANGED: Trend exhaustion detected "
                            f"(candle {check_idx} high {candle_high:.8f} > exhaustion level {exhaustion_level:.8f})"
                        )
                        direction = "ranged"
                        criteria_type = "ranged (downgraded - trend exhausted)"
                        exhaustion_found = True
                        break

                if not exhaustion_found:
                    print("   ✅ No exhaustion - trend still valid")

        else:  # ranged
            print(f"   ⚠️ RANGED (DTD={delta_per_hour:.4f}% within ±{dtd_threshold}%)")
            criteria_type = "ranged"
            # For ranged markets, use raw swings
            filtered_highs = raw_highs
            filtered_lows = raw_lows
            print(
                f"\n📊 Using raw swings (ranged): {len(filtered_highs)} highs, {len(filtered_lows)} lows"
            )

        # Print valid swing highs and lows based on selected criteria
        if filtered_highs:
            criteria_desc = {
                "bullish": "no previous higher (higher highs)",
                "bearish": "no subsequent higher (unbroken resistance)",
                "ranged": "valid swing points (ranged market)",
            }.get(criteria_type, "selected criteria")
            print(f"\n✅ VALID SWING HIGHS ({criteria_desc}):")
            for i, (idx, price) in enumerate(filtered_highs, 1):
                hours_ago = (len(df) - idx) * 0.5  # Assuming 30m candles
                print(f"  #{i}:   {price:.8f}  (candle {idx}, {hours_ago:.1f}h ago)")

        if filtered_lows:
            criteria_desc = {
                "bullish": "no subsequent lower (unbroken support)",
                "bearish": "no previous lower (lower lows)",
                "ranged": "valid swing points (ranged market)",
            }.get(criteria_type, "selected criteria")
            print(f"\n✅ VALID SWING LOWS ({criteria_desc}):")
            for i, (idx, price) in enumerate(filtered_lows, 1):
                hours_ago = (len(df) - idx) * 0.5  # Assuming 30m candles
                print(f"  #{i}:   {price:.8f}  (candle {idx}, {hours_ago:.1f}h ago)")

        print(
            f"\n🟡 RESULT: {direction.upper()} (selected {criteria_type} criteria: {len(filtered_highs)} highs, {len(filtered_lows)} lows)"
        )
        return direction

    def _apply_bullish_criteria(
        self, df: pd.DataFrame, raw_highs: list, raw_lows: list
    ) -> tuple:
        """Apply bullish market criteria for swing filtering."""
        bullish_highs = []
        bullish_lows = []

        print("  📈 BULLISH HIGHS: No previous higher (higher highs pattern)")
        for i, (idx, high_price) in enumerate(raw_highs, 1):
            is_valid = True
            # Check all previous swing highs
            for j in range(i):
                if raw_highs[j][1] > high_price:
                    is_valid = False
                    print(
                        f"    High #{i} ({high_price:.8f}): FAILED - previous high #{j + 1} ({raw_highs[j][1]:.8f}) > current"
                    )
                    break
            if is_valid:
                bullish_highs.append((idx, high_price))
                print(
                    f"    High #{i} ({high_price:.8f}): PASSED - higher than all previous highs"
                )

        print("  📉 BULLISH LOWS: No subsequent lower (unbroken support)")
        for i, (idx, low_price) in enumerate(raw_lows, 1):
            unbroken = True
            for check_idx in range(idx + 1, len(df)):
                if df.iloc[check_idx]["low"] < low_price:
                    unbroken = False
                    print(
                        f"    Low #{i} ({low_price:.8f}): FAILED - candle {check_idx} low ({df.iloc[check_idx]['low']:.8f}) < current"
                    )
                    break
            if unbroken:
                bullish_lows.append((idx, low_price))
                print(
                    f"    Low #{i} ({low_price:.8f}): PASSED - no subsequent lower low"
                )

        return bullish_highs, bullish_lows

    def _apply_bearish_criteria(
        self, df: pd.DataFrame, raw_highs: list, raw_lows: list
    ) -> tuple:
        """Apply bearish market criteria for swing filtering."""
        bearish_highs = []
        bearish_lows = []

        print("  📈 BEARISH HIGHS: No subsequent higher (unbroken resistance)")
        for i, (idx, high_price) in enumerate(raw_highs, 1):
            unbroken = True
            for check_idx in range(idx + 1, len(df)):
                if df.iloc[check_idx]["high"] > high_price:
                    unbroken = False
                    print(
                        f"    High #{i} ({high_price:.8f}): FAILED - candle {check_idx} high ({df.iloc[check_idx]['high']:.8f}) > current"
                    )
                    break
            if unbroken:
                bearish_highs.append((idx, high_price))
                print(
                    f"    High #{i} ({high_price:.8f}): PASSED - no subsequent higher high"
                )

        print("  📉 BEARISH LOWS: No previous lower (lower lows pattern)")
        for i, (idx, low_price) in enumerate(raw_lows, 1):
            is_valid = True
            # Check all previous swing lows
            for j in range(i):
                if raw_lows[j][1] < low_price:
                    is_valid = False
                    print(
                        f"    Low #{i} ({low_price:.8f}): FAILED - previous low #{j + 1} ({raw_lows[j][1]:.8f}) < current"
                    )
                    break
            if is_valid:
                bearish_lows.append((idx, low_price))
                print(
                    f"    Low #{i} ({low_price:.8f}): PASSED - lower than all previous lows"
                )

        return bearish_highs, bearish_lows

    def _filter_swings_by_structure(
        self, df: pd.DataFrame, symbol: str, direction: str = "bullish"
    ) -> tuple:
        """Filter swings using direction-specific logic like Service B."""
        swing_highs, swing_lows = self._find_swing_points(df)

        filtered_highs = []
        filtered_lows = []

        if direction == "bullish":
            # For bullish structure: Valid highs have no previous highs higher, valid lows have no subsequent lows lower

            # Filter swing highs: each high should have no previous highs higher than it (higher highs)
            for i, (idx, high_price) in enumerate(swing_highs):
                is_valid = True
                # Check all previous swing highs
                for j in range(i):
                    if swing_highs[j][1] > high_price:
                        is_valid = False
                        break
                if is_valid:
                    filtered_highs.append((idx, high_price))

            # Filter swing lows: lows that were never broken (no candle went below them after formation)
            for idx, low_price in swing_lows:
                unbroken = True
                for check_idx in range(idx + 1, len(df)):
                    if df.iloc[check_idx]["low"] < low_price:
                        unbroken = False
                        break
                if unbroken:
                    filtered_lows.append((idx, low_price))

        elif direction == "bearish":
            # For bearish structure: Valid highs have no subsequent highs higher, valid lows have no previous lows lower

            # Filter swing highs: highs that were never broken (no candle went above them after formation)
            for idx, high_price in swing_highs:
                unbroken = True
                for check_idx in range(idx + 1, len(df)):
                    if df.iloc[check_idx]["high"] > high_price:
                        unbroken = False
                        break
                if unbroken:
                    filtered_highs.append((idx, high_price))

            # Filter swing lows: each low should have no previous lows lower than it (lower lows)
            for i, (idx, low_price) in enumerate(swing_lows):
                is_valid = True
                # Check all previous swing lows
                for j in range(i):
                    if swing_lows[j][1] < low_price:
                        is_valid = False
                        break
                if is_valid:
                    filtered_lows.append((idx, low_price))

        return filtered_highs, filtered_lows

    def _find_swing_points(self, df: pd.DataFrame, lookback: int = 3) -> tuple:
        """Find swing highs and swing lows (uses core module)."""
        return find_swing_points(df, lookback)

    async def validate_symbol(
        self,
        symbol: str,
        timeframe: str = "30m",
        test_redis: bool = False,
        limit: int = 250,
    ):
        """
        Validate direction analysis for a specific symbol.

        Args:
            symbol: Trading symbol to validate
            test_redis: Whether to test Redis storage/retrieval
        """
        print(f"🚀 Validating Direction Analysis for {symbol}")
        print("=" * 80)

        try:
            # Fetch candle data - use configured number of candles for validation
            validation_candles = self.config["redis"]["validation_candles"]
            print(
                f"📡 Fetching {timeframe} candle data for {symbol} ({validation_candles} candles)..."
            )
            df = await self.api.get_klines(
                pair=symbol,
                interval=timeframe,
                limit=validation_candles,
            )

            if df is None or len(df) == 0:
                print(f"❌ No candle data received for {symbol}")
                return

            print(f"✅ Received {len(df)} candles")

            # Manual analysis for validation
            manual_direction = self._analyze_market_structure_manual(
                df, symbol, timeframe, limit
            )

            # Service analysis (using same logic as updated Service A)
            print("\n🔧 Testing DirectionService logic...")

            # Use the same bullish/bearish criteria comparison as Service A
            raw_highs, raw_lows = self._find_swing_points(df)

            # Apply bullish criteria
            bullish_highs, bullish_lows = self._apply_bullish_criteria(
                df, raw_highs, raw_lows
            )
            bullish_score = len(bullish_highs) + len(bullish_lows)

            # Apply bearish criteria
            bearish_highs, bearish_lows = self._apply_bearish_criteria(
                df, raw_highs, raw_lows
            )
            bearish_score = len(bearish_highs) + len(bearish_lows)

            # Read actual service result from Redis
            try:
                direction_key = f"smc:direction:{symbol}"
                redis_data = await self.redis_client.get(direction_key)
                if redis_data:
                    import json

                    service_data = json.loads(redis_data)
                    service_direction = service_data.get("direction", "unknown")
                    print(f"   Redis data found: direction={service_direction}")
                else:
                    service_direction = "no_data"
                    print("   No Redis data found for service analysis")
            except Exception as e:
                service_direction = "error"
                print(f"   Error reading Redis: {e}")

            # For compatibility, still set filtered_highs/lows based on manual logic
            # (this is used for Redis testing if enabled)
            bullish_valid = len(bullish_highs) >= 2 and len(bullish_lows) >= 2
            bearish_valid = len(bearish_highs) >= 2 and len(bearish_lows) >= 2

            if bullish_valid and (not bearish_valid or bullish_score > bearish_score):
                filtered_highs = bullish_highs
                filtered_lows = bullish_lows
            elif bearish_valid and (not bullish_valid or bearish_score > bullish_score):
                filtered_highs = bearish_highs
                filtered_lows = bearish_lows
            else:
                filtered_highs = []
                filtered_lows = []

            # Compare results
            print("\n📊 Comparison:")
            print(f"   Manual Analysis: {manual_direction.upper()}")
            print(f"   Service Analysis: {service_direction.upper()}")

            if manual_direction == service_direction:
                print("✅ Results match!")
            else:
                print("⚠️  Results differ - check logic!")

            # Test Redis if requested
            if test_redis:
                print("\n💾 Testing Redis storage...")
                await self.direction_service._publish_direction_data(
                    symbol, service_direction, df, filtered_highs, filtered_lows
                )

                # Retrieve and verify
                redis_key = self.direction_service._get_redis_key(symbol)
                stored_data = await self.redis_client.get(redis_key)

                if stored_data:
                    import json

                    data = json.loads(stored_data)
                    print("✅ Redis data stored successfully")
                    print(f"   Key: {redis_key}")
                    print(f"   Direction: {data['direction']}")
                    print(f"   Timestamp: {data['timestamp']}")
                    print(
                        f"   TTL: {await self.redis_client.ttl(redis_key)} seconds remaining"
                    )
                else:
                    print("❌ Failed to retrieve data from Redis")

        except Exception as e:
            print(f"❌ Validation failed for {symbol}: {e}")
            import traceback

            traceback.print_exc()

    async def run_validation(
        self,
        symbols: list,
        timeframe: str = "30m",
        test_redis: bool = False,
        limit: int = 250,
    ):
        """Run validation for multiple symbols."""
        print("🎯 Smart Money Concept - Step 1 Direction Validation")
        print("=" * 80)
        print(f"Testing symbols: {symbols}")
        print(f"Timeframe: {timeframe}")
        print(f"Redis testing: {test_redis}")
        print()

        for symbol in symbols:
            await self.validate_symbol(symbol, timeframe, test_redis, limit)
            print("\n" + "=" * 80)

        print("✅ Validation complete!")


async def main():
    """Main entry point."""
    # Load environment variables from .env file
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Validate Step 1: Direction Determination"
    )
    parser.add_argument(
        "--symbol",
        "-s",
        action="append",
        required=True,
        help="Symbol to validate (can specify multiple)",
    )
    parser.add_argument(
        "--timeframe",
        "-t",
        default="4h",
        choices=["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
        help="Timeframe for candle data (default: 30m)",
    )
    parser.add_argument(
        "--test-redis", action="store_true", help="Test Redis storage and retrieval"
    )
    parser.add_argument("--config", default="config.yaml", help="Path to config file")
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Number of candles to fetch (default: 250)",
    )

    args = parser.parse_args()

    try:
        validator = DirectionValidator(args.config)
        await validator.run_validation(
            args.symbol, args.timeframe, args.test_redis, args.limit
        )
    except Exception as e:
        print(f"❌ Validation failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
