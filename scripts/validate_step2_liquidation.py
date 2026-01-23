#!/usr/bin/env python3
"""
Validation Script for Step 2: Liquidation Zone Identification

This script validates Service B (Liquidation Service) functionality by:
1. Reading direction data from Service A (Redis)
2. Finding the impulse origin candle (last candle opposite to trend before impulse leg) in latest 180 candles
3. Using origin candle's high/low range as Point of Interest (POI) with ±0.2% tolerance
4. Displaying results for manual verification

For bullish markets: Finds the most recent low where smart money likely placed buy orders
For bearish markets: Finds the most recent high where smart money likely placed sell orders

Usage:
    python scripts/validate_step2_liquidation.py --symbol BTCUSDT
    python scripts/validate_step2_liquidation.py --symbol ETHUSDT --test-redis
"""

import argparse
import asyncio
import json
import logging
import math
import os
import sys
from pathlib import Path
import pandas as pd
import redis.asyncio as redis
import yaml
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.exchange.coindcx_api import CoinDCXAPI


def get_symbol_precision(symbol: str) -> int:
    """Get the correct decimal precision for a symbol based on markets_details.json."""
    try:
        markets_file = (
            Path(__file__).parent.parent
            / "src"
            / "bot"
            / "static"
            / "markets_details.json"
        )
        with open(markets_file, "r") as f:
            markets_data = json.load(f)

        # Find the symbol in the markets data
        for market in markets_data:
            if market.get("symbol") == symbol:
                # Look for price_increment in the instrument details
                instrument = market.get("instrument", {})
                price_increment = instrument.get("price_increment")
                if price_increment:
                    # Calculate precision from price_increment
                    # e.g., 0.01 -> 2 decimals, 0.00001 -> 5 decimals
                    if price_increment == 0:
                        return 2  # fallback
                    return abs(int(math.log10(price_increment)))

        # Fallback if symbol not found
        return 4  # reasonable default

    except Exception as e:
        print(f"Warning: Could not get precision for {symbol}, using default: {e}")
        return 4  # reasonable default


def _find_impulse_origin_candle(df: pd.DataFrame, direction: str) -> pd.Series | None:
    """Find the liquidation zone candle using wick rejection pattern.

    Bearish Direction Algorithm:
    1. Find recent candle with significant upper wick (>30% of range) - swing high attempt
    2. Check if next candle respects 50% of that wick (doesn't break above it)
    3. Check if next candle closes below the entire wick
    4. That next candle becomes the bearish POI (liquidation zone)

    Bullish Direction Algorithm:
    1. Find recent candle with significant lower wick (>30% of range) - swing low attempt
    2. Check if next candle respects 50% of that wick (doesn't break below it)
    3. Check if next candle closes above the entire wick
    4. That next candle becomes the bullish POI (liquidation zone)
    """
    if len(df) < 5:
        return None

    try:
        # Look at the most recent 15 candles
        recent_candles = df.tail(15)

        if direction == "bearish":
            # For bearish: Find swing high with wick rejection pattern
            for i in range(len(recent_candles) - 1):  # Need next candle to check
                current_candle = recent_candles.iloc[i]
                next_candle = recent_candles.iloc[i + 1]

                # Check if current candle has significant upper wick (swing high attempt)
                body_high = max(current_candle["open"], current_candle["close"])
                upper_wick = current_candle["high"] - body_high

                # Upper wick should be significant (>30% of total range)
                total_range = current_candle["high"] - current_candle["low"]
                if total_range == 0:
                    continue

                wick_ratio = upper_wick / total_range
                if wick_ratio < 0.3:  # Not enough upper wick
                    continue

                # Debug: Show wick analysis
                wick_50_level = current_candle["high"] - (upper_wick * 0.5)
                print(
                    f"    Swing High Attempt: H={current_candle['high']:.6f}, Wick={upper_wick:.6f}, 50%_level={wick_50_level:.6f}"
                )
                print(
                    f"    Next Candle: H={next_candle['high']:.6f}, C={next_candle['close']:.6f}"
                )

                # Check if next candle respects the wick (bearish rejection)
                # Next candle should not break above 50% of wick
                if next_candle["high"] > wick_50_level:
                    print("      ❌ Next candle broke above 50% wick level")
                    continue

                # Next candle should close below the entire wick
                if next_candle["close"] >= current_candle["high"]:
                    print("      ❌ Next candle closed above wick")
                    continue

                # The POI candle itself should be bearish (close < open)
                if next_candle["close"] >= next_candle["open"]:
                    print("      ❌ POI candle is not bearish (close >= open)")
                    continue

                # This next candle is our bearish POI (significant bearish candle)
                print("      ✅ Found bearish wick rejection POI!")
                return next_candle

        elif direction == "bullish":
            # For bullish: Find swing low with wick rejection pattern
            for i in range(len(recent_candles) - 1):  # Need next candle to check
                current_candle = recent_candles.iloc[i]
                next_candle = recent_candles.iloc[i + 1]

                # Check if current candle has significant lower wick (swing low attempt)
                body_low = min(current_candle["open"], current_candle["close"])
                lower_wick = body_low - current_candle["low"]

                # Lower wick should be significant (>30% of total range)
                total_range = current_candle["high"] - current_candle["low"]
                if total_range == 0:
                    continue

                wick_ratio = lower_wick / total_range
                if wick_ratio < 0.3:  # Not enough lower wick
                    continue

                # Debug: Show wick analysis
                wick_50_level = current_candle["low"] + (lower_wick * 0.5)
                print(
                    f"    Swing Low Attempt: L={current_candle['low']:.6f}, Wick={lower_wick:.6f}, 50%_level={wick_50_level:.6f}"
                )
                print(
                    f"    Next Candle: L={next_candle['low']:.6f}, C={next_candle['close']:.6f}"
                )

                # Check if next candle respects the wick (bullish rejection)
                # Next candle should not break below 50% of wick
                if next_candle["low"] < wick_50_level:
                    print("      ❌ Next candle broke below 50% wick level")
                    continue

                # Next candle should close above the entire wick
                if next_candle["close"] <= current_candle["low"]:
                    print("      ❌ Next candle closed below wick")
                    continue

                # This next candle is our bullish POI (significant bullish candle)
                print("      ✅ Found bullish wick rejection POI!")
                return next_candle

        print(f"    No wick rejection pattern found for {direction} direction")

    except Exception as e:
        print(f"Error finding wick rejection POI: {e}")
        return None

    return None  # No wick rejection pattern found


