#!/usr/bin/env python3
"""
Validation Script for Step 2: Liquidation Zone Identification

This script validates Service B (Liquidation Service) functionality by:
1. Reading direction data from Service A (Redis)
2. Finding the POI candle (previous to latest BOS) using Break of Structure analysis
3. Using origin candle's high/low range as Point of Interest (POI) with configurable tolerance (default 0.0)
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

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

# Import after path setup (required for dynamic imports)
from bot.exchange.coindcx_api import CoinDCXAPI

# Import core analysis modules (shared logic)
from bot.core.swing_analysis import find_swing_points
from bot.core.technical_indicators import calculate_atr
from bot.core.fvg_analysis import find_fair_value_gaps
from bot.core.redis_keys import get_direction_key
from bot.core.poi_zones import create_poi_zones_from_swings

# Load environment variables
load_dotenv()


class LiquidationValidator:
    """Validator for Step 2: Liquidation Zone Identification"""

    def __init__(self, config_path: str = "config.yaml", timeframe: str | None = None):
        """Initialize the validator."""
        self.config_path = config_path
        self.config = self._load_config()
        self.zone_tolerance = float(
            self.config.get("strategy", {})
            .get("smart_money_liquidation", {})
            .get("zone_tolerance", 0.0)
        )

        # Setup logger
        self.logger = logging.getLogger("liquidation_validator")

        # Redis setup
        redis_config = self.config.get("redis", {})

        # Get timeframe from config if not provided, or use provided timeframe
        if timeframe is None:
            self.timeframe = redis_config.get("analysis_timeframe", "4h")
        else:
            self.timeframe = timeframe
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )

        # Service configuration
        self.key_prefix = redis_config.get("key_prefix", "smc")

        # Ranged market POI zone configuration
        self.ranged_max_resistance_zones = redis_config.get(
            "ranged_max_resistance_zones", 3
        )
        self.ranged_max_support_zones = redis_config.get("ranged_max_support_zones", 3)

        # Get swing point lookback from cascade configuration (use first config)
        direction_cascade = redis_config.get(
            "direction_detection_cascade", [[120, 5], [70, 3], [30, 3]]
        )
        # Use first cascade config's lookback for liquidation zone detection
        self.swing_point_lookback = direction_cascade[0][1] if direction_cascade else 5
        # Use max candles from cascade for data fetching
        self.max_candles = (
            max(cfg[0] for cfg in direction_cascade) if direction_cascade else 120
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

    def _timeframe_to_hours(self, timeframe: str) -> float:
        """Convert timeframe string to hours."""
        timeframe_map = {
            "1m": 1 / 60,
            "5m": 5 / 60,
            "15m": 15 / 60,
            "30m": 30 / 60,
            "1h": 1.0,
            "4h": 4.0,
            "1d": 24.0,
        }
        return timeframe_map.get(timeframe, 0.5)  # Default to 0.5 (30m) if unknown

    def get_symbol_precision(self, symbol: str) -> int:
        """Get the correct decimal precision for a symbol based on markets_details.json."""
        if symbol in self._precision_cache:
            return self._precision_cache[symbol]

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
                        if price_increment == 0:
                            precision = 2  # fallback
                        else:
                            precision = abs(int(math.log10(price_increment)))
                        self._precision_cache[symbol] = precision
                        return precision

            # Fallback if symbol not found
            precision = 4  # reasonable default
            self._precision_cache[symbol] = precision
            return precision

        except Exception as e:
            print(f"Warning: Could not get precision for {symbol}, using default: {e}")
            precision = 4  # reasonable default
            self._precision_cache[symbol] = precision
            return precision

    def _find_fair_value_gaps(
        self, df: pd.DataFrame, direction: str, symbol: str
    ) -> list | None:
        """Find Fair Value Gap (FVG) events that create POI zones.

        Uses ATR-based gap validation and checks if gap has been tested.

        Args:
            df: DataFrame with OHLCV data
            direction: "bullish" or "bearish"
            symbol: Trading symbol for logging

        Returns:
            List of FVG-based POI zone dicts or None if none found
        """
        if len(df) < 3:  # Need at least 3 candles for FVG detection
            return None

        # Get FVG parameters from config
        strategy_config = self.config.get("strategy", {}).get(
            "smart_money_execution", {}
        )
        fvg_atr_multiplier = strategy_config.get("fvg_atr_multiplier", 0.15)
        fvg_atr_period = strategy_config.get("fvg_atr_period", 20)

        # Calculate ATR for reference
        atr = calculate_atr(df, period=fvg_atr_period)
        min_gap_threshold = atr * fvg_atr_multiplier

        print(f"🔍 Finding {direction} FVG events (fair value gaps)...")
        print(f"   ATR({fvg_atr_period}) = {atr:.6f}")
        print(
            f"   Min gap threshold = {fvg_atr_multiplier} × ATR = {min_gap_threshold:.6f}"
        )
        print("   Gap must NOT have been tested by subsequent candles")

        # Use the core FVG module with ATR-based validation
        fvg_zones = find_fair_value_gaps(
            df,
            direction,
            atr_multiplier=fvg_atr_multiplier,
            atr_period=fvg_atr_period,
            logger=self.logger,
        )

        # Print detailed results for validation
        if fvg_zones:
            print(f"\n  📊 Found {len(fvg_zones)} valid FVG zones (untested):")
            for i, fvg in enumerate(fvg_zones, 1):
                fvg_type = fvg["fvg_type"]
                gap_size = fvg["gap_size"]
                candle_idx = fvg["fvg_candle_idx"]
                gap_top = fvg["gap_top"]
                gap_bottom = fvg["gap_bottom"]
                zone_type = fvg["zone_type"]

                print(f"\n  ✅ FVG #{i}: {fvg_type.upper()}")
                print(f"     Candle Index: {candle_idx}")
                print(
                    f"     Gap Size: {gap_size:.6f} (threshold: {min_gap_threshold:.6f})"
                )
                print(f"     Gap Range: [{gap_bottom:.6f}, {gap_top:.6f}]")
                print(f"     Zone Type: {zone_type}")
                print("     Status: UNTESTED (valid for entry)")
        else:
            print("\n  📊 No valid FVG zones found")
            print("     Either no gaps >= threshold, or all gaps have been tested")

        return fvg_zones

    def _find_poi_zones_for_ranged(
        self, df: pd.DataFrame, symbol: str, swing_highs: list, swing_lows: list
    ) -> list | None:
        """Create POI zones from swing candle ranges for ranged markets."""
        print("   Creating POI zones from swing candle ranges for ranged market...")

        # Use shared utility function for consistent POI zone creation
        # For ranged markets, use wick-based zones (tighter precision)
        # Configurable number of resistance and support zones
        poi_zones = create_poi_zones_from_swings(
            df,
            swing_highs,
            swing_lows,
            max_resistance_zones=self.ranged_max_resistance_zones,
            max_support_zones=self.ranged_max_support_zones,
            direction="ranged",
        )

        # Print results for validation
        for i, zone in enumerate(poi_zones, 1):
            zone_type = zone["zone_type"]
            swing_price = zone["swing_price"]
            zone_low = zone["zone_low"]
            zone_high = zone["zone_high"]
            swing_idx = zone["swing_idx"]

            print(
                f"    ✅ {zone_type.title()} POI #{i}: Candle {swing_idx} range "
                f"[{zone_low:.6f}, {zone_high:.6f}] (swing {zone_type}: {swing_price:.6f})"
            )

        if poi_zones:
            print(f"   🎯 Created {len(poi_zones)} POI zones from swing candle ranges")
            return poi_zones
        else:
            print("   ⚠️ No swing levels found for POI zone creation")
            return None

    def _find_impulse_origin_candle_from_filtered(
        self,
        df: pd.DataFrame,
        direction: str,
        symbol: str,
        swing_highs: list,
        swing_lows: list,
    ) -> list | None:
        """Find POI zones using pre-filtered swings from Service A."""
        if len(df) < 10:  # Need enough candles for BOS detection
            return None

        try:
            poi_zones = []

            if direction == "bullish":
                # Find ALL bullish BOS events: candles that closed above ANY swing high
                print(
                    "🔍 Finding ALL bullish BOS events (candles closing above ANY swing high)..."
                )
                for swing_num, (swing_idx, swing_high_price) in enumerate(swing_highs):
                    print(
                        f"  Checking swing high #{swing_num + 1} at {swing_high_price:.6f}..."
                    )

                    # Look for candles that broke above this swing high
                    for i in range(
                        swing_idx + 1, len(df)
                    ):  # Start from candle after swing high
                        candle = df.iloc[i]
                        candle_close = candle["close"]

                        # Check if this candle broke above the swing high
                        if (
                            candle_close > swing_high_price
                            and candle["close"] > candle["open"]
                        ):
                            # Found BOS! The previous candle becomes POI
                            if i > 0:  # Make sure there's a previous candle
                                poi_candle = df.iloc[i - 1]  # Candle before BOS
                                poi_zones.append(
                                    {
                                        "bos_candle_idx": i,
                                        "swing_high_idx": swing_idx,
                                        "swing_high_price": swing_high_price,
                                        "bos_price": candle_close,
                                        "poi_candle": poi_candle,
                                        "zone_type": "support",
                                    }
                                )
                                print(
                                    f"    ✅ BOS #{len(poi_zones)}: Candle {i} broke above swing high #{swing_num + 1}"
                                )
                                print(f"       BOS Level: {swing_high_price:.6f}")
                                print(f"       BOS Close: {candle_close:.6f}")
                                print(
                                    f"       POI Candle: O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}"
                                )
                            break  # Found BOS for this swing high, move to next

            elif direction == "bearish":
                # Find ALL bearish BOS events: candles that closed below ANY swing low
                print(
                    "🔍 Finding ALL bearish BOS events (candles closing below ANY swing low)..."
                )
                for swing_num, (swing_idx, swing_low_price) in enumerate(swing_lows):
                    print(
                        f"  Checking swing low #{swing_num + 1} at {swing_low_price:.6f}..."
                    )

                    # Look for candles that broke below this swing low
                    for i in range(
                        swing_idx + 1, len(df)
                    ):  # Start from candle after swing low
                        candle = df.iloc[i]
                        candle_close = candle["close"]

                        # Check if this candle broke below the swing low
                        if (
                            candle_close < swing_low_price
                            and candle["close"] < candle["open"]
                        ):
                            # Found BOS! The previous candle becomes POI
                            if i > 0:  # Make sure there's a previous candle
                                poi_candle = df.iloc[i - 1]  # Candle before BOS
                                poi_zones.append(
                                    {
                                        "bos_candle_idx": i,
                                        "swing_low_idx": swing_idx,
                                        "swing_low_price": swing_low_price,
                                        "bos_price": candle_close,
                                        "poi_candle": poi_candle,
                                        "zone_type": "resistance",
                                    }
                                )
                                print(
                                    f"    ✅ BOS #{len(poi_zones)}: Candle {i} broke below swing low #{swing_num + 1}"
                                )
                                print(f"       BOS Level: {swing_low_price:.6f}")
                                print(f"       BOS Close: {candle_close:.6f}")
                                print(
                                    f"       POI Candle: O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}"
                                )
                            break  # Found BOS for this swing low, move to next

            # Now find Fair Value Gap (FVG) events
            fvg_zones = self._find_fair_value_gaps(df, direction, symbol)

            # Filter FVG zones based on market direction
            relevant_fvg_zones = []
            if fvg_zones:
                for fvg_zone in fvg_zones:
                    # In bullish markets, only include support zones (bullish FVGs)
                    # In bearish markets, only include resistance zones (bearish FVGs)
                    if direction == "bullish" and fvg_zone["zone_type"] == "support":
                        relevant_fvg_zones.append(fvg_zone)
                    elif (
                        direction == "bearish" and fvg_zone["zone_type"] == "resistance"
                    ):
                        relevant_fvg_zones.append(fvg_zone)

            # Combine BOS-based POI zones and filtered FVG-based POI zones
            all_poi_zones = poi_zones + relevant_fvg_zones

            if not all_poi_zones:
                print(f"❌ No relevant POI zones found for {direction} direction")
                return None

            print(
                f"🎯 Found {len(poi_zones)} BOS-based + {len(relevant_fvg_zones)} relevant FVG-based = {len(all_poi_zones)} total POI zones"
            )
            return all_poi_zones

        except Exception as e:
            print(f"Error finding POI zones: {e}")
            return None

    def _find_impulse_origin_candle(
        self, df: pd.DataFrame, direction: str
    ) -> pd.Series | None:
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
            swing_highs, swing_lows = self._find_swing_points(df, direction)

            if not swing_highs or not swing_lows:
                print("❌ No swing points found")
                return None

            print(
                f"📊 Found {len(swing_highs)} swing highs, {len(swing_lows)} swing lows"
            )

            # Print all raw swing levels before filtering
            print("\n📈 ALL RAW SWING HIGHS (before ATR filtering):")
            for i, (idx, price) in enumerate(swing_highs):
                print(f"  High #{i + 1}: {price:.6f} at candle index {idx}")

            print("\n📉 ALL RAW SWING LOWS (before ATR filtering):")
            for i, (idx, price) in enumerate(swing_lows):
                print(f"  Low #{i + 1}: {price:.6f} at candle index {idx}")

            print()

            # Find ALL valid Break of Structure events and their POI zones
            poi_zones = []

            if direction == "bullish":
                print(
                    "🔍 Finding ALL bullish BOS events (candles closing above ANY swing high)..."
                )

                # Check each swing high for potential BOS
                for swing_num, (swing_idx, swing_high_price) in enumerate(swing_highs):
                    print(
                        f"  Checking swing high #{swing_num + 1} at {swing_high_price:.6f}..."
                    )

                    # Look for candles that broke above this swing high
                    for i in range(
                        swing_idx + 1, len(df)
                    ):  # Start from candle after swing high
                        candle = df.iloc[i]
                        candle_close = candle["close"]

                        # Check if this candle broke above the swing high
                        # AND is a bullish candle (close > open)
                        if (
                            candle_close > swing_high_price
                            and candle["close"] > candle["open"]
                        ):
                            # Found BOS! Get the previous candle as POI
                            if i > 0:  # Make sure there's a previous candle
                                poi_candle = df.iloc[i - 1]

                                print(
                                    f"    ✅ BOS #{len(poi_zones) + 1}: Candle {i} broke above swing high #{swing_num + 1}"
                                )
                                print(f"       BOS Level: {swing_high_price:.6f}")
                                print(f"       BOS Close: {candle_close:.6f}")
                                print(
                                    f"       POI Candle: O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}"
                                )

                                poi_zones.append(
                                    {
                                        "bos_candle_idx": i,
                                        "swing_high_idx": swing_idx,
                                        "swing_high_price": swing_high_price,
                                        "bos_price": candle_close,
                                        "poi_candle": poi_candle,
                                        "zone_type": "support"
                                        if direction == "bullish"
                                        else "resistance",
                                    }
                                )
                            break  # Found BOS for this swing high, move to next

            elif direction == "bearish":
                print(
                    "🔍 Finding ALL bearish BOS events (candles closing below ANY swing low)..."
                )

                # Check each swing low for potential BOS
                for swing_num, (swing_idx, swing_low_price) in enumerate(swing_lows):
                    print(
                        f"  Checking swing low #{swing_num + 1} at {swing_low_price:.6f}..."
                    )

                    # Look for candles that broke below this swing low
                    for i in range(
                        swing_idx + 1, len(df)
                    ):  # Start from candle after swing low
                        candle = df.iloc[i]
                        candle_close = candle["close"]

                        # Check if this candle broke below the swing low
                        # AND is a bearish candle (close < open)
                        if (
                            candle_close < swing_low_price
                            and candle["close"] < candle["open"]
                        ):
                            # Found BOS! Get the previous candle as POI
                            if i > 0:  # Make sure there's a previous candle
                                poi_candle = df.iloc[i - 1]

                                print(
                                    f"    ✅ BOS #{len(poi_zones) + 1}: Candle {i} broke below swing low #{swing_num + 1}"
                                )
                                print(f"       BOS Level: {swing_low_price:.6f}")
                                print(f"       BOS Close: {candle_close:.6f}")
                                print(
                                    f"       POI Candle: O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}"
                                )

                                poi_zones.append(
                                    {
                                        "bos_candle_idx": i,
                                        "swing_low_idx": swing_idx,
                                        "swing_low_price": swing_low_price,
                                        "bos_price": candle_close,
                                        "poi_candle": poi_candle,
                                        "zone_type": "resistance"
                                        if direction == "bearish"
                                        else "support",
                                    }
                                )
                            break  # Found BOS for this swing low, move to next

            if not poi_zones:
                print("❌ No Break of Structure events found")
                return None

            print(f"\n🎯 Found {len(poi_zones)} POI zones:")
            for i, zone in enumerate(poi_zones, 1):
                poi_candle = zone["poi_candle"]
                print(
                    f"  Zone #{i}: {zone['zone_type'].upper()} - POI range [{poi_candle['low']:.6f}, {poi_candle['high']:.6f}]"
                )

            # Return the most recent POI zone (last one found)
            # In a real system, you might want to return all zones or prioritize based on recency/strength
            most_recent_zone = poi_zones[-1]  # Last BOS found (most recent)
            poi_candle = most_recent_zone["poi_candle"]

            print(
                f"🎯 Using most recent POI zone: {most_recent_zone['zone_type'].upper()} - [{poi_candle['low']:.6f}, {poi_candle['high']:.6f}]"
            )
            return poi_zones  # Return the full list of zones  # pyright: ignore[reportReturnType]

        except Exception as e:
            print(f"❌ Error finding BOS-based POI: {e}")
            return None

    def _find_liquidation_zone_static(
        self,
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
            # Find ALL impulse origin candles (all POI zones)
            print(
                "   [DEBUG] Calling _find_impulse_origin_candle for service simulation..."
            )
            all_poi_zones = self._find_impulse_origin_candle(df, direction)
            print(f"   [DEBUG] Got result: {type(all_poi_zones)}")

            if all_poi_zones is None:
                print("   [DEBUG] all_poi_zones is None")
                return None
            elif hasattr(all_poi_zones, "__len__") and len(all_poi_zones) == 0:
                print("   [DEBUG] all_poi_zones is empty list")
                return None
            elif not all_poi_zones:  # pyright: ignore[reportGeneralTypeIssues]
                print("   [DEBUG] all_poi_zones evaluates to False")
                return None

            # Use the most recent POI zone for the final zone calculation
            # But show all zones found
            print("\n📊 All POI Zones Found:")
            for i, zone in enumerate(all_poi_zones, 1):
                poi_candle = zone["poi_candle"]
                print(
                    f"  Zone #{i}: {zone['zone_type'].upper()} [{poi_candle['low']:.6f}, {poi_candle['high']:.6f}]"
                )

            origin_candle = all_poi_zones[-1]["poi_candle"]  # Most recent

            # POI (Point of Interest) is the origin candle's high/low range
            poi_low = origin_candle["low"]
            poi_high = origin_candle["high"]

            if direction == "bullish":
                zone_type = "support"  # Bullish markets create support zones
                print(
                    f"   Impulse Origin Candle (Bullish): O={origin_candle['open']:.6f} H={origin_candle['high']:.6f} L={origin_candle['low']:.6f} C={origin_candle['close']:.6f}"
                )
            else:  # bearish
                zone_type = "resistance"  # Bearish markets create resistance zones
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

            # Apply configured zone tolerance (0.0 disables expansion)
            tolerance = float(self.zone_tolerance)
            poi_low = poi_low * (1 - tolerance)
            poi_high = poi_high * (1 + tolerance)

            print(
                f"   Raw POI (Full Candle Range): [{candle_low:.6f}, {candle_high:.6f}]"
            )
            print(f"   With Tolerance: [{poi_low:.6f}, {poi_high:.6f}]")

            # Validate zone makes sense
            if poi_high <= poi_low:
                return None

            zone_size_percent = (
                (poi_high - poi_low) / ((poi_high + poi_low) / 2)
            ) * 100

            return {
                "low": float(poi_low),
                "high": float(poi_high),
                "type": zone_type,
                "size_percent": round(zone_size_percent, 4),  # pyright: ignore[reportCallIssue, reportArgumentType]
                "direction": direction,
                "confidence": 0.95,  # Very high confidence for impulse origin
                "candles_analyzed": len(df),
                "last_price": float(df.iloc[-1]["close"]),
                "origin_candle": {
                    "timestamp": str(origin_candle.name)  # pyright: ignore[reportAttributeAccessIssue]
                    if hasattr(origin_candle.name, "isoformat")  # pyright: ignore[reportAttributeAccessIssue]
                    else str(origin_candle.name),  # pyright: ignore[reportAttributeAccessIssue]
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

    def _find_liquidation_zone_static_from_filtered(
        self,
        df: pd.DataFrame,
        direction: str,
        symbol: str,
        swing_highs: list,
        swing_lows: list,
        min_zone_percent: float = 0.001,
        max_zone_percent: float = 0.05,
    ) -> dict | None:
        """Static version using pre-filtered swings from Service A."""
        if len(df) < 10:  # Need enough candles for BOS detection
            return None

        try:
            # Find POI zones using pre-filtered swings
            print(
                "   [DEBUG] Calling _find_impulse_origin_candle_from_filtered for service simulation..."
            )
            all_poi_zones = self._find_impulse_origin_candle_from_filtered(
                df, direction, symbol, swing_highs, swing_lows
            )
            print(f"   [DEBUG] Got result: {type(all_poi_zones)}")

            if all_poi_zones is None:
                print("   [DEBUG] all_poi_zones is None")
                return None
            elif hasattr(all_poi_zones, "__len__") and len(all_poi_zones) == 0:
                print("   [DEBUG] all_poi_zones is empty list")
                return None
            elif not all_poi_zones:
                print("   [DEBUG] all_poi_zones evaluates to False")
                return None

            # Developing candle (-1) already excluded via closed_df; all zones from closed data are used
            print("\n📊 All POI Zones Found:")
            for i, zone in enumerate(all_poi_zones, 1):
                low_val = zone.get("gap_bottom", zone["poi_candle"]["low"])
                high_val = zone.get("gap_top", zone["poi_candle"]["high"])
                print(
                    f"  Zone #{i}: {zone['zone_type'].upper()} [{low_val:.6f}, {high_val:.6f}]"
                )

            last_zone = all_poi_zones[-1]
            origin_candle = last_zone["poi_candle"]  # Most recent

            # Zone bounds: for FVG use gap (fair value) only; for BOS use full candle range
            if "gap_bottom" in last_zone and "gap_top" in last_zone:
                poi_low = float(last_zone["gap_bottom"])
                poi_high = float(last_zone["gap_top"])
            else:
                poi_low = origin_candle["low"]
                poi_high = origin_candle["high"]

            if direction == "bullish":
                zone_type = "support"  # Bullish markets create support zones
                print(
                    f"   Impulse Origin Candle (Bullish): O={origin_candle['open']:.6f} H={origin_candle['high']:.6f} L={origin_candle['low']:.6f} C={origin_candle['close']:.6f}"
                )
            else:  # bearish
                zone_type = "resistance"  # Bearish markets create resistance zones
                print(
                    f"   Impulse Origin Candle (Bearish): O={origin_candle['open']:.6f} H={origin_candle['high']:.6f} L={origin_candle['low']:.6f} C={origin_candle['close']:.6f}"
                )

            # Zone is gap (fair value) for FVG, full candle range for BOS
            if "gap_bottom" in last_zone and "gap_top" in last_zone:
                print("   Zone: Fair Value Gap (gap range only)")
                print(f"     🎯 GAP RANGE: [{poi_low:.6f} → {poi_high:.6f}]")
            else:
                candle_high = origin_candle["high"]
                candle_low = origin_candle["low"]
                candle_open = origin_candle["open"]
                candle_close = origin_candle["close"]
                print("   Candle Components (BOS zone = full candle range):")
                print(f"     🏔️  High (top wick): {candle_high:.6f}")
                print(f"     🏔️  Low (bottom wick): {candle_low:.6f}")
                print(f"     📦 Open: {candle_open:.6f}")
                print(f"     📦 Close: {candle_close:.6f}")
                print(
                    f"     🎯 FULL CANDLE RANGE: [{candle_low:.6f} → {candle_high:.6f}] (includes ALL wicks)"
                )

            # Apply configured zone tolerance (0.0 disables expansion)
            tolerance = float(self.zone_tolerance)
            raw_low, raw_high = poi_low, poi_high
            poi_low = poi_low * (1 - tolerance)
            poi_high = poi_high * (1 + tolerance)

            print(f"   Raw Zone: [{raw_low:.6f}, {raw_high:.6f}]")
            print(f"   With Tolerance: [{poi_low:.6f}, {poi_high:.6f}]")

            # Validate zone makes sense
            if poi_high <= poi_low:
                print(f"   [ERROR] Invalid zone: high ({poi_high}) <= low ({poi_low})")
                return None

            zone_size_percent = (
                (poi_high - poi_low) / ((poi_high + poi_low) / 2)
            ) * 100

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

    def _calculate_atr(self, df: pd.DataFrame, period: int = 14) -> float:
        """Calculate Average True Range (uses core module)."""
        return calculate_atr(df, period)

    def _find_swing_points(
        self, df: pd.DataFrame, direction: str = "bullish", lookback: int | None = None
    ) -> tuple:
        """Find swing highs and swing lows (uses core module)."""
        effective_lookback = (
            lookback if lookback is not None else self.swing_point_lookback
        )
        return find_swing_points(
            df,
            lookback=int(effective_lookback),
            filter_manipulation=self.manipulation_filter_enabled,
            manipulation_wick_threshold=self.manipulation_wick_threshold,
            manipulation_atr_multiplier=self.manipulation_atr_multiplier,
        )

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

    def _get_direction_key(self, symbol: str) -> str:
        """Generate Redis key for direction data (uses core module)."""
        return get_direction_key(symbol, self.key_prefix)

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
        precision = self.get_symbol_precision(symbol)
        format_str = f".{precision}f"

        # Find the impulse origin candle (last candle opposite to trend before impulse leg)
        print(f"📊 Analyzing {len(df)} candles for BOS-based POI detection...")
        origin_candle = self._find_impulse_origin_candle(df, direction)

        if origin_candle is None:
            print(f"   No impulse origin candle found for {direction} direction")
            return None

        # POI (Point of Interest) is the origin candle's high/low range
        poi_low = origin_candle["low"]
        poi_high = origin_candle["high"]

        if direction == "bullish":
            zone_type = "resistance"  # Bullish BOS creates resistance
            print("\n🎯 Bullish Direction - Impulse Origin (Liquidity Zone)")
            print(
                f"   Origin Candle: O={origin_candle['open']:{format_str}} H={origin_candle['high']:{format_str}} L={origin_candle['low']:{format_str}} C={origin_candle['close']:{format_str}}"
            )

        elif direction == "bearish":
            zone_type = "support"  # Bearish BOS creates support
            print("\n🎯 Bearish Direction - Impulse Origin (Liquidity Zone)")
            print(
                f"   Origin Candle: O={origin_candle['open']:{format_str}} H={origin_candle['high']:{format_str}} L={origin_candle['low']:{format_str}} C={origin_candle['close']:{format_str}}"
            )

        else:
            print("\n⚪ Ranged Direction - No liquidation zone")
            return None

        # Apply configured zone tolerance (0.0 disables expansion)
        tolerance = float(self.zone_tolerance)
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
            "size_percent": round(zone_size_percent, 4),  # type: ignore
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

        # Reset print flags for each symbol to ensure swing analysis is shown
        if hasattr(self._find_swing_points, "_printed_raw"):
            delattr(self._find_swing_points, "_printed_raw")
        if hasattr(self._find_swing_points, "_printed_filtered"):
            delattr(self._find_swing_points, "_printed_filtered")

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

            # For ranged markets, we now analyze swing levels as POI zones
            if direction == "ranged":
                print("🔄 Ranged direction - analyzing swing levels as POI zones")
                # Continue with analysis - swing levels become POI zones

            # Fetch candle data - use max candles from cascade for liquidation analysis
            print(
                f"\n📡 Fetching latest {self.timeframe} candle data for {symbol} ({self.max_candles} candles)..."
            )
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.max_candles,  # Use max candles from cascade for liquidation zone analysis
            )

            if df is None or len(df) == 0:
                print(f"❌ No candle data received for {symbol}")
                return

            # Exclude the latest (developing) candle; zones are built from closed candles only
            closed_df = df.iloc[:-1] if len(df) > 1 else df
            n_closed = len(closed_df)
            print(
                f"✅ Received {len(df)} candles (using {n_closed} closed for zone detection; latest developing excluded)"
            )

            # Get filtered swings from Service A
            filtered_highs_raw = direction_data.get("filtered_highs", [])
            filtered_lows_raw = direction_data.get("filtered_lows", [])

            # Convert back to (index, price) tuples
            swing_highs = [(h["index"], h["price"]) for h in filtered_highs_raw]
            swing_lows = [(low["index"], low["price"]) for low in filtered_lows_raw]

            print(
                f"📊 Using filtered swings from Service A: {len(swing_highs)} highs, {len(swing_lows)} lows"
            )

            # Display swing analysis with proper precision
            precision = self.get_symbol_precision(symbol)
            format_str = f"8.{precision}f"

            print(
                f"\n🎯 SWING ANALYSIS FROM SERVICE A ({len(swing_highs)} highs, {len(swing_lows)} lows)"
            )
            print("=" * 60)

            if swing_highs:
                print("📈 SWING HIGHS:")
                candle_hours = self._timeframe_to_hours(self.timeframe)
                for i, (idx, price) in enumerate(swing_highs):
                    age_hours = (len(df) - idx) * candle_hours
                    print(
                        f"  #{i + 1:2d}: {price:{format_str}}  (candle {idx:3d}, {age_hours:4.1f}h ago)"
                    )
            else:
                print("📈 SWING HIGHS: None found")

            if swing_lows:
                print("\n📉 SWING LOWS:")
                candle_hours = self._timeframe_to_hours(self.timeframe)
                for i, (idx, price) in enumerate(swing_lows):
                    age_hours = (len(df) - idx) * candle_hours
                    print(
                        f"  #{i + 1:2d}: {price:{format_str}}  (candle {idx:3d}, {age_hours:4.1f}h ago)"
                    )
            else:
                print("📉 SWING LOWS: None found")

            print("=" * 60)

            # Analysis differs for ranged vs trending markets
            if direction == "ranged":
                # For ranged markets, create POI zones from swing levels (closed candles only)
                manual_analysis = self._find_poi_zones_for_ranged(
                    closed_df, symbol, swing_highs, swing_lows
                )
                service_zone = None  # Service simulation not needed for ranged
            else:
                # For trending markets, find BOS events (closed candles only)
                manual_analysis = self._find_impulse_origin_candle_from_filtered(
                    closed_df, direction, symbol, swing_highs, swing_lows
                )
                # Service simulation (using filtered swings from Service A, closed candles only)
                service_zone = self._find_liquidation_zone_static_from_filtered(
                    closed_df, direction, symbol, swing_highs, swing_lows, 0.001, 0.05
                )
            # Compare results
            print("\n📊 Results:")
            if direction == "ranged":
                # For ranged markets, show the POI zones found
                if manual_analysis and len(manual_analysis) > 0:
                    print(
                        f"   ✅ Found {len(manual_analysis)} POI zones from swing candle ranges:"
                    )
                    for i, zone in enumerate(manual_analysis, 1):
                        precision = self.get_symbol_precision(symbol)
                        format_str = f".{precision}f"
                        zone_low = zone["zone_low"]
                        zone_high = zone["zone_high"]
                        swing_price = zone["swing_price"]
                        print(
                            f"     Zone #{i}: [{zone_low:{format_str}}, {zone_high:{format_str}}] ({zone['zone_type']} - swing: {swing_price:{format_str}})"
                        )
                    print("   🎯 Ranged market POI zones ready for BOS testing!")
                else:
                    print("   ⚠️ No POI zones found from swing levels")

            elif (
                manual_analysis is not None
                and len(manual_analysis) > 0
                and service_zone
            ):
                print(f"   Manual Analysis: Found {len(manual_analysis)} POI zones")
                for i, zone in enumerate(manual_analysis, 1):
                    zone_low = zone.get("gap_bottom", zone["poi_candle"]["low"])
                    zone_high = zone.get("gap_top", zone["poi_candle"]["high"])
                    precision = self.get_symbol_precision(symbol)
                    format_str = f".{precision}f"
                    print(
                        f"     Zone #{i}: [{zone_low:{format_str}}, {zone_high:{format_str}}] ({zone['zone_type']})"
                    )

                precision = self.get_symbol_precision(symbol)
                format_str = f".{precision}f"
                print(
                    f"   Service Zone: [{service_zone['low']:{format_str}}, {service_zone['high']:{format_str}}] ({service_zone['type']})"
                )

                # Check if the most recent manual zone matches service zone (use gap for FVG)
                if len(manual_analysis) > 0:
                    last_ma = manual_analysis[-1]
                    manual_recent_low = last_ma.get(
                        "gap_bottom", last_ma["poi_candle"]["low"]
                    )
                    manual_recent_high = last_ma.get(
                        "gap_top", last_ma["poi_candle"]["high"]
                    )
                    manual_mid = (manual_recent_low + manual_recent_high) / 2
                    service_mid = (service_zone["low"] + service_zone["high"]) / 2
                    diff_percent = abs(service_mid - manual_mid) / manual_mid * 100

                    if diff_percent < 1.0:
                        print("✅ Most recent zones match (within 1%)!")
                    else:
                        print(f"⚠️  Zones differ by {diff_percent:.2f}%")
            elif manual_analysis and not service_zone:
                print(
                    f"❌ Service found no zone, manual found {len(manual_analysis)} zones"
                )
            elif not manual_analysis and service_zone:
                print("❌ Manual found no zones, service found zone")
            else:
                print("⚪ Both found no zones")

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
    parser.add_argument(
        "--timeframe",
        "-t",
        default=None,
        help="Timeframe for candle data (e.g., 1m, 5m, 15m, 30m, 1h, 4h, 1d). If not provided, uses config.redis.analysis_timeframe",
    )

    args = parser.parse_args()

    try:
        validator = LiquidationValidator(args.config, args.timeframe)
        await validator.run_validation(args.symbol, args.test_redis)
    except Exception as e:
        print(f"❌ Validation failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
