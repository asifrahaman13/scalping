"""
Service A: Direction Determination Service
Smart Money Concept - Step 1

Analyzes candles to determine market structure direction.
Returns: bullish, bearish, or ranged

Architecture:
- DirectionServiceInterface: Abstract base class defining the contract
- DirectionService: Implementation class
- Single responsibility methods for each operation
"""

import asyncio
import json
import os
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd
import redis.asyncio as redis
import yaml
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

from bot.core.logger import setup_logger  # noqa: E402
from bot.core.redis_keys import get_direction_key  # noqa: E402
from bot.core.swing_analysis import (  # noqa: E402
    analyze_market_structure,
    apply_bearish_criteria,
    apply_bullish_criteria,
    find_swing_points,
)
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class DirectionConfig:
    """Configuration for direction analysis."""

    timeframe: str
    direction_ttl: int
    analysis_interval_seconds: int
    direction_cascade: List[List[int]]
    min_swings_required: int
    subsequence_threshold_pct: float
    tiebreaker_delta_threshold_pct: float
    manipulation_filter_enabled: bool
    manipulation_wick_threshold: float
    manipulation_atr_multiplier: float


@dataclass
class SwingData:
    """Container for swing point data."""

    highs: List[Tuple[int, float]]
    lows: List[Tuple[int, float]]


@dataclass
class DirectionResult:
    """Result of direction analysis."""

    direction: str  # "bullish", "bearish", "ranged"
    filtered_highs: List[Tuple[int, float]]
    filtered_lows: List[Tuple[int, float]]
    tiebreaker_inconclusive: bool
    reason: str
    candles_analyzed: int


@dataclass
class CascadeResult:
    """Result of cascade direction detection."""

    direction: str
    filtered_highs: List[Tuple[int, float]]
    filtered_lows: List[Tuple[int, float]]
    cascade_level: int
    config_used: List[int]
    df: pd.DataFrame


# =============================================================================
# Abstract Interface
# =============================================================================


class DirectionServiceInterface(ABC):
    """
    Abstract interface for Direction Service.
    
    Defines the contract that any direction service implementation must follow.
    """

    @abstractmethod
    async def analyze_symbol(self, symbol: str) -> Tuple[str, str]:
        """
        Analyze market direction for a single symbol.
        
        Args:
            symbol: Trading symbol to analyze
            
        Returns:
            Tuple of (symbol, direction)
        """
        pass

    @abstractmethod
    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        pass

    @abstractmethod
    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """Run the direction service continuously."""
        pass


# =============================================================================
# Implementation
# =============================================================================


