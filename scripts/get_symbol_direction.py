#!/usr/bin/env python3
"""
Symbol Direction Checker

Quick script to determine the market direction of any symbol using
the same swing validity logic as Service A (Direction Service).

This script uses advanced market structure analysis to determine if a symbol
is in a bullish, bearish, or ranged market condition.

Logic:
- By default, reads direction from Redis (Service A pipeline)
- If no Redis data, analyzes last 70 candles for market structure
- Uses swing detection + unbroken logic for validation
- Bullish: Higher highs + Unbroken lows pattern
- Bearish: Unbroken highs + Lower lows pattern

Usage:
    python scripts/get_symbol_direction.py --symbol BTCUSDT
    python scripts/get_symbol_direction.py --symbol ETHUSDT --timeframe 1h
    python scripts/get_symbol_direction.py --symbol SOLUSDT --no-redis  # Analyze from scratch
    python scripts/get_symbol_direction.py --symbol ADAUSDT --use-redis  # Explicit Redis usage

Exit Codes:
    0: Bullish direction
    1: Bearish direction
    2: Ranged direction
    3: Error occurred
"""

import argparse
import asyncio
import sys
import os

# Add src to path
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "src"))

from bot.exchange.coindcx_api import CoinDCXAPI
import redis.asyncio as redis
from dotenv import load_dotenv
import pandas as pd
import logging
import yaml

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)