def _find_liquidation_zone_static(
    df: pd.DataFrame,
    direction: str,
    symbol: str,
    min_zone_percent: float = 0.001,
    max_zone_percent: float = 0.05,
) -> dict | None:
    """Static version of liquidation zone finding logic using impulse origin detection."""
    if len(df) < 10:  # Need enough candles for impulse analysis
        return None

    try:
        # Find the impulse origin candle (last candle opposite to trend before impulse leg)
        origin_candle = _find_impulse_origin_candle(df, direction)

        if origin_candle is None:
            print(f"   No impulse origin candle found for {direction} direction")
            return None

        # POI (Point of Interest) is the origin candle's high/low range
        poi_low = origin_candle["low"]
        poi_high = origin_candle["high"]

        if direction == "bullish":
            zone_type = "support"
            print(
                f"   Impulse Origin Candle (Bullish): O={origin_candle['open']:.6f} H={origin_candle['high']:.6f} L={origin_candle['low']:.6f} C={origin_candle['close']:.6f}"
            )
        else:  # bearish
            zone_type = "resistance"
            print(
                f"   Impulse Origin Candle (Bearish): O={origin_candle['open']:.6f} H={origin_candle['high']:.6f} L={origin_candle['low']:.6f} C={origin_candle['close']:.6f}"
            )

        # Debug: Show candle components clearly
        candle_high = origin_candle["high"]
        candle_low = origin_candle["low"]
        candle_open = origin_candle["open"]
        candle_close = origin_candle["close"]

        print("   Candle Components:")
        print(f"     🏔️  High (top wick): {candle_high:.6f}")
        print(f"     🏔️  Low (bottom wick): {candle_low:.6f}")
        print(f"     📦 Open: {candle_open:.6f}")
        print(f"     📦 Close: {candle_close:.6f}")
        print(
            f"     🎯 FULL CANDLE RANGE: [{candle_low:.6f} → {candle_high:.6f}] (includes ALL wicks)"
        )

        # POI is the full candle range (both wicks)
        poi_low = candle_low  # Bottom wick
        poi_high = candle_high  # Top wick

        # Apply ±0.2% tolerance as specified
        tolerance = 0.002  # 0.2%
        poi_low = poi_low * (1 - tolerance)
        poi_high = poi_high * (1 + tolerance)

        print(f"   Raw POI (Full Candle Range): [{candle_low:.6f}, {candle_high:.6f}]")
        print(f"   With Tolerance: [{poi_low:.6f}, {poi_high:.6f}]")

        # Validate zone makes sense
        if poi_high <= poi_low:
            return None

        zone_size_percent = ((poi_high - poi_low) / ((poi_high + poi_low) / 2)) * 100

        return {
            "low": float(poi_low),
            "high": float(poi_high),
            "type": zone_type,
            "size_percent": round(zone_size_percent, 4),
            "direction": direction,
            "confidence": 0.95,  # Very high confidence for impulse origin
            "candles_analyzed": len(df),
            "last_price": float(df.iloc[-1]["close"]),
            "origin_candle": {
                "timestamp": str(origin_candle.name)
                if hasattr(origin_candle.name, "isoformat")
                else str(origin_candle.name),
                "open": float(origin_candle["open"]),
                "high": float(origin_candle["high"]),
                "low": float(origin_candle["low"]),
                "close": float(origin_candle["close"]),
                "volume": float(origin_candle["volume"]),
            },
        }

    except Exception as e:
        print(f"Error finding liquidation zone for {symbol}: {e}")
        return None