class DirectionService(DirectionServiceInterface):
    """
    Service A: Market Direction Determination
    
    Analyzes candles to determine market structure:
    - bullish: Higher highs and higher lows
    - bearish: Lower highs and lower lows
    - ranged: Mixed structure, no clear trend
    """

    def __init__(self, config_path: str = "../config.yaml"):
        """Initialize the Direction Service."""
        self._config_path = config_path
        self._raw_config = self._load_yaml_config(config_path)
        
        self._logger = self._setup_logger()
        self._redis_client = self._setup_redis()
        self._api = self._setup_api()
        self._config = self._parse_direction_config()
        self._symbols = self._load_symbols()
        self._key_prefix = self._raw_config.get("redis", {}).get("key_prefix", "smc")
        
        self._log_initialization()

    # =========================================================================
    # Initialization Methods (each does one thing)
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
            name="service_a_direction",
            log_level=log_config.get("level", "INFO"),
            log_file="logs/service_a_direction.log",
        )

    def _setup_redis(self) -> redis.Redis:
        """Setup and return Redis client."""
        redis_config = self._raw_config.get("redis", {})
        return redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )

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

    def _parse_direction_config(self) -> DirectionConfig:
        """Parse and return direction-specific configuration."""
        redis_config = self._raw_config.get("redis", {})
        return DirectionConfig(
            timeframe=redis_config.get("analysis_timeframe", "4h"),
            direction_ttl=redis_config.get("direction_ttl", 1200),
            analysis_interval_seconds=redis_config.get("analysis_interval_seconds", 600),
            direction_cascade=redis_config.get(
                "direction_detection_cascade", [[120, 5], [70, 3], [30, 3]]
            ),
            min_swings_required=redis_config.get("min_swings_required", 3),
            subsequence_threshold_pct=redis_config.get("subsequence_threshold_pct", 50.0),
            tiebreaker_delta_threshold_pct=redis_config.get("tiebreaker_delta_threshold_pct", 3.0),
            manipulation_filter_enabled=redis_config.get("manipulation_filter_enabled", True),
            manipulation_wick_threshold=redis_config.get("manipulation_wick_threshold", 0.65),
            manipulation_atr_multiplier=redis_config.get("manipulation_atr_multiplier", 3.0),
        )

    def _load_symbols(self) -> List[str]:
        """Load and return list of symbols to analyze."""
        market_config = self._raw_config.get("market", {})
        return market_config.get("symbols", ["BTCUSDT"])

    def _log_initialization(self) -> None:
        """Log service initialization details."""
        self._logger.info("🚀 Direction Service (Service A) initialized")
        self._logger.info(f"   Timeframe: {self._config.timeframe}")
        self._logger.info(f"   Symbols: {len(self._symbols)}")
        self._logger.info(f"   Redis TTL: {self._config.direction_ttl}s")
        self._logger.info(f"   Analysis interval: {self._config.analysis_interval_seconds}s")
        self._logger.info(f"   Direction cascade: {self._config.direction_cascade}")

    # =========================================================================
    # Data Fetching (single responsibility)
    # =========================================================================

    async def _fetch_candles(self, symbol: str, limit: int) -> Optional[pd.DataFrame]:
        """
        Fetch candle data for a symbol.
        
        Args:
            symbol: Trading symbol
            limit: Number of candles to fetch
            
        Returns:
            DataFrame with OHLCV data or None if failed
        """
        try:
            df = await self._api.get_klines(
                pair=symbol,
                interval=self._config.timeframe,
                limit=limit,
            )
            return df
        except Exception as e:
            self._logger.error(f"[{symbol}] Failed to fetch candles: {e}")
            return None

    # =========================================================================
    # Swing Point Detection (single responsibility)
    # =========================================================================

    def _detect_swing_points(self, df: pd.DataFrame, lookback: int) -> SwingData:
        """
        Detect swing highs and lows in the data.
        
        Args:
            df: DataFrame with OHLCV data
            lookback: Number of candles to look back for swing detection
            
        Returns:
            SwingData containing highs and lows
        """
        swing_highs, swing_lows = find_swing_points(
            df,
            lookback=lookback,
            filter_manipulation=self._config.manipulation_filter_enabled,
            manipulation_wick_threshold=self._config.manipulation_wick_threshold,
            manipulation_atr_multiplier=self._config.manipulation_atr_multiplier,
        )
        return SwingData(highs=swing_highs, lows=swing_lows)

    # =========================================================================
    # Direction Analysis (single responsibility)
    # =========================================================================

    def _analyze_direction_from_swings(
        self, df: pd.DataFrame, lookback: int
    ) -> DirectionResult:
        """
        Analyze market direction using Swing Subsequence algorithm.
        
        Args:
            df: DataFrame with OHLCV data
            lookback: Lookback period for swing detection
            
        Returns:
            DirectionResult with direction and filtered swings
        """
        result = analyze_market_structure(
            df,
            lookback=lookback,
            subsequence_threshold_pct=self._config.subsequence_threshold_pct,
            min_swings_required=self._config.min_swings_required,
            tiebreaker_delta_threshold_pct=self._config.tiebreaker_delta_threshold_pct,
            filter_manipulation=self._config.manipulation_filter_enabled,
            manipulation_wick_threshold=self._config.manipulation_wick_threshold,
            manipulation_atr_multiplier=self._config.manipulation_atr_multiplier,
        )

        direction = result["direction"]
        swing_highs = result["swing_highs"]
        swing_lows = result["swing_lows"]
        reason = result.get("reason", "")
        tiebreaker_inconclusive = result.get("tiebreaker_inconclusive", False)

        # Filter swings based on direction
        filtered_highs, filtered_lows = self._filter_swings_by_direction(
            df, swing_highs, swing_lows, direction
        )

        return DirectionResult(
            direction=direction,
            filtered_highs=filtered_highs,
            filtered_lows=filtered_lows,
            tiebreaker_inconclusive=tiebreaker_inconclusive,
            reason=reason,
            candles_analyzed=len(df),
        )

    def _filter_swings_by_direction(
        self,
        df: pd.DataFrame,
        swing_highs: List[Tuple[int, float]],
        swing_lows: List[Tuple[int, float]],
        direction: str,
    ) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
        """
        Filter swings based on market direction.
        
        Args:
            df: DataFrame with OHLCV data
            swing_highs: Raw swing highs
            swing_lows: Raw swing lows
            direction: Market direction
            
        Returns:
            Tuple of (filtered_highs, filtered_lows)
        """
        if direction == "bullish":
            return apply_bullish_criteria(df, swing_highs, swing_lows)
        elif direction == "bearish":
            return apply_bearish_criteria(df, swing_highs, swing_lows)
        else:
            return swing_highs, swing_lows

    # =========================================================================
    # Cascade Detection (single responsibility)
    # =========================================================================

    def _run_cascade_detection(
        self, df: pd.DataFrame, symbol: str
    ) -> CascadeResult:
        """
        Run cascading direction detection with multiple configurations.
        
        Tries each configuration in sequence until a clear direction is found.
        
        Args:
            df: DataFrame with OHLCV data
            symbol: Trading symbol (for logging)
            
        Returns:
            CascadeResult with final direction and metadata
        """
        final_result = CascadeResult(
            direction="ranged",
            filtered_highs=[],
            filtered_lows=[],
            cascade_level=0,
            config_used=[],
            df=df,
        )

        for idx, cascade_config in enumerate(self._config.direction_cascade):
            candles_required, lookback = cascade_config

            # Check data availability
            if not self._has_sufficient_data(df, candles_required, symbol, idx):
                continue

            # Get subset of data for this cascade level
            cascade_df = df.tail(candles_required).copy()

            # Check swing point availability
            swings = self._detect_swing_points(cascade_df, lookback)
            if not self._has_sufficient_swings(swings, symbol, idx):
                continue

            # Analyze direction
            result = self._analyze_direction_from_swings(cascade_df, lookback)

            # Log cascade result
            self._log_cascade_result(symbol, idx, cascade_config, result)

            # Check if tiebreaker was inconclusive
            if result.tiebreaker_inconclusive:
                self._logger.info(
                    f"[{symbol}] CASCADE #{idx + 1}: Tiebreaker inconclusive, trying next"
                )
                continue

            # Check if we found a clear direction
            if result.direction in ("bullish", "bearish"):
                return CascadeResult(
                    direction=result.direction,
                    filtered_highs=result.filtered_highs,
                    filtered_lows=result.filtered_lows,
                    cascade_level=idx + 1,
                    config_used=cascade_config,
                    df=cascade_df,
                )

            # Store ranged result in case it's the last cascade
            if idx == len(self._config.direction_cascade) - 1:
                final_result = CascadeResult(
                    direction="ranged",
                    filtered_highs=result.filtered_highs,
                    filtered_lows=result.filtered_lows,
                    cascade_level=idx + 1,
                    config_used=cascade_config,
                    df=cascade_df,
                )

        return final_result

    def _has_sufficient_data(
        self, df: pd.DataFrame, required: int, symbol: str, cascade_idx: int
    ) -> bool:
        """Check if DataFrame has sufficient data for cascade level."""
        if len(df) < required:
            self._logger.warning(
                f"[{symbol}] CASCADE #{cascade_idx + 1}: Insufficient data "
                f"({len(df)} < {required})"
            )
            return False
        return True

    def _has_sufficient_swings(
        self, swings: SwingData, symbol: str, cascade_idx: int
    ) -> bool:
        """Check if swing data has sufficient points for analysis."""
        if len(swings.highs) < 2 or len(swings.lows) < 2:
            self._logger.info(
                f"[{symbol}] CASCADE #{cascade_idx + 1}: Insufficient swings "
                f"(highs={len(swings.highs)}, lows={len(swings.lows)})"
            )
            return False
        return True

    def _log_cascade_result(
        self,
        symbol: str,
        cascade_idx: int,
        config: List[int],
        result: DirectionResult,
    ) -> None:
        """Log the result of a cascade level."""
        candles, lookback = config
        self._logger.info(
            f"[{symbol}] CASCADE #{cascade_idx + 1} [{candles}, {lookback}]: "
            f"{result.direction.upper()}"
        )

    # =========================================================================
    # Redis Publishing (single responsibility)
    # =========================================================================

    async def _publish_direction(
        self,
        symbol: str,
        cascade_result: CascadeResult,
    ) -> None:
        """
        Publish direction data to Redis.
        
        Args:
            symbol: Trading symbol
            cascade_result: Result from cascade detection
        """
        try:
            direction_data = self._build_direction_data(symbol, cascade_result)
            await self._store_in_redis(symbol, direction_data)
            self._logger.info(
                f"📤 [{symbol}] Published: {cascade_result.direction.upper()} "
                f"(TTL: {self._config.direction_ttl}s)"
            )
        except Exception as e:
            self._logger.error(f"[{symbol}] Failed to publish direction: {e}")

    def _build_direction_data(
        self, symbol: str, cascade_result: CascadeResult
    ) -> dict:
        """Build direction data dictionary for Redis."""
        df = cascade_result.df
        
        highs_dict = [
            {"index": idx, "price": float(price)}
            for idx, price in cascade_result.filtered_highs
        ]
        lows_dict = [
            {"index": idx, "price": float(price)}
            for idx, price in cascade_result.filtered_lows
        ]

        return {
            "symbol": symbol,
            "direction": cascade_result.direction,
            "timestamp": datetime.now().isoformat(),
            "timeframe": self._config.timeframe,
            "candles_analyzed": len(df),
            "filtered_highs": highs_dict,
            "filtered_lows": lows_dict,
            "last_candle": self._build_candle_data(df.iloc[-1], df.index[-1]),
        }

    def _build_candle_data(self, candle: pd.Series, timestamp) -> dict:
        """Build candle data dictionary."""
        return {
            "timestamp": str(timestamp),
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "close": float(candle["close"]),
            "volume": float(candle["volume"]),
        }

    async def _store_in_redis(self, symbol: str, data: dict) -> None:
        """Store direction data in Redis."""
        redis_key = get_direction_key(symbol, self._key_prefix)
        json_data = json.dumps(data)
        await self._redis_client.setex(
            redis_key, self._config.direction_ttl, json_data
        )

    # =========================================================================
    # Public Interface Methods
    # =========================================================================

    async def analyze_symbol(self, symbol: str) -> Tuple[str, str]:
        """
        Analyze market direction for a single symbol.
        
        Args:
            symbol: Trading symbol to analyze
            
        Returns:
            Tuple of (symbol, direction)
        """
        try:
            # Calculate required candles
            max_candles = self._get_max_candles_required()
            min_candles = self._get_min_candles_required()

            # Fetch candle data
            df = await self._fetch_candles(symbol, max_candles)
            if df is None or len(df) < min_candles:
                self._logger.warning(
                    f"[{symbol}] Insufficient data "
                    f"(got {len(df) if df is not None else 0}, need {min_candles})"
                )
                return symbol, "error"

            # Run cascade detection
            cascade_result = self._run_cascade_detection(df, symbol)

            # Publish to Redis
            await self._publish_direction(symbol, cascade_result)

            return symbol, cascade_result.direction

        except Exception as e:
            self._logger.error(f"[{symbol}] Analysis error: {e}")
            return symbol, "error"

    def _get_max_candles_required(self) -> int:
        """Get maximum candles required from cascade config."""
        if self._config.direction_cascade:
            return max(cfg[0] for cfg in self._config.direction_cascade)
        return 120

    def _get_min_candles_required(self) -> int:
        """Get minimum candles required from cascade config."""
        if self._config.direction_cascade:
            return min(cfg[0] for cfg in self._config.direction_cascade)
        return 30

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        cycle_id = int(time.time())
        self._logger.info(
            f"🔄 Starting analysis cycle {cycle_id} for {len(self._symbols)} symbols"
        )

        start_time = time.time()
        results = await self._analyze_all_symbols()
        cycle_time = time.time() - start_time

        self._print_cycle_summary(cycle_id, cycle_time, results)

    async def _analyze_all_symbols(self) -> dict:
        """Analyze all symbols in batches."""
        results = {"bullish": [], "bearish": [], "ranged": [], "error": []}
        batch_size = 20

        for i in range(0, len(self._symbols), batch_size):
            batch = self._symbols[i : i + batch_size]
            batch_results = await self._analyze_batch(batch)
            
            for symbol, direction in batch_results:
                if direction in results:
                    results[direction].append(symbol)
                else:
                    results["error"].append(symbol)

        return results

    async def _analyze_batch(self, symbols: List[str]) -> List[Tuple[str, str]]:
        """Analyze a batch of symbols concurrently."""
        tasks = [self.analyze_symbol(symbol) for symbol in symbols]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        processed = []
        for result in results:
            if isinstance(result, Exception):
                self._logger.error(f"Batch exception: {result}")
            elif isinstance(result, tuple):
                processed.append(result)
        
        return processed

    def _print_cycle_summary(
        self, cycle_id: int, cycle_time: float, results: dict
    ) -> None:
        """Print formatted summary of analysis cycle."""
        self._logger.info("")
        self._logger.info("=" * 70)
        self._logger.info(f"📊 CYCLE {cycle_id} SUMMARY - {cycle_time:.2f}s")
        self._logger.info("=" * 70)
        
        total = sum(len(v) for v in results.values())
        self._logger.info(f"   Total: {total}")
        
        for direction, symbols in results.items():
            emoji = {"bullish": "🟢", "bearish": "🔴", "ranged": "🟡", "error": "❌"}
            self._logger.info(f"   {emoji.get(direction, '⚪')} {direction.upper()}: {len(symbols)}")
            
            if symbols:
                for i in range(0, len(symbols), 5):
                    chunk = sorted(symbols)[i : i + 5]
                    self._logger.info(f"      {', '.join(chunk)}")
        
        self._logger.info("=" * 70)

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the direction service continuously.
        
        Args:
            interval_seconds: Seconds between cycles (uses config if None)
        """
        if interval_seconds is None:
            interval_seconds = self._config.analysis_interval_seconds

        self._logger.info("🎯 Starting Direction Service (Service A)")
        self._logger.info(f"   Interval: {interval_seconds}s ({interval_seconds // 60}min)")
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
    """Main entry point for Service A."""
    try:
        service = DirectionService()
        await service.run_service()
    except Exception as e:
        print(f"Failed to start Direction Service: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