class DirectionChecker:
    def __init__(self, config_path: str = "config.yaml"):
        load_dotenv()
        self.api_key = os.getenv("COINDCX_API_KEY")
        self.api_secret = os.getenv("COINDCX_API_SECRET")

        if not self.api_key or not self.api_secret:
            raise ValueError("API credentials not found in .env file")

        # Load configuration
        self.config = self._load_config(config_path)
        redis_config = self.config.get("redis", {})

        self.api = CoinDCXAPI(
            api_key=self.api_key,
            api_secret=self.api_secret,
            base_url="https://api.coindcx.com",
            logger=logging.getLogger("direction_checker"),
            use_futures=True,
            config=self.config,
        )

        # Redis setup
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            decode_responses=True,
        )

        self.candles_required = redis_config.get("validation_candles", 70)
        
        # Swing point detection configuration
        self.swing_point_lookback = redis_config.get("swing_point_lookback", 3)

    def _load_config(self, config_path: str) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            logging.warning(f"Could not load config from {config_path}: {e}, using defaults")
            return {}

    async def get_symbol_direction(
        self, symbol: str, timeframe: str = "30m", use_redis: bool = True
    ) -> str:
        """
        Determine market direction and find POIs for a symbol.

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')
            timeframe: Timeframe for analysis ('30m', '1h', etc.)
            use_redis: If True, read direction from Redis (Service A output).
                       If False, analyze direction from scratch.

        Returns:
            "bullish", "bearish", or "ranged"
        """
        print(f"🔍 Analyzing {symbol} using {timeframe} timeframe...")
        if use_redis:
            print("📡 Reading direction from Redis (Service A pipeline)")
        else:
            print("🔬 Analyzing direction from scratch")
        print("=" * 60)

        # Check Redis for direction data first (if enabled)
        redis_direction = None
        if use_redis:
            redis_direction = await self._get_direction_from_redis(symbol)

        try:
            # Fetch candle data
            print(f"📡 Fetching {self.candles_required} candles...")
            df = await self.api.get_klines(
                pair=symbol, interval=timeframe, limit=self.candles_required
            )

            if df.empty or len(df) < self.candles_required:
                print(
                    f"❌ Insufficient data: {len(df) if not df.empty else 0} candles received"
                )
                return "insufficient_data"

            print(f"✅ Received {len(df)} candles")
            print(f"📊 Price range: {df['low'].min():.6f} - {df['high'].max():.6f}")
            print(f"📊 Current price: {df.iloc[-1]['close']:.6f}")

            # Apply market structure analysis
            direction = self._analyze_market_structure(
                df, symbol, timeframe, redis_direction
            )

            print("\n" + "=" * 60)
            print(f"🎯 FINAL RESULT: {symbol} is {direction.upper()}")
            print("=" * 60)

            return direction

        except Exception as e:
            print(f"❌ Error analyzing {symbol}: {e}")
            return "error"

    def _analyze_market_structure(
        self, df: pd.DataFrame, symbol: str, timeframe: str, redis_direction: str = None
    ) -> str:
        """
        Analyze market structure using swing detection + validity logic (same as Service B).
        """
        print(f"\n🔍 Applying Structure Analysis Logic ({timeframe}):")

        # Step 1: Find swing points (same as liquidation service)
        swing_highs, swing_lows = self._find_swing_points(df)

        print(
            f"   📊 Found {len(swing_highs)} swing highs, {len(swing_lows)} swing lows"
        )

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

        print(
            f"   📊 Bullish Pattern: {len(bullish_highs)} highs + {len(bullish_lows)} lows = {bullish_score} total"
        )
        print(
            f"   📊 Bearish Pattern: {len(bearish_highs)} highs + {len(bearish_lows)} lows = {bearish_score} total"
        )

        # Determine direction based on which pattern has more valid levels
        if bullish_score > bearish_score and bullish_score >= 3:
            direction = "bullish"
            valid_highs = bullish_highs
            valid_lows = bullish_lows
            print(
                f"\n✅ RESULT: BULLISH structure (stronger pattern: {bullish_score} vs {bearish_score})"
            )
        elif bearish_score > bullish_score and bearish_score >= 3:
            direction = "bearish"
            valid_highs = bearish_highs
            valid_lows = bearish_lows
            print(
                f"\n❌ RESULT: BEARISH structure (stronger pattern: {bearish_score} vs {bullish_score})"
            )
        else:
            direction = "ranged"
            valid_highs = []
            valid_lows = []
            print(
                f"\n🟡 RESULT: RANGED structure (no clear pattern dominance: {bullish_score} vs {bearish_score})"
            )

        # Step 3: Find structure breaks and POIs if we have a clear direction
        pois = []
        if direction in ["bullish", "bearish"]:
            pois = self._find_structure_breaks_and_pois(
                df, valid_highs, valid_lows, direction
            )

        # Valid points will be counted in display below

        # Show pattern results
        if direction == "bullish":
            print(f"   📊 Valid Highs (higher highs): {len(valid_highs)}")
            print(f"   📊 Valid Lows (unbroken lows): {len(valid_lows)}")
        elif direction == "bearish":
            print(f"   📊 Valid Highs (unbroken highs): {len(valid_highs)}")
            print(f"   📊 Valid Lows (lower lows): {len(valid_lows)}")

        # Show all valid highs
        if valid_highs:
            pattern_type = (
                "higher highs" if direction == "bullish" else "unbroken highs"
            )
            print(f"   📈 Valid Swing Highs ({pattern_type}):")
            for i, (idx, price) in enumerate(valid_highs):
                print(f"      #{i + 1:2d}: Price {price:.6f} at candle {idx:3d}")
        else:
            print("   📈 No valid swing highs found")

        # Show all valid lows
        if valid_lows:
            pattern_type = "unbroken lows" if direction == "bullish" else "lower lows"
            print(f"   📉 Valid Swing Lows ({pattern_type}):")
            for i, (idx, price) in enumerate(valid_lows):
                print(f"      #{i + 1:2d}: Price {price:.6f} at candle {idx:3d}")
        else:
            print("   📉 No valid swing lows found")

        # Show POIs (Potential Areas of Interest)
        if pois:
            print(f"\n🎯 POTENTIAL AREAS OF INTEREST ({len(pois)} zones):")
            for i, poi in enumerate(pois):
                print(
                    f"   #{i + 1}: Candle {poi['poi_candle_idx']:3d} | Range: {poi['poi_price_range'][0]:.6f} - {poi['poi_price_range'][1]:.6f}"
                )
                print(
                    f"       Break at candle {poi['break_candle_idx']:3d} above/below level {poi['break_level']:.6f} ({poi['direction']})"
                )
        else:
            print("\n🎯 No potential areas of interest found")

        return direction

    def _find_swing_points(self, df: pd.DataFrame, lookback: int | None = None) -> tuple:
        """Find swing highs and swing lows in the dataframe (same as liquidation service)."""
        if lookback is None:
            lookback = self.swing_point_lookback
            
        swing_highs = []
        swing_lows = []

        # Need at least lookback*2 + 1 candles for swing detection
        if len(df) < lookback * 2 + 1:
            return swing_highs, swing_lows

        for i in range(lookback, len(df) - lookback):
            # Check for swing high (higher than candles on both sides)
            is_swing_high = True
            for j in range(-lookback, lookback + 1):
                if j != 0 and df.iloc[i]["high"] <= df.iloc[i + j]["high"]:
                    is_swing_high = False
                    break
            if is_swing_high:
                swing_highs.append((i, df.iloc[i]["high"]))

            # Check for swing low (lower than candles on both sides)
            is_swing_low = True
            for j in range(-lookback, lookback + 1):
                if j != 0 and df.iloc[i]["low"] >= df.iloc[i + j]["low"]:
                    is_swing_low = False
                    break
            if is_swing_low:
                swing_lows.append((i, df.iloc[i]["low"]))

        return swing_highs, swing_lows

    def _find_structure_breaks_and_pois(
        self, df: pd.DataFrame, valid_highs: list, valid_lows: list, direction: str
    ) -> list:
        """Find structure breaks and their preceding POIs."""
        pois = []

        if direction == "bullish":
            # For bullish: Find candles that broke above valid swing highs
            for swing_idx, swing_price in valid_highs:
                # Look for the most recent candle that broke above this swing high
                for i in range(swing_idx + 1, len(df)):
                    candle = df.iloc[i]
                    if candle["close"] > swing_price:
                        # This candle broke the structure
                        # The candle immediately before it is the POI
                        if i > 0:
                            poi_candle = df.iloc[i - 1]
                            pois.append(
                                {
                                    "poi_candle_idx": i - 1,
                                    "poi_price_range": [
                                        poi_candle["low"],
                                        poi_candle["high"],
                                    ],
                                    "break_candle_idx": i,
                                    "break_level": swing_price,
                                    "direction": "bullish",
                                }
                            )
                        break  # Only take the first (most recent) break for each swing

        elif direction == "bearish":
            # For bearish: Find candles that broke below valid swing lows
            for swing_idx, swing_price in valid_lows:
                # Look for the most recent candle that broke below this swing low
                for i in range(swing_idx + 1, len(df)):
                    candle = df.iloc[i]
                    if candle["close"] < swing_price:
                        # This candle broke the structure
                        # The candle immediately before it is the POI
                        if i > 0:
                            poi_candle = df.iloc[i - 1]
                            pois.append(
                                {
                                    "poi_candle_idx": i - 1,
                                    "poi_price_range": [
                                        poi_candle["low"],
                                        poi_candle["high"],
                                    ],
                                    "break_candle_idx": i,
                                    "break_level": swing_price,
                                    "direction": "bearish",
                                }
                            )
                        break  # Only take the first (most recent) break for each swing

        return pois

    async def _get_direction_from_redis(self, symbol: str) -> str | None:
        """Read direction data from Redis (Service A output)."""
        try:
            key = f"smc:direction:{symbol}"
            direction_data = await self.redis_client.get(key)

            if direction_data:
                # Service A stores direction data as JSON
                import json

                data = json.loads(direction_data)
                direction = data.get("direction")
                timestamp = data.get("timestamp")

                print(
                    f"✅ Direction data found: {direction.upper()} (from {timestamp})"
                )
                return direction
            else:
                print(f"❌ No direction data found in Redis for {symbol}")
                return None

        except Exception as e:
            print(f"❌ Error reading from Redis: {e}")
            return None


