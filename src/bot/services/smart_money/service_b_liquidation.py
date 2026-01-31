"""
Service B: Liquidation Zone Service
Smart Money Concept - Step 2

Identifies POI (Point of Interest) zones based on direction from Service A.

Architecture:
- LiquidationServiceInterface: Abstract base class defining the contract
- LiquidationService: Implementation class
- Single responsibility methods for each operation

POI zones are identified from:
1. Break of Structure (BOS) events - candle before BOS becomes POI
2. Fair Value Gap (FVG) events - FVG candles themselves become POI
3. Swing-based zones for ranged markets
"""

import asyncio
import json
import os
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
import yaml
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

from bot.core.fvg_analysis import find_fair_value_gaps  # noqa: E402
from bot.core.logger import setup_logger  # noqa: E402
from bot.core.poi_zones import create_poi_zones_from_swings  # noqa: E402
from bot.repository.redis_storage import RedisRepository  # noqa: E402
from bot.core.swing_analysis import find_swing_points  # noqa: E402
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class LiquidationConfig:
    """Configuration for liquidation zone analysis."""

    timeframe: str
    liquidation_ttl: int
    analysis_interval_seconds: int
    swing_point_lookback: int
    max_candles: int
    min_zone_size_percent: float
    max_zone_size_percent: float
    fvg_zones_enabled: bool
    fvg_atr_multiplier: float
    fvg_atr_period: int
    ranged_max_resistance_zones: int
    ranged_max_support_zones: int
    zone_tolerance: float
    manipulation_filter_enabled: bool
    manipulation_wick_threshold: float
    manipulation_atr_multiplier: float


@dataclass
class DirectionData:
    """Direction data from Service A."""

    symbol: str
    direction: str
    filtered_highs: List[Tuple[int, float]]
    filtered_lows: List[Tuple[int, float]]
    timestamp: str
    raw_data: Dict = field(default_factory=dict)


@dataclass
class POIZone:
    """A Point of Interest zone."""

    low: float
    high: float
    raw_low: float
    raw_high: float
    zone_type: str  # "support" or "resistance"
    direction: str
    confidence: float
    candles_analyzed: int
    last_price: float
    size_percent: float
    origin_candle: Optional[Dict] = None


@dataclass
class LiquidationResult:
    """Result of liquidation zone analysis."""

    symbol: str
    direction: str
    zones: List[POIZone]
    success: bool


# =============================================================================
# Abstract Interface
# =============================================================================


class LiquidationServiceInterface(ABC):
    """
    Abstract interface for Liquidation Service.

    Defines the contract that any liquidation service implementation must follow.
    """

    @abstractmethod
    async def analyze_symbol(self, symbol: str) -> LiquidationResult:
        """Analyze liquidation zones for a single symbol."""
        pass

    @abstractmethod
    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        pass

    @abstractmethod
    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """Run the liquidation service continuously."""
        pass


# =============================================================================
# Implementation
# =============================================================================


