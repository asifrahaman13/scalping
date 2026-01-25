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

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

# Import after path setup (required for dynamic imports)
from bot.exchange.coindcx_api import CoinDCXAPI

# Load environment variables
load_dotenv()



class LiquidationValidator:
        """Validator for Step 2: Liquidation Zone Identification"""

        def __init__(self, config_path: str = "config.yaml", timeframe: str = "30m"):
            """Initialize the validator."""
            self.config_path = config_path
            self.timeframe = timeframe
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


        def _find_fair_value_gaps(self, df: pd.DataFrame, direction: str, symbol: str) -> list | None:
            """Find Fair Value Gap (FVG) events that create POI zones."""
            if len(df) < 3:  # Need at least 3 candles for FVG detection
                return None

            try:
                fvg_zones = []
                print(f"🔍 Finding {direction} FVG events (fair value gaps)...")

                if direction == "bullish":
                    # Find bullish FVG: 3-candle structure where C1.low > C3.high (gap between C3 and C1)
                    bullish_candle_count = 0
                    positive_gaps_found = 0
                    for i in range(2, len(df)):  # Start from third candle (need C1, C2, C3)
                        c3 = df.iloc[i]  # Current candle
                        c1 = df.iloc[i - 2]  # Previous candle

                        # Check if C3 is a bullish candle
                        if c3["close"] <= c3["open"]:
                            continue  # Not bullish
                        bullish_candle_count += 1

                        # Bullish FVG: C1.low > C3.high (gap exists)
                        gap_size = c1["low"] - c3["high"]

                        # FVG threshold: gap should be at least 0.05% of current price
                        current_price = c3["close"]
                        min_gap_threshold = current_price * 0.0005  # 0.05% of current price

                        # Debug: Show gap info for first few structures
                        if i <= 10:  # Show details for first 10 structures
                            print(
                                f"    Structure {i}: C1.Low={c1['low']:.6f}, "
                                f"C3.High={c3['high']:.6f}, Gap={gap_size:.6f}, "
                                f"Threshold={min_gap_threshold:.6f}"
                            )

                        # Also show any positive gaps (potential FVGs)
                        if gap_size > 0:
                            positive_gaps_found += 1
                            print(
                                f"    🔥 POTENTIAL BULLISH FVG: Structure ending at candle {i}, Gap={gap_size:.6f}"
                            )

                        if gap_size >= min_gap_threshold:
                            # Found bullish FVG - C3 becomes the POI candle
                            fvg_zones.append(
                                {
                                    "fvg_type": "bullish",
                                    "fvg_candle_idx": i,
                                    "gap_size": gap_size,
                                    "c1_low": c1["low"],
                                    "c3_high": c3["high"],
                                    "poi_candle": c3,  # The FVG candle (C3) becomes the POI
                                    "zone_type": "support",  # Bullish FVG creates support zones
                                }
                            )
                            print(
                                f"  ✅ Bullish FVG #{len(fvg_zones)}: Structure ending at candle {i}, Gap={gap_size:.6f}"
                            )
                            print(f"     C1 Low: {c1['low']:.6f}, C3 High: {c3['high']:.6f}")

                    print(
                        f"  📊 Scanned {bullish_candle_count} bullish 3-candle structures, "
                        f"found {positive_gaps_found} positive gaps, {len(fvg_zones)} valid FVGs"
                    )

                elif direction == "bearish":
                    # Find bearish FVG: 3-candle structure where C1.high < C3.low (gap between C1 and C3)
                    bearish_candle_count = 0
                    positive_gaps_found = 0
                    for i in range(2, len(df)):  # Start from third candle (need C1, C2, C3)
                        c3 = df.iloc[i]  # Current candle
                        c1 = df.iloc[i - 2]  # Previous candle

                        # Check if C3 is a bearish candle
                        if c3["close"] >= c3["open"]:
                            continue  # Not bearish
                        bearish_candle_count += 1

                        # Bearish FVG: C1.high < C3.low (gap exists)
                        gap_size = c3["low"] - c1["high"]

                        # FVG threshold: gap should be at least 0.05% of current price
                        current_price = c3["close"]
                        min_gap_threshold = current_price * 0.0005  # 0.05% of current price

                        # Debug: Show gap info for first few structures
                        if i <= 10:  # Show details for first 10 structures
                            print(
                                f"    Structure {i}: C1.High={c1['high']:.6f}, "
                                f"C3.Low={c3['low']:.6f}, Gap={gap_size:.6f}, "
                                f"Threshold={min_gap_threshold:.6f}"
                            )

                        # Also show any positive gaps (potential FVGs)
                        if gap_size > 0:
                            positive_gaps_found += 1
                            print(
                                f"    🔥 POTENTIAL BEARISH FVG: Structure ending at candle {i}, Gap={gap_size:.6f}"
                            )

                        if gap_size >= min_gap_threshold:
                            # Found bearish FVG - C3 becomes the POI candle
                            fvg_zones.append(
                                {
                                    "fvg_type": "bearish",
                                    "fvg_candle_idx": i,
                                    "gap_size": gap_size,
                                    "c1_high": c1["high"],
                                    "c3_low": c3["low"],
                                    "poi_candle": c3,  # The FVG candle (C3) becomes the POI
                                    "zone_type": "resistance",  # Bearish FVG creates resistance zones
                                }
                            )
                            print(
                                f"  ✅ Bearish FVG #{len(fvg_zones)}: Structure ending at candle {i}, Gap={gap_size:.6f}"
                            )
                            print(f"     C1 High: {c1['high']:.6f}, C3 Low: {c3['low']:.6f}")

                    print(
                        f"  📊 Scanned {bearish_candle_count} bearish 3-candle structures, found {positive_gaps_found} positive gaps, {len(fvg_zones)} valid FVGs"
                    )

                return fvg_zones if fvg_zones else None

            except Exception as e:
                print(f"Error finding FVG: {e}")
                return None


        def _find_poi_zones_for_ranged(
                self, df: pd.DataFrame, symbol: str, swing_highs: list, swing_lows: list
            ) -> list | None:
            """Create POI zones from swing candle ranges for ranged markets."""
            print("   Creating POI zones from swing candle ranges for ranged market...")

            poi_zones = []

            # Select only top 2 swing highs (highest prices) for resistance zones
            if swing_highs:
                # Sort swing highs by price descending (highest first)
                sorted_highs = sorted(swing_highs, key=lambda x: x[1], reverse=True)
                top_highs = sorted_highs[:2]  # Take top 2

                for swing_num, (swing_idx, swing_high_price) in enumerate(top_highs):
                    swing_candle = df.iloc[swing_idx]  # The candle where swing high was formed
                    # Use the full candle range (low to high) as POI zone
                    zone_low = float(swing_candle["low"])
                    zone_high = float(swing_candle["high"])

                    poi_zones.append(
                        {
                            "swing_idx": swing_idx,
                            "swing_price": swing_high_price,
                            "poi_candle": swing_candle,
                            "zone_type": "resistance",
                            "zone_low": zone_low,
                            "zone_high": zone_high,
                        }
                    )
                    print(
                        f"    ✅ Resistance POI #{len(poi_zones)}: Candle {swing_idx} range "
                        f"[{zone_low:.6f}, {zone_high:.6f}] (swing high: {swing_high_price:.6f})"
                    )

            # Select only bottom 2 swing lows (lowest prices) for support zones
            if swing_lows:
                # Sort swing lows by price ascending (lowest first)
                sorted_lows = sorted(swing_lows, key=lambda x: x[1])
                bottom_lows = sorted_lows[:2]  # Take bottom 2

                for swing_num, (swing_idx, swing_low_price) in enumerate(bottom_lows):
                    swing_candle = df.iloc[swing_idx]  # The candle where swing low was formed
                    # Use the full candle range (low to high) as POI zone
                    zone_low = float(swing_candle["low"])
                    zone_high = float(swing_candle["high"])

                    poi_zones.append(
                        {
                            "swing_idx": swing_idx,
                            "swing_price": swing_low_price,
                            "poi_candle": swing_candle,
                            "zone_type": "support",
                            "zone_low": zone_low,
                            "zone_high": zone_high,
                        }
                    )
                    print(
                        f"    ✅ Support POI #{len(poi_zones)}: Candle {swing_idx} range "
                        f"[{zone_low:.6f}, {zone_high:.6f}] (swing low: {swing_low_price:.6f})"
                    )

            if poi_zones:
                print(f"   🎯 Created {len(poi_zones)} POI zones from swing candle ranges")
                return poi_zones
            else:
                print("   ⚠️ No swing levels found for POI zone creation")
                return None


        def _find_impulse_origin_candle_from_filtered(
                self, df: pd.DataFrame, direction: str, symbol: str, swing_highs: list, swing_lows: list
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
                        elif direction == "bearish" and fvg_zone["zone_type"] == "resistance":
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


        def _find_impulse_origin_candle(self, df: pd.DataFrame, direction: str) -> pd.Series | None:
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
                swing_highs, swing_lows = self._find_swing_points(df, direction, lookback=3)

                if not swing_highs or not swing_lows:
                    print("❌ No swing points found")
                    return None

                print(f"📊 Found {len(swing_highs)} swing highs, {len(swing_lows)} swing lows")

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
                return poi_zones  # Return the full list of zones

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
                elif not all_poi_zones:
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

                # Apply ±0.2% tolerance as specified
                tolerance = 0.002  # 0.2%
                poi_low = poi_low * (1 - tolerance)
                poi_high = poi_high * (1 + tolerance)

                print(f"   Raw POI (Full Candle Range): [{candle_low:.6f}, {candle_high:.6f}]")
                print(f"   With Tolerance: [{poi_low:.6f}, {poi_high:.6f}]")

                # Validate zone makes sense
                if poi_high <= poi_low:
                    print(f"   [ERROR] Invalid zone: high ({poi_high}) <= low ({poi_low})")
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


        def _calculate_atr(self, df: pd.DataFrame, period: int = 14) -> float:
                """Calculate Average True Range for swing filtering."""
                if len(df) < period + 1:
                    # Fallback: use average of high-low ranges
                    ranges = []
                    for i in range(min(len(df), period)):
                        high_low_range = df.iloc[i]["high"] - df.iloc[i]["low"]
                        ranges.append(high_low_range)
                    return sum(ranges) / len(ranges) if ranges else 0.01

                # Calculate True Range
                tr_values = []
                for i in range(1, len(df)):
                    current_high = df.iloc[i]["high"]
                    current_low = df.iloc[i]["low"]
                    prev_close = df.iloc[i - 1]["close"]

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

        def _find_swing_points(
            self, df: pd.DataFrame, direction: str = "bullish", lookback: int = 3
        ) -> tuple:
            """Find swing highs and swing lows in the dataframe."""
            # Placeholder implementation
            return [], []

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
            """Generate Redis key for direction data."""
            return f"{self.key_prefix}:direction:{symbol}"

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
                    "size_percent": round(zone_size_percent, 4), # type: ignore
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

                    # Fetch candle data - use configured number of candles for liquidation analysis
                    validation_candles = self.config["redis"]["validation_candles"]
                    print(f"\n📡 Fetching latest {self.timeframe} candle data for {symbol} ({validation_candles} candles)...")
                    df = await self.api.get_klines(
                        pair=symbol,
                        interval=self.timeframe,
                        limit=validation_candles,  # Use configured number of candles for liquidation zone analysis
                    )

                    if df is None or len(df) == 0:
                        print(f"❌ No candle data received for {symbol}")
                        return

                    print(f"✅ Received {len(df)} candles")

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
                        for i, (idx, price) in enumerate(swing_highs):
                            age_hours = (len(df) - idx) * 0.5  # 30min candles = 0.5 hours each
                            print(
                                f"  #{i + 1:2d}: {price:{format_str}}  (candle {idx:3d}, {age_hours:4.1f}h ago)"
                            )
                    else:
                        print("📈 SWING HIGHS: None found")

                    if swing_lows:
                        print("\n📉 SWING LOWS:")
                        for i, (idx, price) in enumerate(swing_lows):
                            age_hours = (len(df) - idx) * 0.5  # 30min candles = 0.5 hours each
                            print(
                                f"  #{i + 1:2d}: {price:{format_str}}  (candle {idx:3d}, {age_hours:4.1f}h ago)"
                            )
                    else:
                        print("📉 SWING LOWS: None found")

                    print("=" * 60)

                    # Analysis differs for ranged vs trending markets
                    if direction == "ranged":
                        # For ranged markets, create POI zones from swing levels
                        manual_analysis = self._find_poi_zones_for_ranged(df, symbol, swing_highs, swing_lows)
                        service_zone = None  # Service simulation not needed for ranged
                    else:
                        # For trending markets, find BOS events
                        manual_analysis = self._find_impulse_origin_candle_from_filtered(
                            df, direction, symbol, swing_highs, swing_lows
                        )
                        # Service simulation (using filtered swings from Service A)
                        service_zone = self._find_liquidation_zone_static_from_filtered(
                            df, direction, symbol, swing_highs, swing_lows, 0.001, 0.05
                        )

                    # Compare results
                    print("\n📊 Results:")
                    if direction == "ranged":
                        # For ranged markets, show the POI zones found
                        if manual_analysis and len(manual_analysis) > 0:
                            print(f"   ✅ Found {len(manual_analysis)} POI zones from swing candle ranges:")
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
                            poi_candle = zone["poi_candle"]
                            precision = self.get_symbol_precision(symbol)
                            format_str = f".{precision}f"
                            print(
                                f"     Zone #{i}: [{poi_candle['low']:{format_str}}, {poi_candle['high']:{format_str}}] ({zone['zone_type']})"
                            )

                        precision = self.get_symbol_precision(symbol)
                        format_str = f".{precision}f"
                        print(
                            f"   Service Zone: [{service_zone['low']:{format_str}}, {service_zone['high']:{format_str}}] ({service_zone['type']})"
                        )

                        # Check if the most recent manual zone matches service zone
                        if len(manual_analysis) > 0:
                            manual_recent = manual_analysis[-1]["poi_candle"]
                            manual_mid = (manual_recent["low"] + manual_recent["high"]) / 2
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
        default="30m",
        help="Timeframe for candle data (e.g., 1m, 5m, 15m, 30m, 1h, 4h, 1d)",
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
