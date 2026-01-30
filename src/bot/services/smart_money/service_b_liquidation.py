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

# Import core analysis modules (shared logic)
from bot.core.swing_analysis import find_swing_points  # noqa: E402
from bot.core.fvg_analysis import find_fair_value_gaps  # noqa: E402
from bot.core.technical_indicators import calculate_atr  # noqa: E402
from bot.core.redis_keys import get_direction_key, get_liquidation_key  # noqa: E402
from bot.core.poi_zones import create_poi_zones_from_swings  # noqa: E402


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
        # Get analysis timeframe from config (used for liquidation zone analysis)
        self.timeframe = redis_config.get("analysis_timeframe", "4h")

        # Liquidation zone parameters
        self.lookback_candles = 20  # Candles to analyze for liquidation zones
        self.min_zone_size_percent = 0.001  # Minimum zone size (0.1%)
        self.max_zone_size_percent = 0.05  # Maximum zone size (5%)

        # FVG (Fair Value Gap) parameters from config
        strategy_config = self.config.get("strategy", {}).get(
            "smart_money_execution", {}
        )
        self.fvg_atr_multiplier = strategy_config.get("fvg_atr_multiplier", 0.15)
        self.fvg_atr_period = strategy_config.get("fvg_atr_period", 20)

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
        self.logger.info(
            f"   FVG: ATR multiplier={self.fvg_atr_multiplier}, "
            f"period={self.fvg_atr_period}"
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
        return get_direction_key(symbol, self.key_prefix)

    def _get_liquidation_key(self, symbol: str) -> str:
        """Generate Redis key for liquidation zone data."""
        return get_liquidation_key(symbol, self.key_prefix)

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
        """Calculate Average True Range for swing filtering (uses core module)."""
        return calculate_atr(df, period)

    def _find_swing_points(
        self, df: pd.DataFrame, direction: str = "bullish", lookback: int | None = None
    ) -> tuple:
        """Find raw swing highs and swing lows (uses core module).
        Note: Filtering is now done by Service A and passed via Redis."""
        if lookback is None:
            lookback = self.swing_point_lookback
        return find_swing_points(
            df,
            lookback=lookback,
            filter_manipulation=self.manipulation_filter_enabled,
            manipulation_wick_threshold=self.manipulation_wick_threshold,
            manipulation_atr_multiplier=self.manipulation_atr_multiplier,
        )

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
            swing_lows = [
                (low_item["index"], low_item["price"]) for low_item in filtered_lows_raw
            ]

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
                    # In ranged markets, NO FVG zones - only wick-based swing zones for precision
                    if direction == "bullish" and fvg_zone["zone_type"] == "support":
                        relevant_fvg_zones.append(fvg_zone)
                    elif (
                        direction == "bearish" and fvg_zone["zone_type"] == "resistance"
                    ):
                        relevant_fvg_zones.append(fvg_zone)

            # Handle ranged markets - create POI zones from swing candle ranges
            if direction == "ranged":
                self.logger.debug(
                    f"[{symbol}] Creating POI zones from swing levels for ranged market..."
                )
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

                # Log the created zones
                for i, zone in enumerate(poi_zones, 1):
                    zone_type = zone["zone_type"]
                    swing_price = zone["swing_price"]
                    zone_low = zone["zone_low"]
                    zone_high = zone["zone_high"]
                    swing_idx = zone["swing_idx"]
                    self.logger.debug(
                        f"    ✅ {zone_type.title()} POI #{i}: Candle {swing_idx} range "
                        f"[{zone_low:.6f}, {zone_high:.6f}] (swing {zone_type}: {swing_price:.6f})"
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
        """Find Fair Value Gap (FVG) events (uses core module).

        Uses ATR-based gap validation and checks if gap has been tested.

        Args:
            df: DataFrame with OHLCV data
            direction: "bullish" or "bearish"
            symbol: Trading symbol for logging

        Returns:
            List of FVG-based POI zone dicts or None if none found
        """
        self.logger.debug(
            f"[{symbol}] Scanning {len(df)} candles for FVG events "
            f"(ATR multiplier={self.fvg_atr_multiplier}, period={self.fvg_atr_period})..."
        )
        fvg_zones = find_fair_value_gaps(
            df,
            direction,
            atr_multiplier=self.fvg_atr_multiplier,
            atr_period=self.fvg_atr_period,
            logger=self.logger,
        )
        if fvg_zones:
            self.logger.debug(
                f"[{symbol}] Found {len(fvg_zones)} valid FVG events (untested)"
            )
        else:
            self.logger.debug(f"[{symbol}] No valid FVG events found")
        return fvg_zones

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

                # Zone bounds: FVG = gap; ranged swing = wick-based zone_low/zone_high from create_poi_zones_from_swings; BOS = full candle
                if "gap_bottom" in poi_zone and "gap_top" in poi_zone:
                    zone_low = float(poi_zone["gap_bottom"])
                    zone_high = float(poi_zone["gap_top"])
                elif "zone_low" in poi_zone and "zone_high" in poi_zone:
                    # Ranged (and any other) POI from create_poi_zones_from_swings: use wick-based boundaries
                    zone_low = float(poi_zone["zone_low"])
                    zone_high = float(poi_zone["zone_high"])
                else:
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

                # Zone tolerance (expansion). Set to 0.0 to disable expansion.
                # This expands the raw origin candle zone [zone_low, zone_high] to
                # [zone_low*(1-tol), zone_high*(1+tol)].
                tolerance = float(
                    self.config.get("strategy", {})
                    .get("smart_money_liquidation", {})
                    .get("zone_tolerance", 0.0)
                )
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
            swing_lows = [
                (low_item["index"], low_item["price"]) for low_item in filtered_lows_raw
            ]

            self.logger.debug(
                f"[{symbol}] Using filtered swings from Service A: {len(swing_highs)} highs, {len(swing_lows)} lows"
            )
            self.logger.debug(
                f"[{symbol}] Analyzing {direction} direction for liquidation zones"
            )

            # Fetch candle data - use max candles from cascade for liquidation analysis
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.max_candles,  # Use max candles from cascade for liquidation zone analysis
            )

            if df is None or len(df) < 5:
                self.logger.warning(
                    f"[{symbol}] Insufficient candle data for liquidation analysis"
                )
                return False

            # Exclude the latest (developing) candle; zones are built from closed candles only
            closed_df = df.iloc[:-1]
            if len(closed_df) < 5:
                self.logger.warning(
                    f"[{symbol}] Not enough closed candles for zone analysis ({len(closed_df)} after excluding developing)"
                )
                return False

            # Find liquidation zones from closed candles only
            liquidation_zones = self._find_liquidation_zone(
                closed_df,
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