class LiquidationService(LiquidationServiceInterface):
    """
    Service B: Liquidation Zone Identification

    Analyzes price action to identify POI zones based on market direction:
    - Bullish: Finds support levels (bounce zones)
    - Bearish: Finds resistance levels (rejection zones)
    - Ranged: Finds both support and resistance from swing levels
    """

    def __init__(self, config_path: str = "../config.yaml"):
        """Initialize the Liquidation Service."""
        self._config_path = config_path
        self._raw_config = self._load_yaml_config(config_path)

        self._logger = self._setup_logger()
        self._redis = self._setup_redis()
        self._api = self._setup_api()
        self._config = self._parse_liquidation_config()
        self._symbols = self._load_symbols()

        self._log_initialization()

    # =========================================================================
    # Initialization Methods (each does ONE thing)
    # =========================================================================

    def _load_yaml_config(self, config_path: str) -> dict:
        """Load raw YAML configuration file."""
        try:
            with open(config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {config_path}: {e}")

    def _setup_logger(self):
        """Setup and return logger instance."""
        log_config = self._raw_config.get("logging", {})
        return setup_logger(
            name="service_b_liquidation",
            log_level=log_config.get("level", "INFO"),
            log_file="logs/service_b_liquidation.log",
        )

    def _setup_redis(self) -> RedisRepository:
        """Setup and return Redis repository."""
        redis_config = self._raw_config.get("redis", {})
        repo = RedisRepository(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            key_prefix=redis_config.get("key_prefix", "smc"),
            logger=self._logger,
        )
        repo.connect()
        return repo

    def _setup_api(self) -> CoinDCXAPI:
        """Setup and return API client."""
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        base_url = self._raw_config.get("exchange", {}).get(
            "base_url", "https://api.coindcx.com"
        )
        return CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self._logger,
            use_futures=True,
            config=self._raw_config,
        )

    def _parse_liquidation_config(self) -> LiquidationConfig:
        """Parse and return liquidation-specific configuration."""
        redis_config = self._raw_config.get("redis", {})
        strategy_config = self._raw_config.get("strategy", {}).get(
            "smart_money_execution", {}
        )
        liquidation_config = self._raw_config.get("strategy", {}).get(
            "smart_money_liquidation", {}
        )

        # Get cascade config for lookback and max candles
        direction_cascade = redis_config.get(
            "direction_detection_cascade", [[120, 5], [70, 3], [30, 3]]
        )

        return LiquidationConfig(
            timeframe=redis_config.get("analysis_timeframe", "4h"),
            liquidation_ttl=redis_config.get("liquidation_ttl", 300),
            analysis_interval_seconds=redis_config.get(
                "analysis_interval_seconds", 600
            ),
            swing_point_lookback=direction_cascade[0][1] if direction_cascade else 5,
            max_candles=max(cfg[0] for cfg in direction_cascade)
            if direction_cascade
            else 120,
            min_zone_size_percent=0.001,
            max_zone_size_percent=0.05,
            fvg_zones_enabled=strategy_config.get("fvg_zones_enabled", True),
            fvg_atr_multiplier=strategy_config.get("fvg_atr_multiplier", 0.15),
            fvg_atr_period=strategy_config.get("fvg_atr_period", 20),
            ranged_max_resistance_zones=redis_config.get(
                "ranged_max_resistance_zones", 3
            ),
            ranged_max_support_zones=redis_config.get("ranged_max_support_zones", 3),
            zone_tolerance=float(liquidation_config.get("zone_tolerance", 0.0)),
            manipulation_filter_enabled=redis_config.get(
                "manipulation_filter_enabled", True
            ),
            manipulation_wick_threshold=redis_config.get(
                "manipulation_wick_threshold", 0.65
            ),
            manipulation_atr_multiplier=redis_config.get(
                "manipulation_atr_multiplier", 3.0
            ),
        )

    def _load_symbols(self) -> List[str]:
        """Load and return list of symbols to analyze."""
        market_config = self._raw_config.get("market", {})
        return market_config.get("symbols", ["BTCUSDT"])

    def _log_initialization(self) -> None:
        """Log service initialization details."""
        self._logger.info("🚀 Liquidation Service (Service B) initialized")
        self._logger.info(f"   Timeframe: {self._config.timeframe}")
        self._logger.info(f"   Symbols: {len(self._symbols)}")
        self._logger.info(f"   Redis TTL: {self._config.liquidation_ttl}s")
        self._logger.info(f"   Max candles: {self._config.max_candles}")
        fvg_status = "✅ enabled" if self._config.fvg_zones_enabled else "❌ disabled"
        self._logger.info(f"   FVG zones: {fvg_status}")
        if self._config.fvg_zones_enabled:
            self._logger.info(
                f"   FVG params: ATR multiplier={self._config.fvg_atr_multiplier}, "
                f"period={self._config.fvg_atr_period}"
            )

    # =========================================================================
    # Data Fetching (single responsibility)
    # =========================================================================

    async def _fetch_candles(self, symbol: str) -> Optional[pd.DataFrame]:
        """Fetch candle data for a symbol."""
        try:
            df = await self._api.get_klines(
                pair=symbol,
                interval=self._config.timeframe,
                limit=self._config.max_candles,
            )
            return df
        except Exception as e:
            self._logger.error(f"[{symbol}] Failed to fetch candles: {e}")
            return None

    async def _get_direction_data(self, symbol: str) -> Optional[DirectionData]:
        """Get direction data from Redis (Service A output)."""
        try:
            raw_data = await self._redis.get_direction(symbol)

            if not raw_data:
                return None
            filtered_highs = [
                (h["index"], h["price"]) for h in raw_data.get("filtered_highs", [])
            ]
            filtered_lows = [
                (low["index"], low["price"])
                for low in raw_data.get("filtered_lows", [])
            ]

            return DirectionData(
                symbol=symbol,
                direction=raw_data.get("direction", "ranged"),
                filtered_highs=filtered_highs,
                filtered_lows=filtered_lows,
                timestamp=raw_data.get("timestamp", ""),
                raw_data=raw_data,
            )
        except Exception as e:
            self._logger.error(f"[{symbol}] Error getting direction data: {e}")
            return None

    # =========================================================================
    # Swing Point Detection (single responsibility)
    # =========================================================================

    def _detect_swing_points(
        self, df: pd.DataFrame, lookback: Optional[int] = None
    ) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
        """Detect swing highs and lows in the data."""
        effective_lookback = lookback or self._config.swing_point_lookback
        return find_swing_points(
            df,
            lookback=effective_lookback,
            filter_manipulation=self._config.manipulation_filter_enabled,
            manipulation_wick_threshold=self._config.manipulation_wick_threshold,
            manipulation_atr_multiplier=self._config.manipulation_atr_multiplier,
        )

    # =========================================================================
    # BOS Detection (single responsibility)
    # =========================================================================

    def _find_bullish_bos_zones(
        self,
        df: pd.DataFrame,
        swing_highs: List[Tuple[int, float]],
        symbol: str,
    ) -> List[Dict]:
        """Find bullish Break of Structure zones."""
        poi_zones = []

        for swing_num, (swing_idx, swing_high_price) in enumerate(swing_highs):
            for i in range(swing_idx + 1, len(df)):
                candle = df.iloc[i]
                if (
                    candle["close"] > swing_high_price
                    and candle["close"] > candle["open"]
                ):
                    if i > 0:
                        poi_candle = df.iloc[i - 1]
                        poi_zones.append(
                            {
                                "bos_candle_idx": i,
                                "swing_high_idx": swing_idx,
                                "swing_high_price": swing_high_price,
                                "bos_price": candle["close"],
                                "poi_candle": poi_candle,
                                "zone_type": "support",
                            }
                        )
                        self._logger.debug(
                            f"[{symbol}] BOS #{len(poi_zones)}: Candle {i} broke above swing #{swing_num + 1}"
                        )
                    break

        return poi_zones

    def _find_bearish_bos_zones(
        self,
        df: pd.DataFrame,
        swing_lows: List[Tuple[int, float]],
        symbol: str,
    ) -> List[Dict]:
        """Find bearish Break of Structure zones."""
        poi_zones = []

        for swing_num, (swing_idx, swing_low_price) in enumerate(swing_lows):
            for i in range(swing_idx + 1, len(df)):
                candle = df.iloc[i]
                if (
                    candle["close"] < swing_low_price
                    and candle["close"] < candle["open"]
                ):
                    if i > 0:
                        poi_candle = df.iloc[i - 1]
                        poi_zones.append(
                            {
                                "bos_candle_idx": i,
                                "swing_low_idx": swing_idx,
                                "swing_low_price": swing_low_price,
                                "bos_price": candle["close"],
                                "poi_candle": poi_candle,
                                "zone_type": "resistance",
                            }
                        )
                        self._logger.debug(
                            f"[{symbol}] BOS #{len(poi_zones)}: Candle {i} broke below swing #{swing_num + 1}"
                        )
                    break

        return poi_zones

    # =========================================================================
    # FVG Detection (single responsibility)
    # =========================================================================

    def _find_fvg_zones(
        self, df: pd.DataFrame, direction: str, symbol: str
    ) -> List[Dict]:
        """Find Fair Value Gap zones."""
        self._logger.debug(
            f"[{symbol}] Scanning for FVG events (ATR multiplier={self._config.fvg_atr_multiplier})"
        )

        fvg_zones = find_fair_value_gaps(
            df,
            direction,
            atr_multiplier=self._config.fvg_atr_multiplier,
            atr_period=self._config.fvg_atr_period,
            logger=self._logger,
        )

        return fvg_zones or []

    def _filter_fvg_by_direction(
        self, fvg_zones: List[Dict], direction: str
    ) -> List[Dict]:
        """Filter FVG zones based on market direction."""
        relevant = []
        for fvg in fvg_zones:
            if direction == "bullish" and fvg["zone_type"] == "support":
                relevant.append(fvg)
            elif direction == "bearish" and fvg["zone_type"] == "resistance":
                relevant.append(fvg)
        return relevant

    # =========================================================================
    # Ranged Market Zones (single responsibility)
    # =========================================================================

    def _create_ranged_zones(
        self,
        df: pd.DataFrame,
        swing_highs: List[Tuple[int, float]],
        swing_lows: List[Tuple[int, float]],
    ) -> List[Dict]:
        """Create POI zones from swing levels for ranged markets."""
        return create_poi_zones_from_swings(
            df,
            swing_highs,
            swing_lows,
            max_resistance_zones=self._config.ranged_max_resistance_zones,
            max_support_zones=self._config.ranged_max_support_zones,
            direction="ranged",
        )

    # =========================================================================
    # Zone Building (orchestration)
    # =========================================================================

    def _find_all_poi_zones(
        self,
        df: pd.DataFrame,
        direction: str,
        direction_data: DirectionData,
        symbol: str,
    ) -> List[Dict]:
        """
        Find all POI zones based on direction.

        Combines BOS-based and FVG-based zones for trending markets,
        or swing-based zones for ranged markets.
        """
        if len(df) < 10:
            return []

        swing_highs = direction_data.filtered_highs
        swing_lows = direction_data.filtered_lows

        if not swing_highs or not swing_lows:
            self._logger.debug(f"[{symbol}] No filtered swings from Service A")
            return []

        # Handle ranged markets differently
        if direction == "ranged":
            return self._create_ranged_zones(df, swing_highs, swing_lows)

        # Find BOS-based zones
        if direction == "bullish":
            bos_zones = self._find_bullish_bos_zones(df, swing_highs, symbol)
        else:
            bos_zones = self._find_bearish_bos_zones(df, swing_lows, symbol)

        # Find and filter FVG zones (if enabled)
        relevant_fvg: List[Dict] = []
        if self._config.fvg_zones_enabled:
            fvg_zones = self._find_fvg_zones(df, direction, symbol)
            relevant_fvg = self._filter_fvg_by_direction(fvg_zones, direction)

        self._logger.debug(
            f"[{symbol}] Found {len(bos_zones)} BOS + {len(relevant_fvg)} FVG zones (FVG={'ON' if self._config.fvg_zones_enabled else 'OFF'})"
        )

        return bos_zones + relevant_fvg

    def _build_liquidation_zone(
        self, poi_zone: Dict, direction: str, df_len: int, last_price: float
    ) -> Optional[POIZone]:
        """Build a POIZone from raw POI zone data."""
        # Determine zone bounds based on zone type
        if "gap_bottom" in poi_zone and "gap_top" in poi_zone:
            # FVG zone
            zone_low = float(poi_zone["gap_bottom"])
            zone_high = float(poi_zone["gap_top"])
        elif "zone_low" in poi_zone and "zone_high" in poi_zone:
            # Ranged swing-based zone
            zone_low = float(poi_zone["zone_low"])
            zone_high = float(poi_zone["zone_high"])
        elif "poi_candle" in poi_zone:
            # BOS zone
            zone_low = poi_zone["poi_candle"]["low"]
            zone_high = poi_zone["poi_candle"]["high"]
        else:
            return None

        # Get zone type
        zone_type = poi_zone.get("zone_type")
        if not zone_type:
            zone_type = "support" if direction == "bullish" else "resistance"

        # Apply tolerance
        tolerance = self._config.zone_tolerance
        zone_low_tolerated = zone_low * (1 - tolerance)
        zone_high_tolerated = zone_high * (1 + tolerance)

        if zone_high_tolerated <= zone_low_tolerated:
            return None

        # Calculate zone size
        zone_size = (
            (zone_high_tolerated - zone_low_tolerated)
            / ((zone_high_tolerated + zone_low_tolerated) / 2)
        ) * 100

        # Build origin candle data if available
        origin_candle = None
        if "poi_candle" in poi_zone:
            candle = poi_zone["poi_candle"]
            origin_candle = {
                "timestamp": str(candle.name) if hasattr(candle, "name") else "",
                "open": float(candle["open"]),
                "high": float(candle["high"]),
                "low": float(candle["low"]),
                "close": float(candle["close"]),
                "volume": float(candle["volume"]),
            }

        return POIZone(
            low=zone_low_tolerated,
            high=zone_high_tolerated,
            raw_low=zone_low,
            raw_high=zone_high,
            zone_type=zone_type,
            direction=direction,
            confidence=0.8,
            candles_analyzed=df_len,
            last_price=last_price,
            size_percent=round(zone_size, 4),
            origin_candle=origin_candle,
        )

    def _find_liquidation_zones(
        self,
        df: pd.DataFrame,
        direction: str,
        direction_data: DirectionData,
        symbol: str,
    ) -> List[POIZone]:
        """Find all liquidation zones for a symbol."""
        raw_zones = self._find_all_poi_zones(df, direction, direction_data, symbol)

        if not raw_zones:
            return []

        last_price = float(df.iloc[-1]["close"])
        zones = []

        for poi_zone in raw_zones:
            zone = self._build_liquidation_zone(
                poi_zone, direction, len(df), last_price
            )
            if zone:
                zones.append(zone)

        return zones

    # =========================================================================
    # Redis Publishing (single responsibility)
    # =========================================================================

    async def _publish_liquidation_data(
        self,
        symbol: str,
        direction_data: DirectionData,
        zones: List[POIZone],
    ) -> None:
        """Publish liquidation zone data to Redis."""
        try:
            # Convert zones to dict format
            zones_data = [
                {
                    "low": z.low,
                    "high": z.high,
                    "raw_low": z.raw_low,
                    "raw_high": z.raw_high,
                    "type": z.zone_type,
                    "size_percent": z.size_percent,
                    "direction": z.direction,
                    "confidence": z.confidence,
                    "candles_analyzed": z.candles_analyzed,
                    "last_price": z.last_price,
                    "origin_candle": z.origin_candle,
                }
                for z in zones
            ]

            liquidation_data = {
                "symbol": symbol,
                "direction": direction_data.raw_data,
                "liquidation_zones": zones_data,
                "timestamp": datetime.now().isoformat(),
                "timeframe": self._config.timeframe,
                "service_version": "B_v1.0",
            }

            await self._redis.set_liquidation(
                symbol, liquidation_data, self._config.liquidation_ttl
            )

            self._log_published_zones(symbol, direction_data.direction, zones)

        except Exception as e:
            self._logger.error(f"[{symbol}] Error publishing liquidation data: {e}")

    def _log_published_zones(
        self, symbol: str, direction: str, zones: List[POIZone]
    ) -> None:
        """Log published zones summary."""
        self._logger.info(f"📤 [{symbol}] Published {len(zones)} zones:")
        self._logger.info(f"   Direction: {direction}")
        for i, zone in enumerate(zones):
            self._logger.info(
                f"   Zone #{i + 1}: {zone.zone_type.upper()} "
                f"[{zone.low:.6f}, {zone.high:.6f}] ({zone.size_percent:.2f}%)"
            )

    # =========================================================================
    # Public Interface Methods
    # =========================================================================

    async def analyze_symbol(self, symbol: str) -> LiquidationResult:
        """Analyze liquidation zones for a single symbol."""
        try:
            # Get direction data from Service A
            direction_data = await self._get_direction_data(symbol)
            if not direction_data:
                self._logger.debug(f"[{symbol}] No direction data available")
                return LiquidationResult(symbol, "unknown", [], False)

            direction = direction_data.direction

            # Fetch candle data
            df = await self._fetch_candles(symbol)
            if df is None or len(df) < 5:
                self._logger.warning(f"[{symbol}] Insufficient candle data")
                return LiquidationResult(symbol, direction, [], False)

            # Exclude developing candle
            closed_df = df.iloc[:-1]
            if len(closed_df) < 5:
                return LiquidationResult(symbol, direction, [], False)

            # Find liquidation zones
            zones = self._find_liquidation_zones(
                closed_df, direction, direction_data, symbol
            )

            if not zones:
                self._logger.debug(f"[{symbol}] No liquidation zones found")
                return LiquidationResult(symbol, direction, [], False)

            # Publish to Redis
            await self._publish_liquidation_data(symbol, direction_data, zones)

            return LiquidationResult(symbol, direction, zones, True)

        except Exception as e:
            self._logger.error(f"[{symbol}] Error in analysis: {e}")
            return LiquidationResult(symbol, "error", [], False)

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        self._logger.info(
            f"🔄 Starting liquidation analysis cycle for {len(self._symbols)} symbols"
        )

        start_time = time.time()
        results = await self._analyze_all_symbols()
        cycle_time = time.time() - start_time

        zones_published = sum(1 for r in results if r.success)
        self._logger.info(f"✅ Cycle completed in {cycle_time:.2f}s")
        self._logger.info(
            f"📤 Zones published for {zones_published}/{len(self._symbols)} symbols"
        )

    async def _analyze_all_symbols(self) -> List[LiquidationResult]:
        """Analyze all symbols concurrently."""
        tasks = [self.analyze_symbol(symbol) for symbol in self._symbols]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        processed = []
        for result in results:
            if isinstance(result, Exception):
                self._logger.error(f"Analysis exception: {result}")
            elif isinstance(result, LiquidationResult):
                processed.append(result)

        return processed

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """Run the liquidation service continuously."""
        if interval_seconds is None:
            interval_seconds = self._config.analysis_interval_seconds

        self._logger.info("🎯 Starting Liquidation Service (Service B)")
        self._logger.info(
            f"   Interval: {interval_seconds}s ({interval_seconds // 60}min)"
        )
        self._logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()
                await asyncio.sleep(interval_seconds)
            except KeyboardInterrupt:
                self._logger.info("🛑 Service stopped by user")
                break
            except Exception as e:
                self._logger.error(f"❌ Service error: {e}")
                await asyncio.sleep(10)


# =============================================================================
# Entry Point
# =============================================================================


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