async def main():
    parser = argparse.ArgumentParser(
        description="Check market direction for any symbol"
    )
    parser.add_argument(
        "--symbol", required=True, help="Trading symbol (e.g., BTCUSDT)"
    )
    parser.add_argument(
        "--timeframe",
        default="30m",
        choices=["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
        help="Timeframe for analysis (default: 30m)",
    )
    parser.add_argument(
        "--use-redis",
        action="store_true",
        default=True,
        help="Read direction from Redis (Service A pipeline)",
    )
    parser.add_argument(
        "--no-redis", action="store_true", help="Don't use Redis, analyze from scratch"
    )

    args = parser.parse_args()

    # Handle conflicting options
    if args.no_redis:
        use_redis = False
    else:
        use_redis = args.use_redis

    try:
        checker = DirectionChecker()
        direction = await checker.get_symbol_direction(
            args.symbol.upper(), args.timeframe, use_redis
        )

        # Exit with different codes based on direction for scripting
        if direction == "bullish":
            sys.exit(0)  # Success
        elif direction == "bearish":
            sys.exit(1)  # Error-like for bearish
        else:
            sys.exit(2)  # Different code for ranged

    except KeyboardInterrupt:
        print("\n⚠️ Interrupted by user")
        sys.exit(130)
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        sys.exit(3)


if __name__ == "__main__":
    asyncio.run(main())
