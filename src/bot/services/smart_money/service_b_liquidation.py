"""
Service B: Liquidation Zone Service
Smart Money Concept - Step 2

Identifies liquidation zones and areas of interest based on direction from Service A.
Reads direction data from Redis and finds price ranges where smart money might place orders.

POI (Point of Interest) zones are identified from:
1. Break of Structure (BOS) events - candle before BOS becomes POI
2. Fair Value Gap (FVG) events - FVG candles themselves become POI

For bullish direction: Finds ONLY support levels (bullish BOS + bullish FVG candles)
For bearish direction: Finds ONLY resistance levels (bearish BOS + bearish FVG candles)

This service continuously monitors direction data and publishes liquidation zone data to Redis.
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional
import pandas as pd
import redis.asyncio as redis
import yaml
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables from project root .env file
# When running from src/, project root is two levels up from the script
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

# Import after path setup
from bot.core.logger import setup_logger  # noqa: E402
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402


class LiquidationService:
    """
    Service B: Liquidation Zone Identification

    Analyzes recent price action to identify liquidation zones based on market direction:
    - Bullish direction: Finds support levels (potential bounce zones)
    - Bearish direction: Finds resistance levels (potential rejection zones)
    - Ranged direction: Skips analysis (no clear directional bias)
    """

    def __init__(self, config_path: str = "../config.yaml"):
        """Initialize the Liquidation Service."""
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        log_config = self.config.get("logging", {})
        self.logger = setup_logger(
            name="service_b_liquidation",
            log_level=log_config.get("level", "INFO"),
            log_file="logs/service_b_liquidation.log",
        )

        # Redis configuration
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
        self.liquidation_ttl = redis_config.get("liquidation_ttl", 300)  # 5 minutes
        self.analysis_interval_seconds = redis_config.get(
            "analysis_interval_seconds", 600
        )  # Same as Service A

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", ["BTCUSDT"])
        self.timeframe = "30m"  # 30-minute candles for liquidation analysis

        # Liquidation zone parameters
        self.lookback_candles = 20  # Candles to analyze for liquidation zones
        self.min_zone_size_percent = 0.001  # Minimum zone size (0.1%)
        self.max_zone_size_percent = 0.05  # Maximum zone size (5%)

        # API setup (for data fetching)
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

        self.logger.info("🚀 Liquidation Service (Service B) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.liquidation_ttl}s")
        self.logger.info("   Analysis: 70 candles (latest)")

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

    def _get_liquidation_key(self, symbol: str) -> str:
        """Generate Redis key for liquidation zone data."""
        return f"{self.key_prefix}:liquidation:{symbol}"

    async def _get_direction_data(self, symbol: str) -> Optional[dict]:
        """Get direction data from Redis (Service A output)."""
        try:
            key = self._get_direction_key(symbol)
            data = await self.redis_client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            self.logger.error(f"[{symbol}] Error getting direction data: {e}")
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
        """Find raw swing highs and swing lows in the dataframe.
        Note: Filtering is now done by Service A and passed via Redis."""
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

    def _find_impulse_origin_candle(
        self, df: pd.DataFrame, direction: str, symbol: str, direction_data: dict
    ) -> list | None:
        """Find ALL POI zones from Break of Structure events AND Fair Value Gaps.

        Algorithm:
        1. Find swing highs and swing lows across available candles
        2. Find ALL Break of Structure (BOS) events in the given direction:
           - Bullish BOS: Candle that closes above a swing high → Support zones
           - Bearish BOS: Candle that closes below a swing low → Resistance zones
        3. For each BOS, the candle immediately before becomes a POI
        4. Find ALL Fair Value Gap (FVG) events matching the direction:
           - Bullish market: Only bullish FVGs → Support zones
           - Bearish market: Only bearish FVGs → Resistance zones
        5. FVG candles themselves become POI zones
        6. Return filtered list of relevant POI zones for the direction

        Args:
            df: DataFrame with OHLCV data
            direction: "bullish" or "bearish"
            symbol: Trading symbol for logging

        Returns:
            List of POI zone dicts or None if none found
        """
        if len(df) < 10:  # Need enough candles for swing detection and BOS
            return None

        try:
            # Set symbol attribute on dataframe for logging
            df.attrs["symbol"] = symbol

            # Get filtered swings from direction data (passed as parameter)
            filtered_highs_raw = direction_data.get("filtered_highs", [])
            filtered_lows_raw = direction_data.get("filtered_lows", [])

            # Convert back to (index, price) tuples
            swing_highs = [(h["index"], h["price"]) for h in filtered_highs_raw]
            swing_lows = [(low_item["index"], low_item["price"]) for low_item in filtered_lows_raw]

            if not swing_highs or not swing_lows:
                self.logger.debug(
                    f"[{symbol}] No filtered swings available from Service A"
                )
                return None

            poi_zones = []

            if direction == "bullish":
                # Find ALL bullish BOS events: candles that closed above ANY swing high
                self.logger.debug(
                    f"[{symbol}] Finding ALL bullish BOS events (candles closing above ANY swing high)..."
                )
                for swing_num, (swing_idx, swing_high_price) in enumerate(swing_highs):
                    self.logger.debug(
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
                                        "zone_type": "support"
                                        if direction == "bullish"
                                        else "resistance",
                                    }
                                )
                                self.logger.debug(
                                    f"    ✅ BOS #{len(poi_zones)}: Candle {i} broke above swing high #{swing_num + 1}"
                                )
                                self.logger.debug(
                                    f"       BOS Level: {swing_high_price:.6f}"
                                )
                                self.logger.debug(
                                    f"       BOS Close: {candle_close:.6f}"
                                )
                                self.logger.debug(
                                    f"       POI Candle: O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}"
                                )
                            break  # Found BOS for this swing high, move to next

            elif direction == "bearish":
                # Find ALL bearish BOS events: candles that closed below ANY swing low
                self.logger.debug(
                    f"[{symbol}] Finding ALL bearish BOS events (candles closing below ANY swing low)..."
                )
                for swing_num, (swing_idx, swing_low_price) in enumerate(swing_lows):
                    self.logger.debug(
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
                                        "zone_type": "resistance"
                                        if direction == "bearish"
                                        else "support",
                                    }
                                )
                                self.logger.debug(
                                    f"    ✅ BOS #{len(poi_zones)}: Candle {i} broke below swing low #{swing_num + 1}"
                                )
                                self.logger.debug(
                                    f"       BOS Level: {swing_low_price:.6f}"
                                )
                                self.logger.debug(
                                    f"       BOS Close: {candle_close:.6f}"
                                )
                                self.logger.debug(
                                    f"       POI Candle: O={poi_candle['open']:.4f} H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} C={poi_candle['close']:.4f}"
                                )
                            break  # Found BOS for this swing low, move to next

            # Now find Fair Value Gap (FVG) events
            self.logger.debug(
                f"[{symbol}] Looking for FVG events in {direction} direction..."
            )
            fvg_zones = self._find_fair_value_gaps(df, direction, symbol)
            self.logger.debug(
                f"[{symbol}] Found {len(fvg_zones) if fvg_zones else 0} FVG zones"
            )

            # Filter FVG zones based on market direction
            relevant_fvg_zones = []
            if fvg_zones:
                for fvg_zone in fvg_zones:
                    # In bullish markets, only include support zones (bullish FVGs)
                    # In bearish markets, only include resistance zones (bearish FVGs)
                    # In ranged markets, include all FVG zones (both support and resistance)
                    if direction == "bullish" and fvg_zone["zone_type"] == "support":
                        relevant_fvg_zones.append(fvg_zone)
                    elif direction == "bearish" and fvg_zone["zone_type"] == "resistance":
                        relevant_fvg_zones.append(fvg_zone)
                    elif direction == "ranged":
                        relevant_fvg_zones.append(fvg_zone)

            # Handle ranged markets - create POI zones from swing candle ranges
            if direction == "ranged":
                self.logger.debug(f"[{symbol}] Creating POI zones from swing levels for ranged market...")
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
                        self.logger.debug(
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
                        self.logger.debug(
                            f"    ✅ Support POI #{len(poi_zones)}: Candle {swing_idx} range "
                            f"[{zone_low:.6f}, {zone_high:.6f}] (swing low: {swing_low_price:.6f})"
                        )

            # Combine BOS-based POI zones and filtered FVG-based POI zones
            all_poi_zones = poi_zones + relevant_fvg_zones

            if not all_poi_zones:
                self.logger.debug(
                    f"[{symbol}] No relevant POI zones found for {direction} direction"
                )
                return None

            zone_types = "BOS-based" if direction != "ranged" else "swing-based"
            self.logger.debug(
                f"[{symbol}] Found {len(poi_zones)} {zone_types} + {len(relevant_fvg_zones)} relevant FVG-based = {len(all_poi_zones)} total POI zones"
            )
            return all_poi_zones

        except Exception as e:
            self.logger.debug(f"Error finding BOS-based POI: {e}")
            return None

    def _find_fair_value_gaps(
        self, df: pd.DataFrame, direction: str, symbol: str
    ) -> list | None:
        """Find Fair Value Gap (FVG) events that create POI zones.

        Algorithm:
        1. For bullish direction: Find bullish candles with significant gaps above previous candle's high
        2. For bearish direction: Find bearish candles with significant gaps below previous candle's low
        3. These FVG candles become POI zones themselves

        Args:
            df: DataFrame with OHLCV data
            direction: "bullish" or "bearish"
            symbol: Trading symbol for logging

        Returns:
            List of FVG-based POI zone dicts or None if none found
        """
        if len(df) < 3:  # Need at least 3 candles for FVG detection
            return None

        try:
            fvg_zones = []
            self.logger.debug(
                f"[{symbol}] Scanning {len(df)} candles for FVG events..."
            )

            if direction == "bullish":
                # Find bullish FVG: 3-candle structure where C1.low > C3.high (gap between C3 and C1)
                self.logger.debug(
                    f"[{symbol}] Finding bullish FVG events (3-candle structures)..."
                )

                for i in range(2, len(df)):  # Start from third candle (need C1, C2, C3)
                    c3 = df.iloc[i]  # Current candle
                    # c2 = df.iloc[i - 1]  # Displacement candle (not used)
                    c1 = df.iloc[i - 2]  # Previous candle

                    # Check if C3 is a bullish candle
                    if c3["close"] <= c3["open"]:
                        continue  # Not bullish

                    # Bullish FVG: C1.low > C3.high (gap exists)
                    gap_size = c1["low"] - c3["high"]

                    # FVG threshold: gap should be at least 0.05% of current price
                    current_price = c3["close"]
                    min_gap_threshold = current_price * 0.0005  # 0.05% of current price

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
                        self.logger.debug(
                            f"    ✅ Bullish FVG #{len(fvg_zones)}: Structure ending at candle {i}, Gap={gap_size:.6f}"
                        )
                        self.logger.debug(
                            f"       C1 Low: {c1['low']:.6f}, C3 High: {c3['high']:.6f}"
                        )

            elif direction == "bearish":
                # Find bearish FVG: 3-candle structure where C1.high < C3.low (gap between C1 and C3)
                self.logger.debug(
                    f"[{symbol}] Finding bearish FVG events (3-candle structures)..."
                )

                for i in range(2, len(df)):  # Start from third candle (need C1, C2, C3)
                    c3 = df.iloc[i]  # Current candle
                    # c2 = df.iloc[i - 1]  # Displacement candle (not used)
                    c1 = df.iloc[i - 2]  # Previous candle

                    # Check if C3 is a bearish candle
                    if c3["close"] >= c3["open"]:
                        continue  # Not bearish

                    # Bearish FVG: C1.high < C3.low (gap exists)
                    gap_size = c3["low"] - c1["high"]

                    # FVG threshold: gap should be at least 0.05% of current price
                    current_price = c3["close"]
                    min_gap_threshold = current_price * 0.0005  # 0.05% of current price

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
                        self.logger.debug(
                            f"    ✅ Bearish FVG #{len(fvg_zones)}: Structure ending at candle {i}, Gap={gap_size:.6f}"
                        )
                        self.logger.debug(
                            f"       C1 High: {c1['high']:.6f}, C3 Low: {c3['low']:.6f}"
                        )

            if fvg_zones:
                self.logger.debug(f"[{symbol}] Found {len(fvg_zones)} valid FVG events")
                return fvg_zones
            else:
                self.logger.debug(f"[{symbol}] No valid FVG events found")
                return None

        except Exception as e:
            self.logger.debug(f"Error finding FVG-based POI: {e}")
            return None

    def _find_liquidation_zone(
        self,
        df: pd.DataFrame,
        direction: str,
        symbol: str,
        direction_data: dict,
        min_zone_percent: float = 0.001,
        max_zone_percent: float = 0.05,
    ) -> Optional[List]:
        """
        Find liquidation zone based on direction and recent price action.

        Bullish direction: Find recent lows where price might bounce (support)
        Bearish direction: Find recent highs where price might reject (resistance)

        Args:
            df: DataFrame with OHLCV data
            direction: "bullish" or "bearish"
            symbol: Trading symbol

        Returns:
            Dict with liquidation zone data or None
        """
        if len(df) < 5:
            self.logger.debug(
                f"[{symbol}] Insufficient data for liquidation analysis: {len(df)} candles"
            )
            return None

        try:
            # Find ALL impulse origin candles (POI zones)
            all_poi_zones = self._find_impulse_origin_candle(
                df, direction, symbol, direction_data
            )

            if all_poi_zones is None or len(all_poi_zones) == 0:
                self.logger.debug(
                    f"[{symbol}] No impulse origin candles found for {direction} direction"
                )
                return None

            # Create liquidation zones for ALL POI zones (not just most recent)
            liquidation_zones = []

            self.logger.debug(
                f"[{symbol}] Found {len(all_poi_zones)} POI zones, creating zones for all"
            )

            for i, poi_zone in enumerate(all_poi_zones):
                origin_candle = poi_zone["poi_candle"]

                # POI (Point of Interest) is the origin candle's high/low range
                zone_low = origin_candle["low"]
                zone_high = origin_candle["high"]

                # Zone type from POI zone data (preserves FVG-based types)
                zone_type = poi_zone.get("zone_type")
                if not zone_type:
                    # Fallback to direction-based for BOS zones
                    if direction == "bullish":
                        zone_type = "support"  # Bullish markets create support zones
                    elif direction == "bearish":
                        zone_type = (
                            "resistance"  # Bearish markets create resistance zones
                        )
                    else:
                        self.logger.debug(f"[{symbol}] Invalid direction: {direction}")
                        continue

                # Add 0.2% tolerance as specified in SMC
                tolerance = 0.002  # 0.2%
                zone_low_tolerated = zone_low * (1 - tolerance)
                zone_high_tolerated = zone_high * (1 + tolerance)

                # Validate zone makes sense
                if zone_high_tolerated <= zone_low_tolerated:
                    self.logger.debug(
                        f"[{symbol}] Invalid zone #{i + 1}: high={zone_high_tolerated} <= low={zone_low_tolerated}"
                    )
                    continue

                zone_size_percent = (
                    (zone_high_tolerated - zone_low_tolerated)
                    / ((zone_high_tolerated + zone_low_tolerated) / 2)
                ) * 100

                liquidation_zone = {
                    "low": float(zone_low_tolerated),
                    "high": float(zone_high_tolerated),
                    "raw_low": float(
                        zone_low
                    ),  # Store raw values for SL/TP calculation
                    "raw_high": float(zone_high),
                    "type": zone_type,
                    "size_percent": round(zone_size_percent, 4),
                    "direction": direction,
                    "confidence": 0.8,  # Higher confidence for break of structure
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

                liquidation_zones.append(liquidation_zone)

            if not liquidation_zones:
                self.logger.debug(f"[{symbol}] No valid liquidation zones created")
                return None

            return liquidation_zones

        except Exception as e:
            self.logger.error(f"[{symbol}] Error finding liquidation zone: {e}")
            return None

    def _should_update_zone(
        self, existing_zone: Optional[dict], new_zone: dict, symbol: str
    ) -> bool:
        """
        Determine if we should update the existing liquidation zone.

        Updates if:
        - No existing zone
        - Direction changed
        - New zone is significantly different (>2% price difference)
        """
        if not existing_zone:
            return True

        # Check if direction changed
        if existing_zone.get("direction") != new_zone.get("direction"):
            self.logger.debug(f"[{symbol}] Direction changed, updating zone")
            return True

        # Check if zone moved significantly
        existing_mid = (existing_zone["low"] + existing_zone["high"]) / 2
        new_mid = (new_zone["low"] + new_zone["high"]) / 2
        price_diff = abs(new_mid - existing_mid) / existing_mid

        if price_diff > 0.02:  # 2% price difference
            self.logger.debug(
                f"[{symbol}] Zone moved significantly ({price_diff:.1%}), updating"
            )
            return True

        return False

    async def _publish_liquidation_data(
        self, symbol: str, direction_data: dict, liquidation_zones: list
    ) -> None:
        """
        Publish liquidation zone data to Redis for Service C to consume.

        Args:
            symbol: Trading symbol
            direction_data: Direction data from Service A
            liquidation_zones: List of liquidation zone data
        """
        try:
            # Prepare liquidation data with ALL zones
            liquidation_data = {
                "symbol": symbol,
                "direction": direction_data,
                "liquidation_zones": liquidation_zones,  # Now a list instead of single zone
                "timestamp": datetime.now().isoformat(),
                "timeframe": self.timeframe,
                "service_version": "B_v1.0",
            }

            # Publish to Redis
            redis_key = self._get_liquidation_key(symbol)
            await self.redis_client.setex(
                redis_key, self.liquidation_ttl, json.dumps(liquidation_data)
            )

            # Log summary of all zones
            self.logger.info(
                f"📤 [{symbol}] Published {len(liquidation_zones)} LIQUIDATION_ZONES to Redis:"
            )
            self.logger.info(f"   Key: {redis_key}")
            self.logger.info(
                f"   Direction: {direction_data.get('direction', 'unknown')}"
            )

            for i, zone in enumerate(liquidation_zones):
                zone_type = zone["type"]
                zone_low = zone["low"]
                zone_high = zone["high"]
                zone_size_percent = zone["size_percent"]

                self.logger.info(
                    f"   Zone #{i + 1}: {zone_type.upper()} [{zone_low:.6f}, {zone_high:.6f}] ({zone_size_percent:.2f}%)"
                )

            self.logger.info(f"   TTL: {self.liquidation_ttl}s")
            self.logger.info(
                f"   Full Data: {json.dumps(liquidation_data, indent=2, default=str)}"
            )

        except Exception as e:
            self.logger.error(f"[{symbol}] Error publishing liquidation data: {e}")

    async def _analyze_symbol(self, symbol: str) -> bool:
        """
        Analyze liquidation zones for a single symbol.

        Args:
            symbol: Trading symbol to analyze
        """
        try:
            # Get direction data from Service A
            direction_data = await self._get_direction_data(symbol)
            if not direction_data:
                self.logger.debug(f"[{symbol}] No direction data available, skipping")
                return False

            direction = direction_data.get("direction", "ranged")

            # Get filtered swings from Service A
            filtered_highs_raw = direction_data.get("filtered_highs", [])
            filtered_lows_raw = direction_data.get("filtered_lows", [])

            # Convert back to (index, price) tuples
            swing_highs = [(h["index"], h["price"]) for h in filtered_highs_raw]
            swing_lows = [(low_item["index"], low_item["price"]) for low_item in filtered_lows_raw]

            self.logger.debug(
                f"[{symbol}] Using filtered swings from Service A: {len(swing_highs)} highs, {len(swing_lows)} lows"
            )
            self.logger.debug(
                f"[{symbol}] Analyzing {direction} direction for liquidation zones"
            )

            # Fetch candle data - use configured number of candles for liquidation analysis
            validation_candles = self.config["redis"]["validation_candles"]
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=validation_candles,  # Use configured number of candles for liquidation zone analysis
            )

            if df is None or len(df) < 5:
                self.logger.warning(
                    f"[{symbol}] Insufficient candle data for liquidation analysis"
                )
                return False

            # Find liquidation zones
            liquidation_zones = self._find_liquidation_zone(
                df,
                direction,
                symbol,
                direction_data,
                self.min_zone_size_percent,
                self.max_zone_size_percent,
            )
            if not liquidation_zones:
                self.logger.debug(f"[{symbol}] No liquidation zones found")
                return False

            # Always publish current zones (like test script behavior)
            await self._publish_liquidation_data(
                symbol, direction_data, liquidation_zones
            )
            return True  # Zone was published

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in liquidation analysis: {e}")
            return False

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        self.logger.info(
            f"🔄 Starting liquidation analysis cycle for {len(self.symbols)} symbols"
        )

        start_time = time.time()

        # Analyze all symbols concurrently
        tasks = [self._analyze_symbol(symbol) for symbol in self.symbols]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Count symbols that had zones published
        zones_published = sum(1 for result in results if result is True)

        cycle_time = time.time() - start_time
        self.logger.info(
            f"✅ Liquidation analysis cycle completed in {cycle_time:.2f} seconds"
        )
        self.logger.info(
            f"📤 Zones published for {zones_published}/{len(self.symbols)} symbols"
        )

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the liquidation service continuously.

        Args:
            interval_seconds: Seconds between analysis cycles (uses config if None)
        """
        # Use configured interval if none provided
        if interval_seconds is None:
            interval_seconds = self.analysis_interval_seconds

        # Ensure interval_seconds is a valid integer
        try:
            interval_seconds = (
                int(interval_seconds) if interval_seconds is not None else 600
            )
        except (ValueError, TypeError):
            interval_seconds = 600
            self.logger.warning(
                "⚠️  Invalid interval value, using fallback: 600 seconds (10 minutes)"
            )

        self.logger.info("🎯 Starting Liquidation Service (Service B) - Zone Analysis")
        self.logger.info(
            f"   Analysis interval: {interval_seconds} seconds ({interval_seconds // 60} minutes)"
        )
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()
                await asyncio.sleep(interval_seconds)

            except KeyboardInterrupt:
                self.logger.info("🛑 Liquidation Service stopped by user")
                break
            except Exception as e:
                self.logger.error(f"❌ Liquidation Service error: {e}")
                await asyncio.sleep(10)  # Brief pause before retry


async def main():
    """Main entry point for Service B."""
    try:
        service = LiquidationService()
        await service.run_service()
    except Exception as e:
        print(f"Failed to start Liquidation Service: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
