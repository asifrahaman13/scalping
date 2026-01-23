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

    def _analyze_market_structure_manual(self, df: pd.DataFrame, symbol: str, limit: int = 250) -> str:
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

        # Analyze market structure
        current_price = df.iloc[-1]["close"]
        print(f"   Current Price: {current_price:.4f}")

        # Check for consistent trend in recent swing sequence (need at least 3 for proper structure)
        higher_highs = False
        higher_lows = False
        lower_highs = False
        lower_lows = False

        if len(swing_highs) >= 3:
            recent_highs = [price for _, price in swing_highs[-3:]]
            # Higher highs: each recent swing high higher than previous in sequence
            higher_highs = recent_highs[2] > recent_highs[1] > recent_highs[0]

        if len(swing_lows) >= 3:
            recent_lows = [price for _, price in swing_lows[-3:]]
            # Higher lows: each recent swing low higher than previous in sequence
            higher_lows = recent_lows[2] > recent_lows[1] > recent_lows[0]

        if len(swing_highs) >= 3:
            recent_highs = [price for _, price in swing_highs[-3:]]
            # Lower highs: each recent swing high lower than previous in sequence
            lower_highs = recent_highs[2] < recent_highs[1] < recent_highs[0]

        if len(swing_lows) >= 3:
            recent_lows = [price for _, price in swing_lows[-3:]]
            # Lower lows: each recent swing low lower than previous in sequence
            lower_lows = recent_lows[2] < recent_lows[1] < recent_lows[0]

        print("\n🔎 Pattern Detection:")
        print(f"   Higher Highs: {higher_highs}")
        print(f"   Higher Lows: {higher_lows}")
        print(f"   Lower Highs: {lower_highs}")
        print(f"   Lower Lows: {lower_lows}")

        # Check for structure breaks
        most_recent_swing_high = swing_highs[-1][1] if swing_highs else float("inf")
        most_recent_swing_low = swing_lows[-1][1] if swing_lows else float("-inf")

        bullish_break = current_price > most_recent_swing_high
        bearish_break = current_price < most_recent_swing_low

        print(f"   Bullish Break (above swing high): {bullish_break}")
        print(f"   Bearish Break (below swing low): {bearish_break}")

        # Determine direction based on MARKET STRUCTURE (SMC principle)
        # Structure takes precedence over individual breaks
        if higher_highs and higher_lows:
            direction = "bullish"
            print("\n✅ RESULT: BULLISH structure (higher highs + higher lows)")
        elif lower_highs and lower_lows:
            direction = "bearish"
            print("\n❌ RESULT: BEARISH structure (lower highs + lower lows)")
        else:
            # No clear structure - check for potential break-based direction
            if bullish_break:
                direction = "bullish"
                print(
                    f"\n✅ RESULT: POTENTIAL BULLISH (price broke above swing high {most_recent_swing_high:.4f})"
                )
            elif bearish_break:
                direction = "bearish"
                print(
                    f"\n❌ RESULT: POTENTIAL BEARISH (price broke below swing low {most_recent_swing_low:.4f})"
                )
            else:
                direction = "ranged"
                print("\n⚪ RESULT: RANGED structure (no clear trend or break)")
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
            manual_direction = self._analyze_market_structure_manual(df, symbol, limit)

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
