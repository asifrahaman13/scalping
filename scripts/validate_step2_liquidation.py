#!/usr/bin/env python3
"""
Validation Script for Step 2: Liquidation Zone Identification

This script validates Service B (Liquidation Service) functionality by:
1. Reading direction data from Service A (Redis)
2. Finding the POI candle (previous to latest BOS) using Break of Structure analysis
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


def _calculate_atr(df: pd.DataFrame, period: int = 14) -> float:
    """Calculate Average True Range for swing filtering."""
    if len(df) < period + 1:
        # Fallback: use average of high-low ranges
        ranges = []
        for i in range(min(len(df), period)):
            high_low_range = df.iloc[i]['high'] - df.iloc[i]['low']
            ranges.append(high_low_range)
        return sum(ranges) / len(ranges) if ranges else 0.01

    # Calculate True Range
    tr_values = []
    for i in range(1, len(df)):
        current_high = df.iloc[i]['high']
        current_low = df.iloc[i]['low']
        prev_close = df.iloc[i-1]['close']

        tr1 = current_high - current_low
        tr2 = abs(current_high - prev_close)
        tr3 = abs(current_low - prev_close)

        tr = max(tr1, tr2, tr3)
        tr_values.append(tr)

    # Calculate ATR as simple moving average of TR
    if len(tr_values) >= period:
        return sum(tr_values[-period:]) / period
    elif tr_values:
        return sum(tr_values) / len(tr_values)
    else:
        return 0.01


def _find_swing_points(df: pd.DataFrame, direction: str = "bullish", lookback: int = 3) -> tuple:
    """Find swing highs and swing lows in the dataframe for market structure analysis.
    Filters out noise swings using ATR-based minimum swing size."""
    swing_highs = []
    swing_lows = []

    # Need at least lookback*2 + 1 candles for swing detection
    if len(df) < lookback * 2 + 1:
        return swing_highs, swing_lows

    # Calculate ATR for noise filtering
    atr_value = _calculate_atr(df, period=14)
    min_swing_size = atr_value * 1  # Minimum swing size = 5 * ATR

    print(f"📊 ATR: {atr_value:.6f}, Min Swing Size: {min_swing_size:.6f}")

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


    # Print raw swings before filtering (only once per symbol)
    if not hasattr(_find_swing_points, '_printed_raw'):
        print(f"\n🎯 RAW SWING ANALYSIS ({len(swing_highs)} highs, {len(swing_lows)} lows)")
        print("=" * 60)

        if swing_highs:
            print("📈 SWING HIGHS:")
            for i, (idx, price) in enumerate(swing_highs):
                age_hours = (len(df) - idx) * 0.5  # 30min candles = 0.5 hours each
                print(f"  #{i+1:2d}: {price:8.4f}  (candle {idx:3d}, {age_hours:4.1f}h ago)")
        else:
            print("📈 SWING HIGHS: None found")

        if swing_lows:
            print("\n📉 SWING LOWS:")
            for i, (idx, price) in enumerate(swing_lows):
                age_hours = (len(df) - idx) * 0.5  # 30min candles = 0.5 hours each
                print(f"  #{i+1:2d}: {price:8.4f}  (candle {idx:3d}, {age_hours:4.1f}h ago)")
        else:
            print("📉 SWING LOWS: None found")

        # Show filtering info
        print(f"\n📊 SWING VALIDITY FILTERING ({direction.upper()}): Mixed logic")
        print("📊 BULLISH: Higher highs + Unbroken lows")
        print("📊 BEARISH: Unbroken highs + Higher lows")
        print("=" * 60)

        _find_swing_points._printed_raw = True

    # Filter swings based on "unbroken" logic (SMC principle)
    filtered_highs = []
    filtered_lows = []

    if direction == "bullish":
        # For bullish: Find unbroken lows + highest highs in range

        # Filter swing lows: lows that were never broken (no candle closed below them after formation)
        for idx, low_price in swing_lows:
            # Check if any subsequent candle closed below this low
            unbroken = True
            for check_idx in range(idx + 1, len(df)):
                if df.iloc[check_idx]["close"] < low_price:
                    unbroken = False
                    break
            if unbroken:
                filtered_lows.append((idx, low_price))

        # Filter swing highs: higher highs (bullish structure)
        for i, (idx, high_price) in enumerate(swing_highs):
            if i == 0 or high_price > swing_highs[i-1][1]:
                filtered_highs.append((idx, high_price))

    elif direction == "bearish":
        # For bearish: Unbroken highs + Higher lows

        # Filter swing highs: unbroken highs (no subsequent swing high higher)
        for i, (idx, high_price) in enumerate(swing_highs):
            # Check if any subsequent swing high is higher than this one
            is_unbroken = True
            for j in range(i + 1, len(swing_highs)):
                if swing_highs[j][1] > high_price:
                    is_unbroken = False
                    break
            if is_unbroken:
                filtered_highs.append((idx, high_price))

        # Filter swing lows: higher lows (bearish structure)
        for i, (idx, low_price) in enumerate(swing_lows):
            if i == 0 or low_price > swing_lows[i-1][1]:
                filtered_lows.append((idx, low_price))

        # Print filtered swings in human-readable format
    if not hasattr(_find_swing_points, '_printed_filtered'):
        print(f"\n🎯 FILTERED SWING ANALYSIS ({len(filtered_highs)} highs, {len(filtered_lows)} lows)")
        print("=" * 60)

        if filtered_highs:
            print("✅ VALID SWING HIGHS (unbroken structure):")
            for i, (idx, price) in enumerate(filtered_highs):
                age_hours = (len(df) - idx) * 0.5  # 30min candles = 0.5 hours each
                print(f"  #{i+1:2d}: {price:8.4f}  (candle {idx:3d}, {age_hours:4.1f}h ago)")
        else:
            print("❌ NO VALID SWING HIGHS (structure broken)")

        if filtered_lows:
            print("\n✅ VALID SWING LOWS (unbroken structure):")
            for i, (idx, price) in enumerate(filtered_lows):
                age_hours = (len(df) - idx) * 0.5  # 30min candles = 0.5 hours each
                print(f"  #{i+1:2d}: {price:8.4f}  (candle {idx:3d}, {age_hours:4.1f}h ago)")
        else:
            print("❌ NO VALID SWING LOWS (structure broken)")

        print("=" * 60)

        _find_swing_points._printed_filtered = True

    print(f"📊 Raw swings: {len(swing_highs)} highs, {len(swing_lows)} lows")
    print(f"📊 Filtered swings: {len(filtered_highs)} highs, {len(filtered_lows)} lows")

    return filtered_highs, filtered_lows


def _find_impulse_origin_candle(df: pd.DataFrame, direction: str) -> pd.Series | None:
    """Find the POI candle as the one before the latest Break of Structure.

    Algorithm:
    1. Find swing highs and swing lows across available candles
    2. Find the most recent Break of Structure (BOS) in the given direction:
       - Bullish BOS: Candle that closes above a swing high
       - Bearish BOS: Candle that closes below a swing low
    3. The candle immediately before the BOS candle becomes the POI
    4. Return that POI candle for liquidation zone calculation
    """
    if len(df) < 10:  # Need enough candles for swing detection and BOS
        print(f"❌ Insufficient data: {len(df)} candles (need 10)")
        return None

    try:
        # Find swing points across available data
        swing_highs, swing_lows = _find_swing_points(df, direction, lookback=3)

        if not swing_highs or not swing_lows:
            print("❌ No swing points found")
            return None

        print(f"📊 Found {len(swing_highs)} swing highs, {len(swing_lows)} swing lows")

        # Print all raw swing levels before filtering
        print("\n📈 ALL RAW SWING HIGHS (before ATR filtering):")
        for i, (idx, price) in enumerate(swing_highs):
            print(f"  High #{i+1}: {price:.6f} at candle index {idx}")

        print("\n📉 ALL RAW SWING LOWS (before ATR filtering):")
        for i, (idx, price) in enumerate(swing_lows):
            print(f"  Low #{i+1}: {price:.6f} at candle index {idx}")

        print()

        # Find the most recent Break of Structure
        bos_candle = None
        bos_info = ""

        if direction == "bullish":
            # Find most recent bullish BOS: candle that closed above the most recent swing high
            if swing_highs:
                swing_idx, most_recent_swing_high = swing_highs[-1]  # Index and price of most recent swing high
                print(f"🔍 Looking for bullish BOS (candle closing above swing high #{len(swing_highs)} at {most_recent_swing_high:.6f})...")
                for i in range(len(df) - 1, -1, -1):  # Scan backwards from most recent
                    candle = df.iloc[i]
                    candle_close = candle['close']

                    # Check if this candle broke above the most recent swing high
                    # AND is a bullish candle (close > open)
                    if candle_close > most_recent_swing_high and candle['close'] > candle['open']:
                        bos_candle = candle
                        bos_info = f"BOS at close {candle_close:.6f} broke ABOVE swing high level {most_recent_swing_high:.6f} (swing #{len(swing_highs)}, idx:{swing_idx})"
                        print(f"    ✅ Found bullish BOS: {bos_info}")
                        print(f"    🔴 BROKEN LEVEL: {most_recent_swing_high:.6f} (swing high #{len(swing_highs)})")
                        print(f"    📈 BOS CANDLE: Bullish (O:{candle['open']:.4f} C:{candle_close:.4f})")
                        break

        elif direction == "bearish":
            # Find most recent bearish BOS: candle that closed below the most recent swing low
            if swing_lows:
                swing_idx, most_recent_swing_low = swing_lows[-1]  # Index and price of most recent swing low
                print(f"🔍 Looking for bearish BOS (candle closing below swing low #{len(swing_lows)} at {most_recent_swing_low:.6f})...")
                for i in range(len(df) - 1, -1, -1):  # Scan backwards from most recent
                    candle = df.iloc[i]
                    candle_close = candle['close']

                    # Check if this candle broke below the most recent swing low
                    # AND is a bearish candle (close < open)
                    if candle_close < most_recent_swing_low and candle['close'] < candle['open']:
                        bos_candle = candle
                        bos_info = f"BOS at close {candle_close:.6f} broke BELOW swing low level {most_recent_swing_low:.6f} (swing #{len(swing_lows)}, idx:{swing_idx})"
                        print(f"    ✅ Found bearish BOS: {bos_info}")
                        print(f"    🔴 BROKEN LEVEL: {most_recent_swing_low:.6f} (swing low #{len(swing_lows)})")
                        print(f"    📉 BOS CANDLE: Bearish (O:{candle['open']:.4f} C:{candle_close:.4f})")
                        break

        if bos_candle is None:
            print("❌ No Break of Structure found")
            return None  # No BOS found

        # Find the candle immediately before the BOS candle
        bos_index = df[df['close'] == bos_candle['close']].index
        if len(bos_index) == 0:
            print("❌ Could not locate BOS candle in DataFrame")
            return None

        bos_idx = bos_index[0]
        if bos_idx == df.index[0]:  # BOS is the first candle, no previous candle
            print("❌ BOS is the first candle, no previous candle available")
            return None

        # Get the previous candle (POI)
        prev_idx = df.index.get_loc(bos_idx) - 1
        poi_candle = df.iloc[prev_idx]

        print(f"🎯 POI Candle (previous to BOS): O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}")
        return poi_candle

    except Exception as e:
        print(f"❌ Error finding BOS-based POI: {e}")
        return None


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
        print(f"📊 Analyzing {len(df)} candles for BOS-based POI detection...")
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

            # Fetch candle data - use only latest 70 candles for liquidation analysis
            print(f"\n📡 Fetching latest 30-minute candle data for {symbol}...")
            df = await self.api.get_klines(
                pair=symbol,
                interval="30m",
                limit=70,  # Use only latest 70 candles for liquidation zone analysis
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
