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
from bot.core.swing_analysis import (
    analyze_market_structure,
    apply_bullish_criteria,
    apply_bearish_criteria,
)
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

        # Get settings from cascade configuration
        direction_cascade = redis_config.get(
            "direction_detection_cascade", [[120, 5], [70, 3], [30, 3]]
        )
        # Use max candles from cascade for data fetching
        self.candles_required = (
            max(cfg[0] for cfg in direction_cascade) if direction_cascade else 120
        )
        # Use first cascade config's lookback
        self.swing_point_lookback = direction_cascade[0][1] if direction_cascade else 5

        self.min_swings_required = redis_config.get("min_swings_required", 3)
        self.subsequence_threshold_pct = redis_config.get(
            "subsequence_threshold_pct", 50.0
        )
        self.tiebreaker_delta_threshold_pct = redis_config.get(
            "tiebreaker_delta_threshold_pct", 3.0
        )

        # Manipulation candle filter parameters
        self.manipulation_filter_enabled = redis_config.get(
            "manipulation_filter_enabled", True
        )
        self.manipulation_wick_threshold = redis_config.get(
            "manipulation_wick_threshold", 0.65
        )
        self.manipulation_atr_multiplier = redis_config.get(
            "manipulation_atr_multiplier", 3.0
        )

    def _load_config(self, config_path: str) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            logging.warning(
                f"Could not load config from {config_path}: {e}, using defaults"
            )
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
        self,
        df: pd.DataFrame,
        symbol: str,
        timeframe: str,
        redis_direction: str | None = None,
    ) -> str:
        """
        Analyze market structure using Swing Subsequence algorithm (same as Service A).
        Uses LIS/LDS with first-to-last delta tiebreaker for conflicts.
        """
        print(f"\n🔍 Applying Swing Subsequence Analysis ({timeframe}):")

        # Use core module for market structure analysis
        result = analyze_market_structure(
            df,
            lookback=self.swing_point_lookback,
            subsequence_threshold_pct=self.subsequence_threshold_pct,
            min_swings_required=self.min_swings_required,
            tiebreaker_delta_threshold_pct=self.tiebreaker_delta_threshold_pct,
            filter_manipulation=self.manipulation_filter_enabled,
            manipulation_wick_threshold=self.manipulation_wick_threshold,
            manipulation_atr_multiplier=self.manipulation_atr_multiplier,
        )

        swing_highs = result["swing_highs"]
        swing_lows = result["swing_lows"]
        direction = result["direction"]
        reason = result.get("reason", "")

        print(
            f"   📊 Found {len(swing_highs)} swing highs, {len(swing_lows)} swing lows"
        )

        # Show raw swing points
        if swing_highs:
            print("\n   📈 RAW SWING HIGHS:")
            for i, (idx, price) in enumerate(swing_highs, 1):
                print(f"      High #{i}: {price:.8f} at candle index {idx}")

        if swing_lows:
            print("\n   📉 RAW SWING LOWS:")
            for i, (idx, price) in enumerate(swing_lows, 1):
                print(f"      Low #{i}: {price:.8f} at candle index {idx}")

        # Show LIS/LDS analysis
        print("\n   🔍 SWING SUBSEQUENCE ANALYSIS:")
        print(
            f"      LIS(highs) - Higher Highs: {result.get('lis_highs_length', 0)} (threshold: {result.get('highs_threshold', 0)})"
        )
        print(
            f"      LDS(highs) - Lower Highs: {result.get('lds_highs_length', 0)} (threshold: {result.get('highs_threshold', 0)})"
        )
        print(
            f"      LIS(lows) - Higher Lows: {result.get('lis_lows_length', 0)} (threshold: {result.get('lows_threshold', 0)})"
        )
        print(
            f"      LDS(lows) - Lower Lows: {result.get('lds_lows_length', 0)} (threshold: {result.get('lows_threshold', 0)})"
        )
        print(f"      Subsequence threshold: {self.subsequence_threshold_pct}%")

        # Show tiebreaker info if used
        if result.get("used_tiebreaker", False):
            delta_highs = result.get("delta_highs", 0.0)
            delta_lows = result.get("delta_lows", 0.0)
            tiebreaker_inconclusive = result.get("tiebreaker_inconclusive", False)
            if tiebreaker_inconclusive:
                print(
                    f"\n      🔄 TIEBREAKER INCONCLUSIVE (deltas < {self.tiebreaker_delta_threshold_pct}% threshold):"
                )
            else:
                print("\n      🔄 TIEBREAKER USED (both LIS and LDS valid):")
            print(
                f"         delta_highs = {delta_highs:+.2f}% ({'↑' if delta_highs > 0 else '↓' if delta_highs < 0 else '→'})"
            )
            print(
                f"         delta_lows = {delta_lows:+.2f}% ({'↑' if delta_lows > 0 else '↓' if delta_lows < 0 else '→'})"
            )

        # Show classification result
        if direction == "bullish":
            print(f"\n   ✅ RESULT: BULLISH ({reason})")
            # Filter swings using bullish criteria
            valid_highs, valid_lows = apply_bullish_criteria(
                df, swing_highs, swing_lows
            )
        elif direction == "bearish":
            print(f"\n   ❌ RESULT: BEARISH ({reason})")
            # Filter swings using bearish criteria
            valid_highs, valid_lows = apply_bearish_criteria(
                df, swing_highs, swing_lows
            )
        else:
            print(f"\n   🟡 RESULT: RANGED ({reason})")
            valid_highs = swing_highs
            valid_lows = swing_lows

        # Step 3: Find structure breaks and POIs if we have a clear direction
        pois = []
        if direction in ["bullish", "bearish"]:
            pois = self._find_structure_breaks_and_pois(
                df, valid_highs, valid_lows, direction
            )

        # Show filtered pattern results
        if direction == "bullish":
            print(
                f"   📊 Filtered: {len(valid_highs)} Higher Highs, {len(valid_lows)} Higher Lows (unbroken)"
            )
        elif direction == "bearish":
            print(
                f"   📊 Filtered: {len(valid_highs)} Lower Highs (unbroken), {len(valid_lows)} Lower Lows"
            )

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