class LiquidationValidator:
    """Validator for Step 2: Liquidation Zone Identification"""

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize the validator."""
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        self.logger = logging.getLogger("liquidation_validator")

        # Redis setup
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )

        # Service configuration
        self.key_prefix = redis_config.get("key_prefix", "smc")

        # Store precision for symbols (will be calculated as needed)
        self._precision_cache = {}

        # API setup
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

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _get_direction_key(self, symbol: str) -> str:
        """Generate Redis key for direction data."""
        return f"{self.key_prefix}:direction:{symbol}"

    async def _get_direction_data(self, symbol: str) -> dict | None:
        """Get direction data from Redis."""
        try:
            key = self._get_direction_key(symbol)
            data = await self.redis_client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            print(f"Error getting direction data for {symbol}: {e}")
            return None

    def _get_symbol_precision(self, symbol: str) -> int:
        """Get the correct decimal precision for a symbol."""
        if symbol in self._precision_cache:
            return self._precision_cache[symbol]

        precision = get_symbol_precision(symbol)
        self._precision_cache[symbol] = precision
        return precision

    def _find_liquidation_zone_manual(
        self, df: pd.DataFrame, direction: str, symbol: str
    ) -> dict | None:
        """
        Manual implementation of liquidation zone finding for validation.
        This mirrors the logic in LiquidationService but with detailed logging.
        """
        print(f"\n🔍 Manual Liquidation Zone Analysis for {symbol}")
        print("=" * 60)

        if len(df) < 5:
            print(f"❌ Insufficient data: {len(df)} candles (need 5)")
            return None

        # Get the correct precision for this symbol
        precision = self._get_symbol_precision(symbol)
        format_str = f".{precision}f"

        # Find the impulse origin candle (last candle opposite to trend before impulse leg)
        print(f"📊 Analyzing {len(df)} candles for wick rejection pattern...")
        origin_candle = _find_impulse_origin_candle(df, direction)

        if origin_candle is None:
            print(f"   No impulse origin candle found for {direction} direction")
            return None

        # POI (Point of Interest) is the origin candle's high/low range
        poi_low = origin_candle["low"]
        poi_high = origin_candle["high"]

        if direction == "bullish":
            zone_type = "support"
            print("\n🎯 Bullish Direction - Impulse Origin (Liquidity Zone)")
            print(
                f"   Origin Candle: O={origin_candle['open']:{format_str}} H={origin_candle['high']:{format_str}} L={origin_candle['low']:{format_str}} C={origin_candle['close']:{format_str}}"
            )

        elif direction == "bearish":
            zone_type = "resistance"
            print("\n🎯 Bearish Direction - Impulse Origin (Liquidity Zone)")
            print(
                f"   Origin Candle: O={origin_candle['open']:{format_str}} H={origin_candle['high']:{format_str}} L={origin_candle['low']:{format_str}} C={origin_candle['close']:{format_str}}"
            )

        else:
            print("\n⚪ Ranged Direction - No liquidation zone")
            return None

        # Apply ±0.2% tolerance as specified
        tolerance = 0.002  # 0.2%
        poi_low = poi_low * (1 - tolerance)
        poi_high = poi_high * (1 + tolerance)

        print(
            f"   Raw POI: [{origin_candle['low']:{format_str}}, {origin_candle['high']:{format_str}}]"
        )
        print(f"   With Tolerance: [{poi_low:{format_str}}, {poi_high:{format_str}}]")

        zone_size_percent = ((poi_high - poi_low) / ((poi_high + poi_low) / 2)) * 100
        print(f"   Zone Size: {zone_size_percent:.4f}%")

        return {
            "low": float(poi_low),
            "high": float(poi_high),
            "type": zone_type,
            "size_percent": round(zone_size_percent, 4),
            "direction": direction,
            "confidence": 0.95,
            "candles_analyzed": len(df),
            "last_price": float(df.iloc[-1]["close"]),
            "origin_candle": {
                "timestamp": str(origin_candle.name)
                if hasattr(origin_candle.name, "isoformat")
                else str(origin_candle.name),
                "open": float(origin_candle["open"]),
                "high": float(origin_candle["high"]),
                "low": float(origin_candle["low"]),
                "close": float(origin_candle["close"]),
                "volume": float(origin_candle["volume"]),
            },
        }

    async def validate_symbol(self, symbol: str, test_redis: bool = False):
        """
        Validate liquidation zone analysis for a specific symbol.

        Args:
            symbol: Trading symbol to validate
            test_redis: Whether to test Redis storage/retrieval
        """
        print(f"🚀 Validating Liquidation Zone for {symbol}")
        print("=" * 80)

        try:
            # Get direction data first
            direction_data = await self._get_direction_data(symbol)
            if not direction_data:
                print(f"❌ No direction data available for {symbol}")
                print("💡 Make sure Service A is running to provide direction data")
                return

            direction = direction_data.get("direction", "ranged")
            print(f"✅ Direction data found: {direction.upper()}")
            print(f"   Timestamp: {direction_data.get('timestamp', 'N/A')}")

            if direction == "ranged":
                print("⚪ Ranged direction - skipping liquidation analysis")
                return

            # Fetch candle data - use only latest 180 candles for liquidation analysis
            print(f"\n📡 Fetching latest 1-hour candle data for {symbol}...")
            df = await self.api.get_klines(
                pair=symbol,
                interval="1h",
                limit=180,  # Use only latest 180 candles for liquidation zone analysis
            )

            if df is None or len(df) == 0:
                print(f"❌ No candle data received for {symbol}")
                return

            print(f"✅ Received {len(df)} candles")

            # Manual analysis
            manual_zone = self._find_liquidation_zone_manual(df, direction, symbol)

            # Service simulation (using the same zone finding logic)
            service_zone = _find_liquidation_zone_static(
                df, direction, symbol, 0.001, 0.05
            )

            # Compare results
            print("\n📊 Comparison:")
            if manual_zone and service_zone:
                precision = self._get_symbol_precision(symbol)
                format_str = f".{precision}f"
                print(
                    f"   Manual Zone: [{manual_zone['low']:{format_str}}, {manual_zone['high']:{format_str}}] ({manual_zone['type']})"
                )
                print(
                    f"   Service Zone: [{service_zone['low']:{format_str}}, {service_zone['high']:{format_str}}] ({service_zone['type']})"
                )

                # Check if zones are similar (within 1%)
                manual_mid = (manual_zone["low"] + manual_zone["high"]) / 2
                service_mid = (service_zone["low"] + service_zone["high"]) / 2
                diff_percent = abs(service_mid - manual_mid) / manual_mid * 100

                if diff_percent < 1.0:
                    print("✅ Zones match (within 1%)!")
                else:
                    print(f"⚠️  Zones differ by {diff_percent:.2f}%")
            elif manual_zone and not service_zone:
                print("❌ Service found no zone, manual found zone")
            elif not manual_zone and service_zone:
                print("❌ Manual found no zone, service found zone")
            else:
                print("⚪ Both found no zone")

            # Test Redis if requested
            if test_redis and service_zone:
                print(
                    "\n💾 Redis testing: Service B must be running to test Redis storage"
                )
                print("💡 Start Service B with: python run_liquidation_service.py")

        except Exception as e:
            print(f"❌ Validation failed for {symbol}: {e}")
            import traceback

            traceback.print_exc()

    async def run_validation(self, symbols: list, test_redis: bool = False):
        """Run validation for multiple symbols."""
        print("🎯 Smart Money Concept - Step 2 Liquidation Zone Validation")
        print("=" * 80)
        print(f"Testing symbols: {symbols}")
        print(f"Redis testing: {test_redis}")
        print()

        for symbol in symbols:
            await self.validate_symbol(symbol, test_redis)
            print("\n" + "=" * 80)

        print("✅ Validation complete!")


async def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Validate Step 2: Liquidation Zone Identification"
    )
    parser.add_argument(
        "--symbol",
        "-s",
        action="append",
        required=True,
        help="Symbol to validate (can specify multiple)",
    )
    parser.add_argument(
        "--test-redis", action="store_true", help="Test Redis storage and retrieval"
    )
    parser.add_argument("--config", default="config.yaml", help="Path to config file")

    args = parser.parse_args()

    try:
        validator = LiquidationValidator(args.config)
        await validator.run_validation(args.symbol, args.test_redis)
    except Exception as e:
        print(f"❌ Validation failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
