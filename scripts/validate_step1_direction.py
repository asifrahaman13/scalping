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
import json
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
            print(f".4fClose: {row['close']:.4f}, Volume: {row['volume']:.2f}")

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
                print(f"  High #{i}: {price:.4f} at candle index {idx}")

        # Print all raw swing lows
        if raw_lows:
            print("\n📉 ALL RAW SWING LOWS:")
            for i, (idx, price) in enumerate(raw_lows, 1):
                hours_ago = (len(df) - idx) * 0.5  # Assuming 30m candles
                print(f"  Low #{i}: {price:.4f} at candle index {idx}")

        # Apply both bullish and bearish criteria to determine which fits better
        print("\n🔍 TESTING BULLISH CRITERIA:")
        bullish_highs, bullish_lows = self._apply_bullish_criteria(
            df, raw_highs, raw_lows
        )

        print("\n🔍 TESTING BEARISH CRITERIA:")
        bearish_highs, bearish_lows = self._apply_bearish_criteria(
            df, raw_highs, raw_lows
        )

        # Compare which direction has more valid swings
        bullish_score = len(bullish_highs) + len(bullish_lows)
        bearish_score = len(bearish_highs) + len(bearish_lows)

        # First, log the valid swings that were found
        print("\n📊 VALID SWINGS FOUND:")
        print(f"   📈 Bullish criteria: {len(bullish_highs)} highs, {len(bullish_lows)} lows")
        print(f"   📉 Bearish criteria: {len(bearish_highs)} highs, {len(bearish_lows)} lows")

        # Check minimum requirements for valid trend classification
        # Need at least 2 highs AND 2 lows for bullish/bearish classification
        bullish_valid = len(bullish_highs) >= 2 and len(bullish_lows) >= 2
        bearish_valid = len(bearish_highs) >= 2 and len(bearish_lows) >= 2

        # Check for swing clustering - if swings are too close, force ranged classification
        def _detect_swing_clustering(swings: list, threshold_percent: float = 0.5) -> bool:
            """Detect if swings are clustered too close together."""
            if len(swings) < 2:
                return False

            prices = [price for _, price in swings]
            # Check for any two consecutive swings that are too close
            for i in range(len(prices) - 1):
                price1, price2 = prices[i], prices[i + 1]
                avg_price = (price1 + price2) / 2
                diff_percent = abs(price2 - price1) / avg_price * 100
                if diff_percent < threshold_percent:
                    return True
            return False

        bullish_clustered = _detect_swing_clustering(bullish_highs) or _detect_swing_clustering(bullish_lows)
        bearish_clustered = _detect_swing_clustering(bearish_highs) or _detect_swing_clustering(bearish_lows)

        if bullish_clustered:
            print("  ⚠️ BULLISH SWINGS CLUSTERED - too close together for trend classification")
        if bearish_clustered:
            print("  ⚠️ BEARISH SWINGS CLUSTERED - too close together for trend classification")

        # Select the direction with more valid swings, but only if it meets minimum requirements
        # and swings are not clustered too close together
        if bullish_valid and (not bearish_valid or bullish_score > bearish_score) and not bullish_clustered:
            direction = "bullish"
            filtered_highs = bullish_highs
            filtered_lows = bullish_lows
            criteria_type = "bullish"
            print(f"  ✅ BULLISH criteria selected ({bullish_score} vs {bearish_score}) - meets requirements")
        elif bearish_valid and (not bullish_valid or bearish_score > bullish_score) and not bearish_clustered:
            direction = "bearish"
            filtered_highs = bearish_highs
            filtered_lows = bearish_lows
            criteria_type = "bearish"
            print(f"  ✅ BEARISH criteria selected ({bearish_score} vs {bearish_score}) - meets requirements")
        else:
            # Neither meets minimum requirements, scores are equal, or swings are clustered
            direction = "ranged"
            criteria_type = "ranged"

            # For ranged markets, still publish the valid swing points that were found
            # Use whichever criteria had more points
            if bullish_score >= bearish_score:
                filtered_highs = bullish_highs
                filtered_lows = bullish_lows
            else:
                filtered_highs = bearish_highs
                filtered_lows = bearish_lows

            if bullish_clustered or bearish_clustered:
                print("  ⚠️ SWING CLUSTERING DETECTED - forcing ranged classification")
                print(f"     • Bullish clustered: {bullish_clustered}")
                print(f"     • Bearish clustered: {bearish_clustered}")
            elif not bullish_valid and not bearish_valid:
                print("  ⚠️ INSUFFICIENT SWING POINTS for trend classification:")
                print(f"     • Bullish needs ≥2 highs AND ≥2 lows (has {len(bullish_highs)} highs, {len(bullish_lows)} lows)")
                print(f"     • Bearish needs ≥2 highs AND ≥2 lows (has {len(bearish_highs)} highs, {len(bearish_lows)} lows)")
            else:
                print(f"  🟡 SCORES EQUAL - cannot determine clear direction ({bullish_score} vs {bearish_score})")

            print("  📊 MARKET CLASSIFICATION: RANGED ⚠️ (insufficient evidence)")
            print(f"  📊 STILL PUBLISHING SWING POINTS: {len(filtered_highs)} highs, {len(filtered_lows)} lows from ranged criteria")

        print(
            f"\n📊 Selected {criteria_type} criteria: {len(filtered_highs)} highs, {len(filtered_lows)} lows"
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
                print(f"  #{i}:   {price:.4f}  (candle {idx}, {hours_ago:.1f}h ago)")

        if filtered_lows:
            criteria_desc = {
                "bullish": "no subsequent lower (unbroken support)",
                "bearish": "no previous lower (lower lows)",
                "ranged": "valid swing points (ranged market)",
            }.get(criteria_type, "selected criteria")
            print(f"\n✅ VALID SWING LOWS ({criteria_desc}):")
            for i, (idx, price) in enumerate(filtered_lows, 1):
                hours_ago = (len(df) - idx) * 0.5  # Assuming 30m candles
                print(f"  #{i}:   {price:.4f}  (candle {idx}, {hours_ago:.1f}h ago)")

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
                        f"    High #{i} ({high_price:.4f}): FAILED - previous high #{j + 1} ({raw_highs[j][1]:.4f}) > current"
                    )
                    break
            if is_valid:
                bullish_highs.append((idx, high_price))
                print(
                    f"    High #{i} ({high_price:.4f}): PASSED - higher than all previous highs"
                )

        print("  📉 BULLISH LOWS: No subsequent lower (unbroken support)")
        for i, (idx, low_price) in enumerate(raw_lows, 1):
            unbroken = True
            for check_idx in range(idx + 1, len(df)):
                if df.iloc[check_idx]["low"] < low_price:
                    unbroken = False
                    print(
                        f"    Low #{i} ({low_price:.4f}): FAILED - candle {check_idx} low ({df.iloc[check_idx]['low']:.4f}) < current"
                    )
                    break
            if unbroken:
                bullish_lows.append((idx, low_price))
                print(
                    f"    Low #{i} ({low_price:.4f}): PASSED - no subsequent lower low"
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
                        f"    High #{i} ({high_price:.4f}): FAILED - candle {check_idx} high ({df.iloc[check_idx]['high']:.4f}) > current"
                    )
                    break
            if unbroken:
                bearish_highs.append((idx, high_price))
                print(
                    f"    High #{i} ({high_price:.4f}): PASSED - no subsequent higher high"
                )

        print("  📉 BEARISH LOWS: No previous lower (lower lows pattern)")
        for i, (idx, low_price) in enumerate(raw_lows, 1):
            is_valid = True
            # Check all previous swing lows
            for j in range(i):
                if raw_lows[j][1] < low_price:
                    is_valid = False
                    print(
                        f"    Low #{i} ({low_price:.4f}): FAILED - previous low #{j + 1} ({raw_lows[j][1]:.4f}) < current"
                    )
                    break
            if is_valid:
                bearish_lows.append((idx, low_price))
                print(
                    f"    Low #{i} ({low_price:.4f}): PASSED - lower than all previous lows"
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
        """Find swing highs and swing lows in the dataframe for market structure analysis."""
        swing_highs = []
        swing_lows = []

        # Need at least lookback*2 + 1 candles for swing detection
        if len(df) < lookback * 2 + 1:
            return swing_highs, swing_lows

        for i in range(lookback, len(df) - lookback):
            # Check for swing high (higher than candles on both sides)
            is_swing_high = True
            for j in range(-lookback, lookback + 1):
                if j != 0 and df.iloc[i]["high"] < df.iloc[i + j]["high"]:
                    is_swing_high = False
                    break
            if is_swing_high:
                swing_highs.append((i, df.iloc[i]["high"]))

            # Check for swing low (lower than candles on both sides)
            is_swing_low = True
            for j in range(-lookback, lookback + 1):
                if j != 0 and df.iloc[i]["low"] > df.iloc[i + j]["low"]:
                    is_swing_low = False
                    break
            if is_swing_low:
                swing_lows.append((i, df.iloc[i]["low"]))

        return swing_highs, swing_lows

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
                    service_direction = service_data.get('direction', 'unknown')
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
        default="30m",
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
        default=250,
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
