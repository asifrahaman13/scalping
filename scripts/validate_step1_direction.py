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

    def _analyze_market_structure_manual(self, df: pd.DataFrame, symbol: str, timeframe: str, limit: int = 250) -> str:
        """
        Manual implementation of market structure analysis for validation.
        This mirrors the logic in DirectionService but with detailed logging.
        """
        print(f"\n🔍 Manual Market Structure Analysis for {symbol}")
        print("=" * 60)

        if len(df) < limit:
            print(f"❌ Insufficient data: {len(df)} candles (need {limit})")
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

        # Apply the same swing validity logic as Service B to determine market structure
        print(f"\n🔍 Applying Structure Analysis Logic ({timeframe}):")

        # Step 1: Find swing points (same as liquidation service)
        swing_highs, swing_lows = self._find_swing_points(df)

        print(f"   📊 Found {len(swing_highs)} swing highs, {len(swing_lows)} swing lows")

        # Step 2: Check both bullish and bearish structure patterns
        # Bullish pattern: Higher highs + Unbroken lows
        bullish_highs = []
        bullish_lows = []

        # Bearish pattern: Unbroken highs + Lower lows
        bearish_highs = []
        bearish_lows = []

        # Check bullish pattern
        for idx, low_price in swing_lows:
            # Unbroken lows for bullish
            unbroken = True
            for check_idx in range(idx + 1, len(df)):
                if df.iloc[check_idx]["close"] < low_price:
                    unbroken = False
                    break
            if unbroken:
                bullish_lows.append((idx, low_price))

        for i, (idx, high_price) in enumerate(swing_highs):
            # Higher highs for bullish
            if not bullish_highs or high_price > bullish_highs[-1][1]:
                bullish_highs.append((idx, high_price))

        # Check bearish pattern
        for idx, high_price in swing_highs:
            # Unbroken highs for bearish
            unbroken = True
            for check_idx in range(idx + 1, len(df)):
                if df.iloc[check_idx]["close"] > high_price:
                    unbroken = False
                    break
            if unbroken:
                bearish_highs.append((idx, high_price))

        for i, (idx, low_price) in enumerate(swing_lows):
            # Lower lows for bearish
            if not bearish_lows or low_price < bearish_lows[-1][1]:
                bearish_lows.append((idx, low_price))

        # Count valid levels for each pattern
        bullish_score = len(bullish_highs) + len(bullish_lows)
        bearish_score = len(bearish_highs) + len(bearish_lows)

        print(f"   📊 Bullish Pattern: {len(bullish_highs)} highs + {len(bullish_lows)} lows = {bullish_score} total")
        print(f"   📊 Bearish Pattern: {len(bearish_highs)} highs + {len(bearish_lows)} lows = {bearish_score} total")

        # Determine direction based on which pattern has more valid levels
        if bullish_score > bearish_score and bullish_score >= 3:
            direction = "bullish"
            valid_highs = bullish_highs
            valid_lows = bullish_lows
            print(f"\n✅ RESULT: BULLISH structure (stronger pattern: {bullish_score} vs {bearish_score})")
        elif bearish_score > bullish_score and bearish_score >= 3:
            direction = "bearish"
            valid_highs = bearish_highs
            valid_lows = bearish_lows
            print(f"\n❌ RESULT: BEARISH structure (stronger pattern: {bearish_score} vs {bullish_score})")
        else:
            direction = "ranged"
            valid_highs = []
            valid_lows = []
            print(f"\n🟡 RESULT: RANGED structure (no clear pattern dominance: {bullish_score} vs {bearish_score})")

        # Count valid points
        num_valid_highs = len(valid_highs)
        num_valid_lows = len(valid_lows)

        print(f"   📊 Valid Highs (significant swing highs): {num_valid_highs}")
        print(f"   📊 Valid Lows (significant swing lows): {num_valid_lows}")

        # Determine market structure based on valid swing point counts
        if num_valid_lows > num_valid_highs and num_valid_lows >= 2:
            direction = "bullish"
            print(f"\n✅ RESULT: BULLISH structure (more unbroken lows: {num_valid_lows} vs {num_valid_highs})")
        elif num_valid_highs > num_valid_lows and num_valid_highs >= 2:
            direction = "bearish"
            print(f"\n❌ RESULT: BEARISH structure (more unbroken highs: {num_valid_highs} vs {num_valid_lows})")
        else:
            direction = "ranged"
            print(f"\n🟡 RESULT: RANGED structure (balanced counts: {num_valid_highs} highs, {num_valid_lows} lows)")
        return direction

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
        self, symbol: str, timeframe: str = "30m", test_redis: bool = False, limit: int = 250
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
            # Fetch candle data
            print(f"📡 Fetching {timeframe} candle data for {symbol}...")
            df = await self.api.get_klines(
                pair=symbol,
                interval=timeframe,
                limit=250,  # Get plenty of data
            )

            if df is None or len(df) == 0:
                print(f"❌ No candle data received for {symbol}")
                return

            print(f"✅ Received {len(df)} candles")

            # Manual analysis for validation
            manual_direction = self._analyze_market_structure_manual(df, symbol, timeframe, limit)

            # Service analysis
            print("\n🔧 Testing DirectionService logic...")
            service_direction = self.direction_service._analyze_market_structure(
                df, symbol
            )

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
                    symbol, service_direction, df
                )

                # Retrieve and verify
                redis_key = self.direction_service._get_redis_key(symbol)
                stored_data = await self.redis_client.get(redis_key)

                if stored_data:
                    data = json.loads(stored_data.decode("utf-8"))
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
        self, symbols: list, timeframe: str = "30m", test_redis: bool = False, limit: int = 250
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
        "--limit", type=int, default=250, help="Number of candles to fetch (default: 250)"
    )

    args = parser.parse_args()

    try:
        validator = DirectionValidator(args.config)
        await validator.run_validation(args.symbol, args.timeframe, args.test_redis, args.limit)
    except Exception as e:
        print(f"❌ Validation failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
