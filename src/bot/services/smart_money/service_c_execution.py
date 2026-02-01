"""
Service C: Execution Service
Smart Money Concept - Step 3

Monitors POI zones from Service B and executes trades when patterns form.

Architecture:
- ExecutionServiceInterface: Abstract base class defining the contract
- ExecutionService: Implementation class
- Single responsibility methods for each operation

Key Features:
- Pattern detection: Swing Point, Breakout Candle
- Risk management: Zone-based SL, adaptive TP multipliers
- Trade execution with MongoDB persistence
"""

import asyncio
import logging
import os
import sys
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from dotenv import load_dotenv


# =============================================================================
# Enums
# =============================================================================


class TradeDirection(str, Enum):
    """Trade direction enum."""

    LONG = "long"
    SHORT = "short"

    def __str__(self) -> str:
        return self.value


class OrderType(str, Enum):
    """Order type enum."""

    MARKET = "market"
    LIMIT = "limit"

    def __str__(self) -> str:
        return self.value


class SLType(str, Enum):
    """Stop loss type enum."""

    BEHIND_CANDLE = "behind_candle"
    LIQUIDITY_ZONE = "liquidity_zone"

    def __str__(self) -> str:
        return self.value


class PatternType(str, Enum):
    """Pattern type enum."""

    SWING_POINT = "swing_point"
    BREAKOUT_CANDLE = "breakout_candle"
    DISPLACEMENT = "displacement"

    def __str__(self) -> str:
        return self.value


class MarketBias(str, Enum):
    """Market bias/direction enum."""

    BULLISH = "bullish"
    BEARISH = "bearish"
    RANGED = "ranged"

    def __str__(self) -> str:
        return self.value


# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

from bot.repository.mongodb_storage import get_mongodb_storage  # noqa: E402
from bot.core.config_loader import load_config  # noqa: E402
from bot.repository.redis_storage import RedisRepository  # noqa: E402
from bot.core.technical_indicators import calculate_atr  # noqa: E402
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class ExecutionConfig:
    """Configuration for execution service."""

    # General settings
    timeframe: str
    execution_ttl: int
    analysis_interval_seconds: int
    candles_required: int
    analysis_candles: int
    pattern_detection_lookback: int

    # Swing point settings
    swing_point_enabled: bool
    strong_wick_ratio: float
    wick_respect_candles: int
    wick_respect_ratio: float
    # Separate wick respect ratio for candles AFTER Candle A (Step 3).
    # If not set, defaults to wick_respect_ratio.
    wick_respect_ratio_after: float
    wick_respect_tolerance: float
    zone_breakout_confirmation_enabled: bool
    # Additional confirmation: within next P candles after Candle A, at least one candle must
    # close beyond Candle A (bullish: close > candle_a.high, bearish: close < candle_a.low).
    # Set to 0 to disable this confirmation.
    swing_point_confirmation_candles: int

    # Breakout candle settings
    breakout_candle_enabled: bool
    breakout_candle_scan_candles: int
    breakout_candle_atr_period: int
    breakout_candle_atr_multiplier: float
    breakout_candle_min_body_ratio: float
    breakout_candle_respect_candles: int
    # Breakout zone invalidation: if after a breakout candle forms, price retraces
    # into the breakout candle body beyond this % threshold, zone is treated as invalid.
    # Example: 0.50 means "invalidate if retrace goes past the midpoint of the body".
    breakout_body_invalidation_pct: float

    # SL/TP settings
    sl_type: SLType
    sl_buffer_percent: float
    confirmation_margin_percent: float
    trade_amount_usdt: float

    # Risk management
    tp_multiplier_bullish: float
    tp_multiplier_bearish: float
    tp_multiplier_ranged: float
    adaptive_tp_enabled: bool
    adaptive_tp_atr_period: int
    adaptive_tp_max_sl_distance_pct_cap: float
    adaptive_tp_min_sl_distance_pct: float
    skip_if_sl_exceeds_cap: bool
    adaptive_tp_default: float
    adaptive_tp_brackets: List[Dict] = field(default_factory=list)
    tp_multiplier_by_pattern: Dict = field(default_factory=dict)

    # Market direction filters
    trade_bullish_markets: bool = True
    trade_bearish_markets: bool = True
    trade_ranged_markets: bool = True

    # Displacement entry settings
    displacement_entry_enabled: bool = False
    displacement_lookback_candles: int = 20
    displacement_max_wick_pct: float = 0.20
    displacement_atr_period: int = 14
    displacement_atr_multiplier: float = 2.0
    displacement_rejection_pct: float = 0.50
    displacement_signal_min_wick_pct: float = 0.30  # Min wick size for signal candle
    displacement_zone_penetration_pct: float = (
        0.50  # Wick must penetrate this % into zone
    )

    # Order type settings
    order_type: OrderType = OrderType.MARKET
    limit_entry_displacement_pct: float = 0.60
    limit_entry_swing_point_pct: float = 0.50
    limit_entry_breakout_pct: float = 0.50


@dataclass
class PatternResult:
    """Result of pattern detection."""

    direction: TradeDirection
    pattern_type: PatternType
    pattern_sl_price: float
    pattern_candle: Dict
    swing_candle: Optional[Dict] = None
    tp_multiplier_override: Optional[float] = None
    tp_multiplier_source: str = "fixed"
    force_sl_type: Optional[SLType] = None


@dataclass
class TradeResult:
    """Result of trade execution."""

    symbol: str
    success: bool
    direction: Optional[str] = None
    entry_price: Optional[float] = None
    sl_price: Optional[float] = None
    tp_price: Optional[float] = None
    quantity: Optional[float] = None
    error: Optional[str] = None


# =============================================================================
# Abstract Interface
# =============================================================================


class ExecutionServiceInterface(ABC):
    """Abstract interface for Execution Service."""

    @abstractmethod
    async def analyze_symbol(self, symbol: str) -> Optional[TradeResult]:
        """Analyze and execute trades for a single symbol."""
        pass

    @abstractmethod
    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle."""
        pass

    @abstractmethod
    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """Run the execution service continuously."""
        pass


# =============================================================================
# Implementation
# =============================================================================


class ExecutionService(ExecutionServiceInterface):
    """
    Service C: Execution Service

    Monitors POI zones and executes trades when reversal patterns form.
    """

    def __init__(self, config_path: Optional[str] = None):
        """Initialize the Execution Service."""
        if config_path is None:
            config_path = str(project_root / "configs" / "service_c.yaml")

        self._config_path = config_path
        self._raw_config = self._load_yaml_config(config_path)

        self._logger = self._setup_logger()
        self._redis = self._setup_redis()
        self._api = self._setup_api()
        self._config = self._parse_execution_config()
        self._symbols = self._load_symbols()

        # MongoDB (lazy initialization)
        self._mongodb_storage = None
        self._mongodb_enabled = self._raw_config.get("mongodb", {}).get(
            "enabled", False
        )

        self._log_initialization()

    # =========================================================================
    # Initialization Methods
    # =========================================================================

    def _load_yaml_config(self, config_path: str) -> dict:
        """Load raw YAML configuration file (supports shared+service split)."""
        return load_config(config_path)

    def _setup_logger(self) -> logging.Logger:
        """Setup and return logger instance."""
        logger = logging.getLogger("service_c_execution")
        logger.setLevel(logging.DEBUG)

        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        # File handler with rotation
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "service_c_execution.log",
            maxBytes=100 * 1024 * 1024,
            backupCount=5,
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        return logger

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

    def _parse_execution_config(self) -> ExecutionConfig:
        """Parse and return execution-specific configuration."""
        redis_config = self._raw_config.get("redis", {})
        smc_config = self._raw_config.get("strategy", {}).get(
            "smart_money_execution", {}
        )
        risk_config = self._raw_config.get("risk_management", {})
        adaptive_cfg = risk_config.get("adaptive_tp_multiplier", {})

        raw_brackets = adaptive_cfg.get("brackets", [])
        sorted_brackets = sorted(
            raw_brackets, key=lambda b: float(b.get("max_sl_distance_pct", 0))
        )

        return ExecutionConfig(
            timeframe=smc_config.get("execution_timeframe", "15m"),
            execution_ttl=3600,
            analysis_interval_seconds=redis_config.get(
                "execution_interval_seconds", 60
            ),
            candles_required=smc_config.get("candles_required", 15),
            analysis_candles=smc_config.get("analysis_candles", 10),
            pattern_detection_lookback=smc_config.get("pattern_detection_lookback", 4),
            swing_point_enabled=smc_config.get("swing_point_enabled", True),
            strong_wick_ratio=smc_config.get("strong_wick_ratio", 0.3),
            wick_respect_candles=smc_config.get("wick_respect_candles", 10),
            wick_respect_ratio=smc_config.get("wick_respect_ratio", 0.5),
            wick_respect_ratio_after=smc_config.get(
                "wick_respect_ratio_after",
                smc_config.get("wick_respect_ratio", 0.5),
            ),
            wick_respect_tolerance=smc_config.get("wick_respect_tolerance", 0.002),
            zone_breakout_confirmation_enabled=smc_config.get(
                "zone_breakout_confirmation_enabled", True
            ),
            swing_point_confirmation_candles=int(
                smc_config.get("swing_point_confirmation_candles", 0)
            ),
            breakout_candle_enabled=smc_config.get("breakout_candle_enabled", False),
            breakout_candle_scan_candles=smc_config.get(
                "breakout_candle_scan_candles", 2
            ),
            breakout_candle_atr_period=smc_config.get("breakout_candle_atr_period", 14),
            breakout_candle_atr_multiplier=float(
                smc_config.get("breakout_candle_atr_multiplier", 2.0)
            ),
            breakout_candle_min_body_ratio=float(
                smc_config.get("breakout_candle_min_body_ratio", 0.8)
            ),
            breakout_candle_respect_candles=int(
                smc_config.get("breakout_candle_respect_candles", 5)
            ),
            breakout_body_invalidation_pct=float(
                smc_config.get("breakout_body_invalidation_pct", 0.50)
            ),
            sl_type=SLType(smc_config.get("sl_type", "behind_candle")),
            sl_buffer_percent=smc_config.get("sl_buffer_percent", 0.002),
            confirmation_margin_percent=smc_config.get(
                "confirmation_margin_percent", 0.0015
            ),
            trade_amount_usdt=smc_config.get("trade_amount_usdt", 10.0),
            tp_multiplier_bullish=risk_config.get("tp_multiplier_bullish", 1.3),
            tp_multiplier_bearish=risk_config.get("tp_multiplier_bearish", 1.3),
            tp_multiplier_ranged=risk_config.get("tp_multiplier_ranged", 1.0),
            adaptive_tp_enabled=adaptive_cfg.get("enabled", False),
            adaptive_tp_atr_period=adaptive_cfg.get("atr_period", 14),
            adaptive_tp_max_sl_distance_pct_cap=float(
                adaptive_cfg.get("max_sl_distance_pct_cap", 0.85)
            ),
            adaptive_tp_min_sl_distance_pct=float(
                adaptive_cfg.get("min_sl_distance_pct", 0.0)
            ),
            skip_if_sl_exceeds_cap=adaptive_cfg.get("skip_if_sl_exceeds_cap", False),
            adaptive_tp_default=adaptive_cfg.get("default_multiplier", 1.3),
            adaptive_tp_brackets=sorted_brackets,
            tp_multiplier_by_pattern=risk_config.get("tp_multiplier_by_pattern", {}),
            trade_bullish_markets=smc_config.get("trade_bullish_markets", True),
            trade_bearish_markets=smc_config.get("trade_bearish_markets", True),
            trade_ranged_markets=smc_config.get("trade_ranged_markets", True),
            # Displacement entry
            displacement_entry_enabled=smc_config.get(
                "displacement_entry_enabled", False
            ),
            displacement_lookback_candles=int(
                smc_config.get("displacement_lookback_candles", 20)
            ),
            displacement_max_wick_pct=float(
                smc_config.get("displacement_max_wick_pct", 0.20)
            ),
            displacement_atr_period=int(smc_config.get("displacement_atr_period", 14)),
            displacement_atr_multiplier=float(
                smc_config.get("displacement_atr_multiplier", 2.0)
            ),
            displacement_rejection_pct=float(
                smc_config.get("displacement_rejection_pct", 0.50)
            ),
            displacement_signal_min_wick_pct=float(
                smc_config.get("displacement_signal_min_wick_pct", 0.30)
            ),
            displacement_zone_penetration_pct=float(
                smc_config.get("displacement_zone_penetration_pct", 0.50)
            ),
            # Order type settings
            order_type=OrderType(smc_config.get("order_type", "market").lower()),
            limit_entry_displacement_pct=float(
                smc_config.get("limit_entry_displacement_pct", 0.60)
            ),
            limit_entry_swing_point_pct=float(
                smc_config.get("limit_entry_swing_point_pct", 0.50)
            ),
            limit_entry_breakout_pct=float(
                smc_config.get("limit_entry_breakout_pct", 0.50)
            ),
        )

    def _load_symbols(self) -> List[str]:
        """Load and return list of symbols."""
        market_config = self._raw_config.get("market", {})
        return market_config.get("symbols", [])

    def _log_initialization(self) -> None:
        """Log service initialization details."""
        self._logger.info("🚀 Execution Service (Service C) initialized")
        self._logger.info(f"   Timeframe: {self._config.timeframe}")
        self._logger.info(f"   Symbols: {len(self._symbols)}")
        self._logger.info(
            f"   Analysis interval: {self._config.analysis_interval_seconds}s"
        )
        self._logger.info(
            f"   Swing Point: {'enabled' if self._config.swing_point_enabled else 'disabled'}"
        )
        self._logger.info(
            f"   Breakout Candle: {'enabled' if self._config.breakout_candle_enabled else 'disabled'}"
        )
        self._logger.info(
            f"   Displacement Entry: {'enabled' if self._config.displacement_entry_enabled else 'disabled'}"
        )
        self._logger.info(f"   Order Type: {self._config.order_type.upper()}")
        bullish = "✅" if self._config.trade_bullish_markets else "❌"
        bearish = "✅" if self._config.trade_bearish_markets else "❌"
        ranged = "✅" if self._config.trade_ranged_markets else "❌"
        self._logger.info(
            f"   Markets: Bullish={bullish}, Bearish={bearish}, Ranged={ranged}"
        )

    # =========================================================================
    # Data Fetching
    # =========================================================================

    async def _fetch_candles(self, symbol: str) -> Optional[pd.DataFrame]:
        """Fetch candle data for pattern detection."""
        try:
            df = await self._api.get_klines(
                pair=symbol,
                interval=self._config.timeframe,
                limit=self._config.candles_required,
            )
            if df is not None:
                df.attrs["symbol"] = symbol
            return df
        except Exception as e:
            self._logger.error(f"[{symbol}] Failed to fetch candles: {e}")
            return None

    async def _get_liquidation_zones(self, symbol: str) -> Optional[Dict]:
        """Get liquidation zone data from Redis."""
        try:
            return await self._redis.get_liquidation(symbol)
        except Exception as e:
            self._logger.error(f"[{symbol}] Error getting liquidation zones: {e}")
            return None

    async def _get_direction_data(self, symbol: str) -> Optional[Dict]:
        """Get direction data from Redis."""
        try:
            return await self._redis.get_direction(symbol)
        except Exception as e:
            self._logger.error(f"[{symbol}] Error getting direction data: {e}")
            return None

    async def _get_current_price(self, symbol: str) -> Optional[float]:
        """Get current price from API."""
        try:
            ticker_data = await self._api.get_ticker(symbol)
            if ticker_data and "last_price" in ticker_data:
                return float(ticker_data["last_price"])
            return None
        except Exception as e:
            self._logger.warning(f"[{symbol}] Failed to get price: {e}")
            return None

    async def _get_active_symbols(self) -> List[str]:
        """Get symbols that have POI zones from Service B."""
        try:
            symbols = await self._redis.get_active_liquidation_symbols()

            active_symbols = []
            for symbol in symbols:
                zone_data = await self._redis.get_liquidation(symbol)
                if zone_data:
                    zones = zone_data.get("liquidation_zones", [])
                    if zones:
                        active_symbols.append(symbol)

            return active_symbols
        except Exception as e:
            self._logger.error(f"Error getting active symbols: {e}")
            return []

    # =========================================================================
    # TP Multiplier Calculation
    # =========================================================================

    def _get_tp_multiplier(self, direction: str) -> float:
        """Get TP multiplier based on market direction."""
        direction_lower = direction.lower()
        if direction_lower == "bullish":
            return self._config.tp_multiplier_bullish
        elif direction_lower == "bearish":
            return self._config.tp_multiplier_bearish
        return self._config.tp_multiplier_ranged

    def _get_adaptive_tp_multiplier(
        self, sl_distance: float, entry_price: float
    ) -> Tuple[float, float]:
        """Get adaptive TP multiplier from SL distance % of entry."""
        if not self._config.adaptive_tp_brackets or entry_price <= 0:
            return (self._config.adaptive_tp_default, 0.0)

        distance_pct = (sl_distance / entry_price) * 100
        cap = self._config.adaptive_tp_max_sl_distance_pct_cap
        distance_pct_used = min(distance_pct, cap) if cap > 0 else distance_pct

        for b in self._config.adaptive_tp_brackets:
            max_pct = float(b.get("max_sl_distance_pct", 0))
            if distance_pct_used < max_pct:
                return (
                    float(b.get("tp_multiplier", self._config.adaptive_tp_default)),
                    distance_pct_used,
                )

        return (self._config.adaptive_tp_default, distance_pct_used)

    def _get_pattern_tp_multiplier(
        self, pattern_type: str, sl_distance: float, entry_price: float
    ) -> Tuple[float, float, str]:
        """Get TP multiplier for a specific pattern."""
        if entry_price <= 0:
            return (self._config.adaptive_tp_default, 0.0, "fixed")

        distance_pct = (sl_distance / entry_price) * 100
        cap = self._config.adaptive_tp_max_sl_distance_pct_cap
        distance_pct_used = min(distance_pct, cap) if cap > 0 else distance_pct

        cfg = self._config.tp_multiplier_by_pattern.get(pattern_type)
        if isinstance(cfg, dict) and cfg.get("enabled", False):
            default_mult = float(
                cfg.get("default_multiplier", self._config.adaptive_tp_default)
            )
            brackets = cfg.get("brackets", [])
            if isinstance(brackets, list):
                brackets_sorted = sorted(
                    brackets, key=lambda b: float(b.get("max_sl_distance_pct", 0))
                )
                for b in brackets_sorted:
                    max_pct = float(b.get("max_sl_distance_pct", 0))
                    if distance_pct_used < max_pct:
                        return (
                            float(b.get("tp_multiplier", default_mult)),
                            distance_pct_used,
                            f"adaptive:{pattern_type}",
                        )
            return (default_mult, distance_pct_used, f"adaptive:{pattern_type}")

        if self._config.adaptive_tp_enabled:
            m, used = self._get_adaptive_tp_multiplier(sl_distance, entry_price)
            return (m, used, "adaptive")

        return (0.0, distance_pct_used, "fixed")

    # =========================================================================
    # ATR Calculation
    # =========================================================================

    def _calculate_range_atr(self, df: pd.DataFrame, period: int) -> float:
        """Calculate ATR using core technical indicator function."""
        return calculate_atr(df, period)

    # =========================================================================
    # Pattern Detection: Swing Point
    # =========================================================================

    def _check_swing_point_pattern(
        self,
        candle_a: pd.Series,
        direction: str,
        df: pd.DataFrame,
        symbol: str,
        poi_low: float,
        poi_high: float,
    ) -> Optional[Dict]:
        """Check if Candle A forms a valid swing point pattern."""
        loc = df.index.get_loc(candle_a.name)
        candle_a_idx = int(loc.start) if isinstance(loc, slice) else int(loc)
        candle_range = float(candle_a["high"]) - float(candle_a["low"])

        if candle_range == 0:
            return None

        if direction == "bullish":
            return self._check_bullish_swing_point(
                candle_a, candle_a_idx, candle_range, df, symbol, poi_low, poi_high
            )
        elif direction == "bearish":
            return self._check_bearish_swing_point(
                candle_a, candle_a_idx, candle_range, df, symbol, poi_low, poi_high
            )

        return None

    def _check_bullish_swing_point(
        self,
        candle_a: pd.Series,
        candle_a_idx: int,
        candle_range: float,
        df: pd.DataFrame,
        symbol: str,
        poi_low: float,
        poi_high: float,
    ) -> Optional[Dict]:
        """Check bullish swing point pattern."""
        candle_time = str(candle_a.name)

        # Step 1a: Strong wick validation
        lower_wick = min(float(candle_a["open"]), float(candle_a["close"])) - float(
            candle_a["low"]
        )
        lower_wick_ratio = lower_wick / candle_range

        if lower_wick_ratio < self._config.strong_wick_ratio:
            self._logger.debug(
                f"[{symbol}] Swing candle {candle_time}: wick ratio {lower_wick_ratio:.2f} < {self._config.strong_wick_ratio}"
            )
            return None

        # Step 1b: Zone overlap
        if not (candle_a["low"] <= poi_high and candle_a["high"] >= poi_low):
            self._logger.debug(f"[{symbol}] Swing candle {candle_time}: not in zone")
            return None

        self._logger.debug(
            f"[{symbol}] Swing candle {candle_time}: ✓ wick ratio {lower_wick_ratio:.2f}, ✓ in zone"
        )

        # Step 2: Previous candles respect
        tolerance = self._config.wick_respect_tolerance
        wick_respect_level_prev = candle_a["low"] + (
            lower_wick * self._config.wick_respect_ratio
        )
        effective_level_prev = wick_respect_level_prev * (1 - tolerance)

        lookback_start = max(0, candle_a_idx - self._config.wick_respect_candles)
        for check_idx in range(lookback_start, candle_a_idx):
            if df.iloc[check_idx]["low"] < effective_level_prev:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: previous candle breached level"
                )
                return None

        # Step 3: Failed auction - subsequent candles respect
        wick_respect_level_after = candle_a["low"] + (
            lower_wick * self._config.wick_respect_ratio_after
        )
        effective_level_after = wick_respect_level_after * (1 - tolerance)
        for check_idx in range(candle_a_idx + 1, len(df)):
            if df.iloc[check_idx]["low"] < effective_level_after:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: subsequent candle breached level"
                )
                return None

        # Step 3b: Additional confirmation within next P candles after Candle A
        p = int(self._config.swing_point_confirmation_candles or 0)
        if p > 0:
            end_idx = min(len(df) - 1, candle_a_idx + p)
            confirmed = False
            for check_idx in range(candle_a_idx + 1, end_idx + 1):
                if df.iloc[check_idx]["close"] > candle_a["high"]:
                    confirmed = True
                    break
            if not confirmed:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: confirmation close not found within next {p} candles"
                )
                return None

        # Step 4: Zone breakout confirmation
        latest_candle = df.iloc[-1]
        if self._config.zone_breakout_confirmation_enabled:
            if latest_candle["close"] <= poi_high:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: zone breakout not confirmed"
                )
                return None

        self._logger.info(
            f"[{symbol}] ✅ BULLISH SWING POINT @ {candle_time} | Low: {candle_a['low']:.6f}"
        )
        return {
            "direction": TradeDirection.LONG.value,
            "pattern_type": PatternType.SWING_POINT.value,
            "pattern_sl_price": candle_a["low"],
            "swing_candle": self._candle_to_dict(candle_a),
            "pattern_candle": self._candle_to_dict(latest_candle),
        }

    def _check_bearish_swing_point(
        self,
        candle_a: pd.Series,
        candle_a_idx: int,
        candle_range: float,
        df: pd.DataFrame,
        symbol: str,
        poi_low: float,
        poi_high: float,
    ) -> Optional[Dict]:
        """Check bearish swing point pattern."""
        candle_time = str(candle_a.name)

        # Step 1a: Strong wick validation
        upper_wick = float(candle_a["high"]) - max(
            float(candle_a["open"]), float(candle_a["close"])
        )
        upper_wick_ratio = upper_wick / candle_range

        if upper_wick_ratio < self._config.strong_wick_ratio:
            self._logger.debug(
                f"[{symbol}] Swing candle {candle_time}: wick ratio {upper_wick_ratio:.2f} < {self._config.strong_wick_ratio}"
            )
            return None

        # Step 1b: Zone overlap
        if not (candle_a["low"] <= poi_high and candle_a["high"] >= poi_low):
            self._logger.debug(f"[{symbol}] Swing candle {candle_time}: not in zone")
            return None

        self._logger.debug(
            f"[{symbol}] Swing candle {candle_time}: ✓ wick ratio {upper_wick_ratio:.2f}, ✓ in zone"
        )

        # Step 2: Previous candles respect
        tolerance = self._config.wick_respect_tolerance
        wick_respect_level_prev = candle_a["high"] - (
            upper_wick * self._config.wick_respect_ratio
        )
        effective_level_prev = wick_respect_level_prev * (1 + tolerance)

        lookback_start = max(0, candle_a_idx - self._config.wick_respect_candles)
        for check_idx in range(lookback_start, candle_a_idx):
            if df.iloc[check_idx]["high"] > effective_level_prev:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: previous candle breached level"
                )
                return None

        # Step 3: Failed auction - subsequent candles respect
        wick_respect_level_after = candle_a["high"] - (
            upper_wick * self._config.wick_respect_ratio_after
        )
        effective_level_after = wick_respect_level_after * (1 + tolerance)
        for check_idx in range(candle_a_idx + 1, len(df)):
            if df.iloc[check_idx]["high"] > effective_level_after:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: subsequent candle breached level"
                )
                return None

        # Step 3b: Additional confirmation within next P candles after Candle A
        p = int(self._config.swing_point_confirmation_candles or 0)
        if p > 0:
            end_idx = min(len(df) - 1, candle_a_idx + p)
            confirmed = False
            for check_idx in range(candle_a_idx + 1, end_idx + 1):
                if df.iloc[check_idx]["close"] < candle_a["low"]:
                    confirmed = True
                    break
            if not confirmed:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: confirmation close not found within next {p} candles"
                )
                return None

        # Step 4: Zone breakout confirmation
        latest_candle = df.iloc[-1]
        if self._config.zone_breakout_confirmation_enabled:
            if latest_candle["close"] >= poi_low:
                self._logger.debug(
                    f"[{symbol}] Swing candle {candle_time}: zone breakout not confirmed"
                )
                return None

        self._logger.info(
            f"[{symbol}] ✅ BEARISH SWING POINT @ {candle_time} | High: {candle_a['high']:.6f}"
        )
        return {
            "direction": TradeDirection.SHORT.value,
            "pattern_type": PatternType.SWING_POINT.value,
            "pattern_sl_price": candle_a["high"],
            "swing_candle": self._candle_to_dict(candle_a),
            "pattern_candle": self._candle_to_dict(latest_candle),
        }

    def _candle_to_dict(self, candle: pd.Series) -> Dict:
        """Convert candle Series to dict."""
        volume = candle.get("volume")
        return {
            "timestamp": str(candle.name),
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "close": float(candle["close"]),
            "volume": float(volume) if volume is not None else 0.0,
        }

    def _detect_reversal_pattern_in_zone(
        self,
        df: pd.DataFrame,
        direction: str,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """Detect swing point pattern within a POI zone."""
        if len(df) < 8:
            return None

        try:
            lookback_candles = df.iloc[
                -(self._config.pattern_detection_lookback + 1) : -2
            ]

            for i in range(len(lookback_candles)):
                candle_a = lookback_candles.iloc[i]

                # Check if candle touches zone
                candle_in_zone = (
                    poi_low <= candle_a["low"] <= poi_high
                    or poi_low <= candle_a["high"] <= poi_high
                    or (candle_a["low"] <= poi_low and candle_a["high"] >= poi_high)
                )

                if candle_in_zone:
                    pattern_result = self._check_swing_point_pattern(
                        candle_a, direction, df, symbol, poi_low, poi_high
                    )
                    if pattern_result:
                        return pattern_result

            return None
        except Exception as e:
            self._logger.debug(f"Error detecting swing point pattern: {e}")
            return None

    # =========================================================================
    # Pattern Detection: Breakout Candle
    # =========================================================================

    def _detect_breakout_candle_in_zone(
        self,
        df: pd.DataFrame,
        market_direction: MarketBias,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """Detect breakout candle pattern in zone."""
        if not self._config.breakout_candle_enabled:
            return None

        if df is None or len(df) < 3:
            return None

        try:
            closed_df = df.iloc[:-1]
            if len(closed_df) < 1:
                return None

            scan_n = max(1, self._config.breakout_candle_scan_candles)
            candles_to_scan = closed_df.tail(scan_n)

            for rel_idx in range(len(candles_to_scan) - 1, -1, -1):
                candle = candles_to_scan.iloc[rel_idx]
                result = self._check_breakout_candle(
                    candle,
                    closed_df,
                    market_direction,
                    poi_low,
                    poi_high,
                    symbol,
                )
                if result:
                    return result

            return None
        except Exception as e:
            self._logger.error(f"[{symbol}] Error in BreakoutCandle detection: {e}")
            return None

    def _extract_candle_data(self, candle: pd.Series) -> Dict[str, Any]:
        """Extract OHLC data from candle Series."""
        return {
            "time": str(candle.name),
            "open": float(candle["open"]),
            "close": float(candle["close"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "range": float(candle["high"]) - float(candle["low"]),
            "body": abs(float(candle["close"]) - float(candle["open"])),
            "is_bullish": float(candle["close"]) > float(candle["open"]),
            "is_bearish": float(candle["close"]) < float(candle["open"]),
        }

    def _validate_breakout_atr(
        self,
        candle_range: float,
        closed_df: pd.DataFrame,
        symbol: str,
        candle_time: str,
    ) -> bool:
        """Validate candle range meets ATR requirement."""
        range_atr = self._calculate_range_atr(
            closed_df, self._config.breakout_candle_atr_period
        )
        min_range_required = range_atr * self._config.breakout_candle_atr_multiplier

        if range_atr > 0 and candle_range < min_range_required:
            self._logger.debug(
                f"[{symbol}] Breakout candle {candle_time}: range {candle_range:.6f} < ATR min {min_range_required:.6f}"
            )
            return False
        return True

    def _validate_breakout_body_ratio(
        self, body: float, candle_range: float, symbol: str, candle_time: str
    ) -> bool:
        """Validate candle body ratio meets minimum requirement."""
        if candle_range <= 0:
            return True

        body_ratio = body / candle_range
        if body_ratio < self._config.breakout_candle_min_body_ratio:
            self._logger.debug(
                f"[{symbol}] Breakout candle {candle_time}: body ratio {body_ratio:.2f} < {self._config.breakout_candle_min_body_ratio}"
            )
            return False
        return True

    def _validate_breakout_respect(
        self,
        closed_df: pd.DataFrame,
        closed_idx: int,
        candle_close: float,
        market_direction: MarketBias,
        symbol: str,
        candle_time: str,
    ) -> bool:
        """Validate prior candles respect the breakout level."""
        respect_n = self._config.breakout_candle_respect_candles
        if respect_n <= 0:
            return True

        if closed_idx < respect_n:
            return False

        prior_slice = closed_df.iloc[closed_idx - respect_n : closed_idx]

        if market_direction == MarketBias.BULLISH:
            if (prior_slice["high"] >= candle_close).any():
                self._logger.debug(
                    f"[{symbol}] Breakout candle {candle_time}: prior candles breached close (bullish)"
                )
                return False
        elif market_direction == MarketBias.BEARISH:
            if (prior_slice["low"] <= candle_close).any():
                self._logger.debug(
                    f"[{symbol}] Breakout candle {candle_time}: prior candles breached close (bearish)"
                )
                return False
        return True

    def _validate_breakout_unvisited_body_not_invalidated(
        self,
        candle: pd.Series,
        closed_df: pd.DataFrame,
        closed_idx: int,
        market_direction: MarketBias,
        symbol: str,
        candle_time: str,
    ) -> bool:
        """
        Validate breakout zone is still valid after breakout.

        Invalidate only if a *subsequent closed* candle retraces into the breakout candle's
        *unvisited body zone* by >= breakout_body_invalidation_pct.

        Unvisited body zone:
        - Bullish: [body_bottom .. min(body_top, next_candle.low)]
        - Bearish: [max(body_bottom, next_candle.high) .. body_top]
        """
        inv_pct = float(self._config.breakout_body_invalidation_pct or 0.0)
        if inv_pct <= 0:
            return True

        # Need a "next candle" to cut the body zone, and at least one candle after that
        if closed_idx + 1 >= len(closed_df):
            return True

        body_top = max(float(candle["open"]), float(candle["close"]))
        body_bottom = min(float(candle["open"]), float(candle["close"]))

        next_candle = closed_df.iloc[closed_idx + 1]
        next_high = float(next_candle["high"])
        next_low = float(next_candle["low"])

        if market_direction == MarketBias.BULLISH:
            zone_bottom = body_bottom
            zone_top = min(body_top, next_low)
            zone_size = zone_top - zone_bottom
            if zone_size <= 0:
                return False

            invalidate_level = zone_top - (zone_size * inv_pct)
            subsequent = closed_df.iloc[
                closed_idx + 1 :
            ]  # forming candle excluded by closed_df
            if (subsequent["low"] <= invalidate_level).any():
                self._logger.debug(
                    f"[{symbol}] Breakout candle {candle_time}: invalidated by retrace into unvisited body zone "
                    f"(zone=[{zone_bottom:.6f}-{zone_top:.6f}] inv_level={invalidate_level:.6f} inv_pct={inv_pct:.0%})"
                )
                return False
            return True

        if market_direction == MarketBias.BEARISH:
            zone_top = body_top
            zone_bottom = max(body_bottom, next_high)
            zone_size = zone_top - zone_bottom
            if zone_size <= 0:
                return False

            invalidate_level = zone_bottom + (zone_size * inv_pct)
            subsequent = closed_df.iloc[closed_idx + 1 :]
            if (subsequent["high"] >= invalidate_level).any():
                self._logger.debug(
                    f"[{symbol}] Breakout candle {candle_time}: invalidated by retrace into unvisited body zone "
                    f"(zone=[{zone_bottom:.6f}-{zone_top:.6f}] inv_level={invalidate_level:.6f} inv_pct={inv_pct:.0%})"
                )
                return False
            return True

        return True

    def _validate_zone_touch(
        self, candle_low: float, candle_high: float, poi_low: float, poi_high: float
    ) -> bool:
        """Check if candle touches the POI zone."""
        return candle_low <= poi_high and candle_high >= poi_low

    def _get_candle_index(self, closed_df: pd.DataFrame, candle: pd.Series) -> int:
        """Get the index of a candle in the dataframe."""
        _loc = closed_df.index.get_loc(candle.name)
        return int(_loc.start) if isinstance(_loc, slice) else int(_loc)

    def _build_breakout_result(
        self,
        direction: TradeDirection,
        pattern_candle: Dict,
        sl_price: float,
    ) -> Dict:
        """Build the breakout candle pattern result dictionary."""
        return {
            "direction": direction.value,
            "pattern_type": PatternType.BREAKOUT_CANDLE.value,
            "pattern_candle": pattern_candle,
            "pattern_sl_price": sl_price,
        }

    def _check_breakout_candle(
        self,
        candle: pd.Series,
        closed_df: pd.DataFrame,
        market_direction: MarketBias,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """Check if a candle is a valid breakout candle."""
        # Extract candle data
        data = self._extract_candle_data(candle)
        candle_time = str(data["time"])

        # Validate ATR strength
        if not self._validate_breakout_atr(
            data["range"], closed_df, symbol, candle_time
        ):
            return None

        # Validate body ratio
        if not self._validate_breakout_body_ratio(
            data["body"], data["range"], symbol, candle_time
        ):
            return None

        # Get candle index
        closed_idx = self._get_candle_index(closed_df, candle)

        if not self._validate_breakout_unvisited_body_not_invalidated(
            candle, closed_df, closed_idx, market_direction, symbol, candle_time
        ):
            return None

        # Validate respect filter
        if not self._validate_breakout_respect(
            closed_df, closed_idx, data["close"], market_direction, symbol, candle_time
        ):
            return None

        # Validate zone touch
        if not self._validate_zone_touch(data["low"], data["high"], poi_low, poi_high):
            self._logger.debug(
                f"[{symbol}] Breakout candle {candle_time}: doesn't touch zone"
            )
            return None

        # Get previous candle for SL
        if closed_idx <= 0:
            return None
        prev_candle = closed_df.iloc[closed_idx - 1]
        pattern_candle_dict = self._candle_to_dict(candle)

        # Check for bearish breakout
        if (
            market_direction == MarketBias.BEARISH
            and data["is_bearish"]
            and data["close"] < poi_low
        ):
            self._logger.info(
                f"[{symbol}] ✅ BEARISH BREAKOUT @ {candle_time} | Close: {data['close']:.6f} < Zone: {poi_low:.6f}"
            )
            return self._build_breakout_result(
                TradeDirection.SHORT, pattern_candle_dict, float(prev_candle["high"])
            )

        # Check for bullish breakout
        if (
            market_direction == MarketBias.BULLISH
            and data["is_bullish"]
            and data["close"] > poi_high
        ):
            self._logger.info(
                f"[{symbol}] ✅ BULLISH BREAKOUT @ {candle_time} | Close: {data['close']:.6f} > Zone: {poi_high:.6f}"
            )
            return self._build_breakout_result(
                TradeDirection.LONG, pattern_candle_dict, float(prev_candle["low"])
            )

        return None

    # =========================================================================
    # Pattern Detection: Displacement Entry
    # =========================================================================

    def _find_displacement_candles(
        self,
        df: pd.DataFrame,
        market_direction: str,
        symbol: str,
    ) -> List[Dict]:
        """
        Find displacement candles in the lookback period.

        Displacement candle criteria:
        - Body size >= ATR × displacement_atr_multiplier
        - Wicks <= displacement_max_wick_pct of candle range
        - Direction matches market (bearish candle for bearish market, etc.)
        """
        displacement_candles = []

        if df is None or len(df) < 3:
            return displacement_candles

        closed_df = df.iloc[:-1]  # Exclude current forming candle
        lookback = min(self._config.displacement_lookback_candles, len(closed_df) - 2)

        if lookback < 1:
            return displacement_candles

        # Calculate ATR
        atr = self._calculate_range_atr(closed_df, self._config.displacement_atr_period)
        min_body_size = atr * self._config.displacement_atr_multiplier

        self._logger.debug(
            f"[{symbol}] Displacement: ATR={atr:.6f}, min_body={min_body_size:.6f}"
        )

        # Scan for displacement candles
        # Exclude -2 (last closed candle) - it's too close to the forming signal candle
        # Displacement candles can be from -3 onwards (at least 1 candle gap from signal)
        start_idx = max(0, len(closed_df) - lookback - 1)
        # NOTE: `range(..., end_exclusive)` is end-exclusive, so setting it to
        # `len(closed_df) - 1` means the last index we will ever scan is
        # `len(closed_df) - 2`, i.e. df.iloc[-3]. This guarantees df.iloc[-2]
        # (the candle prior to the forming candle) is NEVER considered a
        # displacement candle.
        end_exclusive = max(start_idx, len(closed_df) - 1)

        for i in range(start_idx, end_exclusive):
            candle = closed_df.iloc[i]
            candle_open = float(candle["open"])
            candle_close = float(candle["close"])
            candle_high = float(candle["high"])
            candle_low = float(candle["low"])
            candle_range = candle_high - candle_low

            if candle_range <= 0:
                continue

            body_size = abs(candle_close - candle_open)
            is_bearish = candle_close < candle_open
            is_bullish = candle_close > candle_open

            # Check direction matches market
            if market_direction == "bearish" and not is_bearish:
                continue
            if market_direction == "bullish" and not is_bullish:
                continue

            # Check body size >= ATR × multiplier
            if body_size < min_body_size:
                continue

            # Check wick sizes
            if is_bearish:
                upper_wick = candle_high - candle_open
                lower_wick = candle_close - candle_low
            else:
                upper_wick = candle_high - candle_close
                lower_wick = candle_open - candle_low

            max_wick_allowed = candle_range * self._config.displacement_max_wick_pct

            if upper_wick > max_wick_allowed or lower_wick > max_wick_allowed:
                self._logger.debug(
                    f"[{symbol}] Displacement candle {i}: wicks too large "
                    f"(upper={upper_wick:.6f}, lower={lower_wick:.6f}, max={max_wick_allowed:.6f})"
                )
                continue

            # Calculate the unvisited zone
            # Zone is the body of displacement candle, minus area covered by next candle's wick
            body_top = max(candle_open, candle_close)
            body_bottom = min(candle_open, candle_close)

            # Check if there's a next candle to adjust the zone
            if i + 1 < len(closed_df):
                next_candle = closed_df.iloc[i + 1]
                next_high = float(next_candle["high"])
                next_low = float(next_candle["low"])

                if is_bearish:
                    # For bearish displacement, zone is above - subtract area covered by next candle's high
                    zone_top = body_top
                    zone_bottom = max(
                        body_bottom, next_high
                    )  # Unvisited area starts above next candle's high
                else:
                    # For bullish displacement, zone is below - subtract area covered by next candle's low
                    zone_bottom = body_bottom
                    zone_top = min(
                        body_top, next_low
                    )  # Unvisited area ends below next candle's low
            else:
                zone_top = body_top
                zone_bottom = body_bottom

            # Only valid if zone has positive size
            if zone_top <= zone_bottom:
                self._logger.debug(
                    f"[{symbol}] Displacement candle {i}: no unvisited zone remaining"
                )
                continue

            displacement_candles.append(
                {
                    "index": i,
                    "candle": self._candle_to_dict(candle),
                    "body_top": body_top,
                    "body_bottom": body_bottom,
                    "zone_top": zone_top,
                    "zone_bottom": zone_bottom,
                    "body_mid": (body_top + body_bottom) / 2,
                    "is_bearish": is_bearish,
                }
            )

            candles_before_signal = (len(df) - 1) - i  # signal is df.iloc[-1]
            self._logger.debug(
                f"[{symbol}] Found displacement candle idx={i} "
                f"(candles_before_signal={candles_before_signal}, must_be>=2) | "
                f"time={str(candle.name)} body={body_size:.6f}, zone=[{zone_bottom:.6f}-{zone_top:.6f}]"
            )

        return displacement_candles

    def _detect_displacement_entry(
        self,
        df: pd.DataFrame,
        market_direction: str,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """
        Detect displacement entry pattern.

        Entry conditions:
        - Found displacement candle(s) with unvisited zones (from -3 onwards)
        - Forming candle (signal candle at -1) wicks into any unvisited zone
        - Signal candle shows rejection (wick >= 30% of range in entry direction)
        - Note: -2 cannot be displacement candle (too close to signal)
        """
        if not self._config.displacement_entry_enabled:
            return None

        if df is None or len(df) < 4:
            return None

        try:
            # Find displacement candles
            displacement_candles = self._find_displacement_candles(
                df, market_direction, symbol
            )

            if not displacement_candles:
                self._logger.debug(f"[{symbol}] No displacement candles found")
                return None

            self._logger.debug(
                f"[{symbol}] Found {len(displacement_candles)} displacement candle(s)"
            )

            # Get the signal candle (forming candle - current/latest)
            # Note: -2 cannot be displacement candle (already excluded in _find_displacement_candles)
            if len(df) < 3:
                return None

            signal_candle = df.iloc[-1]  # Forming candle is the signal candle
            signal_high = float(signal_candle["high"])
            signal_low = float(signal_candle["low"])
            signal_open = float(signal_candle["open"])
            signal_close = float(signal_candle["close"])
            signal_candle_dict = self._candle_to_dict(signal_candle)

            # Calculate signal candle wick sizes
            signal_range = signal_high - signal_low
            if signal_range <= 0:
                return None

            signal_upper_wick = signal_high - max(signal_open, signal_close)
            signal_lower_wick = min(signal_open, signal_close) - signal_low
            min_wick_required = (
                signal_range * self._config.displacement_signal_min_wick_pct
            )

            # Check each displacement zone for entry
            for disp in displacement_candles:
                zone_top = disp["zone_top"]
                zone_bottom = disp["zone_bottom"]
                body_top = disp["body_top"]
                body_bottom = disp["body_bottom"]
                is_bearish = disp["is_bearish"]
                disp_candle = disp["candle"]

                if market_direction == "bearish" and is_bearish:
                    # Check minimum upper wick size for bearish entry
                    if signal_upper_wick < min_wick_required:
                        self._logger.debug(
                            f"[{symbol}] Displacement: upper wick {signal_upper_wick:.6f} < "
                            f"min required {min_wick_required:.6f} ({self._config.displacement_signal_min_wick_pct:.0%})"
                        )
                        continue

                    # Rejection level: must close below this (50% from bottom of body)
                    rejection_level = (
                        body_bottom
                        + (body_top - body_bottom)
                        * self._config.displacement_rejection_pct
                    )

                    # For bearish: signal candle's HIGH (upper wick) must enter the zone
                    wick_entered_zone = (
                        signal_high >= zone_bottom and signal_high <= zone_top
                    )

                    if not wick_entered_zone:
                        # Also check if wick crossed through the zone
                        wick_entered_zone = (
                            signal_high > zone_top and signal_low < zone_top
                        )

                    if wick_entered_zone:
                        # Check zone penetration: wick must penetrate at least X% into the zone
                        zone_height = zone_top - zone_bottom
                        penetration_depth = min(signal_high, zone_top) - zone_bottom
                        penetration_pct = (
                            penetration_depth / zone_height if zone_height > 0 else 0
                        )
                        min_penetration_pct = (
                            self._config.displacement_zone_penetration_pct
                        )

                        if penetration_pct < min_penetration_pct:
                            self._logger.debug(
                                f"[{symbol}] Displacement: zone penetration {penetration_pct:.0%} < "
                                f"min required {min_penetration_pct:.0%}"
                            )
                            continue

                        # Check rejection: close must be below rejection level
                        if signal_close < rejection_level:
                            self._logger.info(
                                f"[{symbol}] ✅ BEARISH DISPLACEMENT ENTRY | "
                                f"Wick high: {signal_high:.6f} entered zone [{zone_bottom:.6f}-{zone_top:.6f}] | "
                                f"Close: {signal_close:.6f} < Rejection: {rejection_level:.6f}"
                            )

                            # SL at top of displacement candle's body
                            pattern_sl = body_top

                            return {
                                "direction": TradeDirection.SHORT.value,
                                "pattern_type": PatternType.DISPLACEMENT.value,
                                "pattern_candle": signal_candle_dict,
                                "swing_candle": disp_candle,
                                "pattern_sl_price": pattern_sl,
                                # Uses adaptive TP from tp_multiplier_by_pattern.displacement
                            }
                        else:
                            self._logger.debug(
                                f"[{symbol}] Displacement: wick entered but close {signal_close:.6f} >= rejection {rejection_level:.6f}"
                            )

                elif market_direction == "bullish" and not is_bearish:
                    # Check minimum lower wick size for bullish entry
                    if signal_lower_wick < min_wick_required:
                        self._logger.debug(
                            f"[{symbol}] Displacement: lower wick {signal_lower_wick:.6f} < "
                            f"min required {min_wick_required:.6f} ({self._config.displacement_signal_min_wick_pct:.0%})"
                        )
                        continue

                    # Rejection level: must close above this (50% from top of body)
                    rejection_level = (
                        body_top
                        - (body_top - body_bottom)
                        * self._config.displacement_rejection_pct
                    )

                    # For bullish: signal candle's LOW (lower wick) must enter the zone
                    wick_entered_zone = (
                        signal_low <= zone_top and signal_low >= zone_bottom
                    )

                    if not wick_entered_zone:
                        # Also check if wick crossed through the zone
                        wick_entered_zone = (
                            signal_low < zone_bottom and signal_high > zone_bottom
                        )

                    if wick_entered_zone:
                        # Check zone penetration: wick must penetrate at least X% into the zone
                        zone_height = zone_top - zone_bottom
                        penetration_depth = zone_top - max(signal_low, zone_bottom)
                        penetration_pct = (
                            penetration_depth / zone_height if zone_height > 0 else 0
                        )
                        min_penetration_pct = (
                            self._config.displacement_zone_penetration_pct
                        )

                        if penetration_pct < min_penetration_pct:
                            self._logger.debug(
                                f"[{symbol}] Displacement: zone penetration {penetration_pct:.0%} < "
                                f"min required {min_penetration_pct:.0%}"
                            )
                            continue

                        # Check rejection: close must be above rejection level
                        if signal_close > rejection_level:
                            self._logger.info(
                                f"[{symbol}] ✅ BULLISH DISPLACEMENT ENTRY | "
                                f"Wick low: {signal_low:.6f} entered zone [{zone_bottom:.6f}-{zone_top:.6f}] | "
                                f"Close: {signal_close:.6f} > Rejection: {rejection_level:.6f}"
                            )

                            # SL at bottom of displacement candle's body
                            pattern_sl = body_bottom

                            return {
                                "direction": TradeDirection.LONG.value,
                                "pattern_type": PatternType.DISPLACEMENT.value,
                                "pattern_candle": signal_candle_dict,
                                "swing_candle": disp_candle,
                                "pattern_sl_price": pattern_sl,
                                # Uses adaptive TP from tp_multiplier_by_pattern.displacement
                            }
                        else:
                            self._logger.debug(
                                f"[{symbol}] Displacement: wick entered but close {signal_close:.6f} <= rejection {rejection_level:.6f}"
                            )

            return None

        except Exception as e:
            self._logger.error(f"[{symbol}] Error in displacement entry detection: {e}")
            return None

    # =========================================================================
    # Limit Order Entry Price Calculation
    # =========================================================================

    def _calculate_limit_entry_displacement(
        self,
        direction: str,
        displacement_candle: Dict,
    ) -> float:
        """
        Calculate limit entry price for displacement pattern.

        Entry at configured percentage into displacement candle body:
        - Bullish (long): 60% from bottom of body (upper portion)
        - Bearish (short): 60% from top of body (lower portion)
        """
        body_top = max(displacement_candle["open"], displacement_candle["close"])
        body_bottom = min(displacement_candle["open"], displacement_candle["close"])
        body_range = body_top - body_bottom

        pct = self._config.limit_entry_displacement_pct

        if direction == "long":
            # For bullish: entry at upper portion (60% from bottom)
            entry_price = body_bottom + (body_range * pct)
        else:
            # For bearish: entry at lower portion (60% from top = 40% from bottom)
            entry_price = body_top - (body_range * pct)

        return entry_price

    def _calculate_limit_entry_swing_point(
        self,
        direction: str,
        signal_candle: Dict,
    ) -> float:
        """
        Calculate limit entry price for swing point pattern.

        Entry at configured percentage into signal candle body (candle next to Candle A):
        - Bullish (long): 50% from bottom of body
        - Bearish (short): 50% from top of body
        """
        body_top = max(signal_candle["open"], signal_candle["close"])
        body_bottom = min(signal_candle["open"], signal_candle["close"])
        body_range = body_top - body_bottom

        pct = self._config.limit_entry_swing_point_pct

        if direction == "long":
            # For bullish: entry at upper portion
            entry_price = body_bottom + (body_range * pct)
        else:
            # For bearish: entry at lower portion
            entry_price = body_top - (body_range * pct)

        return entry_price

    def _calculate_limit_entry_breakout(
        self,
        direction: str,
        breakout_candle: Dict,
    ) -> float:
        """
        Calculate limit entry price for breakout candle pattern.

        Entry at configured percentage into breakout candle body:
        - Bullish (long): 50% from bottom of body
        - Bearish (short): 50% from top of body
        """
        body_top = max(breakout_candle["open"], breakout_candle["close"])
        body_bottom = min(breakout_candle["open"], breakout_candle["close"])
        body_range = body_top - body_bottom

        pct = self._config.limit_entry_breakout_pct

        if direction == "long":
            # For bullish: entry at upper portion
            entry_price = body_bottom + (body_range * pct)
        else:
            # For bearish: entry at lower portion
            entry_price = body_top - (body_range * pct)

        return entry_price

    def _calculate_limit_entry_price(
        self,
        direction: str,
        pattern_type: str,
        trade_data: Dict,
    ) -> Optional[float]:
        """
        Calculate limit entry price based on pattern type.

        Dispatches to pattern-specific calculation methods.
        Returns None if unable to calculate (falls back to market order).
        """
        try:
            if pattern_type == "displacement":
                # Use swing_candle (displacement candle) for entry calculation
                swing_candle = trade_data.get("swing_candle")
                if swing_candle:
                    return self._calculate_limit_entry_displacement(
                        direction, swing_candle
                    )

            elif pattern_type == "swing_point":
                # Use pattern_candle (signal candle next to Candle A) for entry calculation
                pattern_candle = trade_data.get("pattern_candle")
                if pattern_candle:
                    return self._calculate_limit_entry_swing_point(
                        direction, pattern_candle
                    )

            elif pattern_type == "breakout_candle":
                # Use pattern_candle (breakout candle) for entry calculation
                pattern_candle = trade_data.get("pattern_candle")
                if pattern_candle:
                    return self._calculate_limit_entry_breakout(
                        direction, pattern_candle
                    )

            return None

        except Exception as e:
            self._logger.error(f"Error calculating limit entry price: {e}")
            return None

    # =========================================================================
    # SL/TP Calculation (Abstracted with separate methods for each SL type)
    # =========================================================================

    def _calculate_sl_zone_based(
        self,
        direction: str,
        entry_price: float,
        zone_low: float,
        zone_high: float,
    ) -> Tuple[float, float]:
        """
        Calculate SL using liquidity zone boundaries.

        - Long: SL below zone_low with buffer
        - Short: SL above zone_high with buffer

        Returns:
            Tuple of (sl_price, sl_distance based on zone size)
        """
        buffer = self._config.sl_buffer_percent
        zone_size = abs(zone_high - zone_low)

        if direction == "long":
            sl_price = zone_low * (1 - buffer)
        else:
            sl_price = zone_high * (1 + buffer)

        return sl_price, zone_size

    def _calculate_sl_behind_candle(
        self,
        direction: str,
        entry_price: float,
        pattern_sl_price: float,
    ) -> Tuple[float, float]:
        """
        Calculate SL behind the pattern candle.

        - Long: SL below pattern candle low with buffer
        - Short: SL above pattern candle high with buffer

        Returns:
            Tuple of (sl_price, sl_distance from entry to SL)
        """
        buffer = self._config.sl_buffer_percent

        if direction == "long":
            sl_price = pattern_sl_price * (1 - buffer)
        else:
            sl_price = pattern_sl_price * (1 + buffer)

        sl_distance = abs(entry_price - sl_price)
        return sl_price, sl_distance

    def _apply_sl_cap(
        self,
        direction: str,
        entry_price: float,
        sl_price: float,
        sl_distance: float,
    ) -> Tuple[float, float, bool]:
        """
        Apply SL distance cap if configured.

        Returns:
            Tuple of (adjusted_sl_price, adjusted_sl_distance, should_skip)
        """
        cap_pct = self._config.adaptive_tp_max_sl_distance_pct_cap
        if cap_pct <= 0:
            return sl_price, sl_distance, False

        raw_distance_pct = (sl_distance / entry_price) * 100

        if raw_distance_pct > cap_pct:
            if self._config.skip_if_sl_exceeds_cap:
                return 0.0, 0.0, True  # Skip trade
            else:
                # Clamp SL to cap
                sl_distance = entry_price * (cap_pct / 100.0)
                if direction == "long":
                    sl_price = entry_price - sl_distance
                else:
                    sl_price = entry_price + sl_distance

        return sl_price, sl_distance, False

    def _calculate_tp(
        self,
        direction: str,
        entry_price: float,
        sl_distance: float,
        tp_multiplier: float,
    ) -> float:
        """Calculate TP price based on SL distance and multiplier."""
        if direction == "long":
            return entry_price + (sl_distance * tp_multiplier)
        else:
            return entry_price - (sl_distance * tp_multiplier)

    def _determine_sl_type(self, force_sl_type: Optional[str] = None) -> SLType:
        """Determine which SL calculation method to use."""
        if force_sl_type is not None:
            # Convert string to enum if needed
            if isinstance(force_sl_type, str):
                return SLType(force_sl_type)
            return force_sl_type
        return self._config.sl_type

    def _calculate_sl_tp(
        self,
        direction: str,
        entry_price: float,
        zone_low: float,
        zone_high: float,
        pattern_type: str,
        tp_multiplier_override: Optional[float],
        pattern_sl_price: Optional[float] = None,
        force_sl_type: Optional[str] = None,
    ) -> Tuple[float, float, float, float, str]:
        """
        Calculate SL and TP prices using the configured SL type.

        Args:
            direction: "long" or "short"
            entry_price: Trade entry price
            zone_low: POI zone low boundary
            zone_high: POI zone high boundary
            pattern_type: Type of pattern detected
            tp_multiplier_override: Optional TP multiplier override
            pattern_sl_price: Pattern candle price for "behind_candle" SL type
            force_sl_type: Override config sl_type ("behind_candle" or "liquidity_zone")

        Returns:
            Tuple of (sl_price, tp_price, sl_distance, tp_multiplier, tp_source)
            Returns (0, 0, 0, 0, "skipped") if trade should be skipped due to SL cap
        """
        # Determine SL type
        sl_type = self._determine_sl_type(force_sl_type)

        # Calculate SL based on type
        if sl_type == SLType.BEHIND_CANDLE and pattern_sl_price is not None:
            sl_price, sl_distance = self._calculate_sl_behind_candle(
                direction, entry_price, pattern_sl_price
            )
        else:
            # Default to zone-based SL
            sl_price, sl_distance = self._calculate_sl_zone_based(
                direction, entry_price, zone_low, zone_high
            )

        # Apply SL cap
        sl_price, sl_distance, should_skip = self._apply_sl_cap(
            direction, entry_price, sl_price, sl_distance
        )
        if should_skip:
            return 0.0, 0.0, 0.0, 0.0, "skipped"

        # Get TP multiplier
        if tp_multiplier_override is not None:
            tp_multiplier = tp_multiplier_override
            tp_source = "override"
        else:
            m, _, src = self._get_pattern_tp_multiplier(
                pattern_type, sl_distance, entry_price
            )
            if src != "fixed" and m > 0:
                tp_multiplier = m
                tp_source = src
            else:
                tp_multiplier = self._get_tp_multiplier("ranged")
                tp_source = "fixed"

        # Calculate TP
        tp_price = self._calculate_tp(
            direction, entry_price, sl_distance, tp_multiplier
        )

        return sl_price, tp_price, sl_distance, tp_multiplier, tp_source

    # =========================================================================
    # Trade Execution
    # =========================================================================

    def _determine_entry_price(
        self,
        symbol: str,
        direction: str,
        pattern_type: str,
        trade_data: Dict,
        market_price: float,
    ) -> Tuple[float, OrderType]:
        """Determine entry price and order type based on config."""
        use_limit = self._config.order_type == OrderType.LIMIT

        if not use_limit:
            return market_price, OrderType.MARKET

        limit_price = self._calculate_limit_entry_price(
            direction, pattern_type, trade_data
        )

        if limit_price and limit_price > 0:
            self._logger.info(
                f"[{symbol}] Using LIMIT order: entry at {limit_price:.6f} (market: {market_price:.6f})"
            )
            return limit_price, OrderType.LIMIT

        self._logger.warning(
            f"[{symbol}] Limit price calculation failed, falling back to MARKET order"
        )
        return market_price, OrderType.MARKET

    def _validate_entry_vs_zone(
        self, direction: str, entry_price: float, zone_low: float, zone_high: float
    ) -> bool:
        """Validate entry price is on the correct side of zone."""
        if direction == TradeDirection.LONG and entry_price <= zone_low:
            return False
        if direction == TradeDirection.SHORT and entry_price >= zone_high:
            return False
        return True

    def _validate_sl_distance(
        self, symbol: str, sl_distance: float, entry_price: float, tp_source: str
    ) -> bool:
        """Validate SL distance meets requirements."""
        if tp_source == "skipped":
            self._logger.info(
                f"⏭️ [{symbol}] SKIPPING: SL distance exceeds cap (skip_if_sl_exceeds_cap=true)"
            )
            return False

        final_distance_pct = (sl_distance / entry_price) * 100
        min_pct = self._config.adaptive_tp_min_sl_distance_pct

        if min_pct > 0 and final_distance_pct < min_pct:
            self._logger.info(f"⏭️ [{symbol}] SKIPPING: SL distance too small")
            return False

        return True

    def _calculate_quantity(self, entry_price: float) -> float:
        """Calculate trade quantity based on USDT amount."""
        quantity = self._config.trade_amount_usdt / entry_price
        return max(quantity, 0.001)

    def _get_order_side(self, direction: str) -> str:
        """Get order side string from direction."""
        return "buy" if direction == TradeDirection.LONG else "sell"

    async def _place_order(
        self,
        symbol: str,
        entry_price: float,
        direction: str,
        order_type: OrderType,
        quantity: float,
        sl_price: float,
        tp_price: float,
    ) -> Optional[Any]:
        """Place order via API."""
        return await self._api.place_order(
            pair=symbol,
            price=entry_price,
            side=self._get_order_side(direction),
            order_type=order_type.value.upper(),
            quantity=quantity,
            stop_loss=sl_price,
            take_profit=tp_price,
        )

    async def _execute_trade(
        self, symbol: str, trade_data: Dict, zone_data: Dict
    ) -> bool:
        """Execute trade with SL and TP (market or limit order based on config)."""
        try:
            # Extract trade parameters
            direction = trade_data.get("direction")
            if not direction:
                return False

            pattern_type = trade_data.get("pattern_type", PatternType.SWING_POINT.value)
            zone_low = zone_data.get("low", 0)
            zone_high = zone_data.get("high", 0)

            # Get market price
            market_price = await self._get_current_price(symbol)
            if not market_price or market_price <= 0:
                return False

            # Determine entry price and order type
            entry_price, order_type = self._determine_entry_price(
                symbol, direction, pattern_type, trade_data, market_price
            )

            # Validate entry vs zone
            if not self._validate_entry_vs_zone(
                direction, entry_price, zone_low, zone_high
            ):
                self._logger.info(
                    f"⏭️ [{symbol}] SKIPPING: Entry price invalid vs zone | "
                    f"direction={direction} entry={entry_price:.6f} zone=[{zone_low:.6f}-{zone_high:.6f}]"
                )
                return False

            # Calculate SL/TP
            sl_price, tp_price, sl_distance, tp_multiplier, tp_source = (
                self._calculate_sl_tp(
                    direction=direction,
                    entry_price=entry_price,
                    zone_low=zone_low,
                    zone_high=zone_high,
                    pattern_type=pattern_type,
                    tp_multiplier_override=trade_data.get("tp_multiplier_override"),
                    pattern_sl_price=trade_data.get("pattern_sl_price"),
                    force_sl_type=trade_data.get("force_sl_type"),
                )
            )

            # Validate SL distance
            if not self._validate_sl_distance(
                symbol, sl_distance, entry_price, tp_source
            ):
                return False

            # Check for existing position
            if not await self._check_no_existing_position(symbol):
                self._logger.info(f"⏭️ [{symbol}] SKIPPING: Position already exists")
                return False

            # Calculate quantity
            quantity = self._calculate_quantity(entry_price)

            # Log and place order
            self._log_trade_details(
                symbol,
                direction,
                entry_price,
                sl_price,
                tp_price,
                sl_distance,
                tp_multiplier,
                quantity,
            )
            self._logger.info(f"   Order Type: {order_type.value.upper()}")

            order_result = await self._place_order(
                symbol, entry_price, direction, order_type, quantity, sl_price, tp_price
            )

            if order_result:
                await self._save_execution_data(
                    symbol,
                    direction,
                    entry_price,
                    sl_price,
                    tp_price,
                    quantity,
                    trade_data,
                    zone_data,
                    sl_distance,
                    tp_multiplier,
                    tp_source,
                    order_result,
                )
                return True

            return False

        except Exception as e:
            self._logger.error(f"[{symbol}] Error executing trade: {e}")
            return False

    async def _check_no_existing_position(self, symbol: str) -> bool:
        """Check if symbol has no existing open position."""
        try:
            open_positions = await self._api.get_open_positions()
            active_pos = [
                item["pair"].replace("B-", "").replace("_", "")
                for item in open_positions
                if item["active_pos"] != 0.0
            ]
            has_position = symbol in active_pos
            if has_position:
                self._logger.info(
                    f"⏭️ [{symbol}] SKIPPING: Position already exists | active_pos_count={len(active_pos)}"
                )
            return not has_position
        except Exception:
            return True  # Proceed if check fails

    def _log_trade_details(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        sl_distance: float,
        tp_multiplier: float,
        quantity: float,
    ) -> None:
        """Log trade execution details."""
        self._logger.info(f"📈 [{symbol}] Executing {direction.upper()} trade")
        self._logger.info(f"   Entry: ${entry_price:.6f}")
        self._logger.info(f"   SL: ${sl_price:.6f}")
        self._logger.info(f"   TP: ${tp_price:.6f} ({tp_multiplier}x)")
        self._logger.info(f"   Quantity: {quantity:.6f}")
        self._logger.info(f"   SL Distance: {sl_distance:.6f}")

    async def _save_execution_data(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        quantity: float,
        trade_data: Dict,
        zone_data: Dict,
        sl_distance: float,
        tp_multiplier: float,
        tp_source: str,
        order_result: Any,
    ) -> None:
        """Save execution data to Redis and MongoDB."""
        utc_now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        execution_data = {
            "symbol": symbol,
            "direction": direction,
            "entry_price": entry_price,
            "sl_price": sl_price,
            "tp_price": tp_price,
            "quantity": quantity,
            "timestamp": utc_now,
            "pattern_candle": trade_data.get("pattern_candle"),
            "sl_distance": sl_distance,
            "sl_distance_pct": (sl_distance / entry_price) * 100,
            "tp_multiplier_used": tp_multiplier,
            "tp_multiplier_source": tp_source,
            "order_result": order_result,
        }

        # Save to Redis
        await self._redis.set_execution(
            symbol, execution_data, self._config.execution_ttl
        )

        # Save to MongoDB
        await self._save_trade_to_mongodb(
            symbol, direction, trade_data, execution_data, zone_data, order_result
        )

    async def _save_trade_to_mongodb(
        self,
        symbol: str,
        direction: str,
        trade_data: Dict,
        execution_data: Dict,
        zone_data: Dict,
        order_result: Any,
    ) -> None:
        """Save trade data to MongoDB."""
        try:
            if self._mongodb_storage is None and self._mongodb_enabled:
                mongodb_config = self._raw_config.get("mongodb", {})
                self._mongodb_storage = await get_mongodb_storage(
                    host=mongodb_config.get("host", "localhost"),
                    port=mongodb_config.get("port", 27017),
                    database=mongodb_config.get("database", "smart_money_trading"),
                    username=mongodb_config.get("username"),
                    password=mongodb_config.get("password"),
                    logger=self._logger,
                )

            if self._mongodb_storage is None:
                return

            # Build trade record with unique order_id
            order_id = str(uuid.uuid4())
            trade_record = {
                "order_id": order_id,
                "symbol": symbol,
                "direction": direction,
                # Market direction at the time of entry (used by UI "Market" column)
                # Set earlier during analysis: pattern["market_structure"] = direction (bullish/bearish/ranged)
                "market_structure": trade_data.get("market_structure"),
                "trend_direction": trade_data.get("market_structure"),
                "timestamp": execution_data["timestamp"],
                "entry_price": execution_data["entry_price"],
                "sl_price": execution_data["sl_price"],
                "tp_price": execution_data["tp_price"],
                "quantity": execution_data["quantity"],
                "sl_distance": execution_data["sl_distance"],
                "tp_multiplier_used": execution_data["tp_multiplier_used"],
                "tp_multiplier_source": execution_data["tp_multiplier_source"],
                "poi_zone": {
                    "low": zone_data.get("low"),
                    "high": zone_data.get("high"),
                    "type": zone_data.get("type"),
                },
                "pattern_type": trade_data.get("pattern_type", "swing_point"),
                "status": "open",
            }

            await self._mongodb_storage.save_order_execution(trade_record)
            self._logger.info(f"✅ [{symbol}] Trade saved to MongoDB")

        except Exception as e:
            self._logger.error(f"[{symbol}] Error saving to MongoDB: {e}")

    # =========================================================================
    # Symbol Analysis
    # =========================================================================

    async def _analyze_symbol(self, symbol: str) -> Optional[TradeResult]:
        """Analyze and potentially execute trades for a symbol."""
        try:
            # Get zone data
            zone_data = await self._get_liquidation_zones(symbol)
            if not zone_data:
                return None

            direction_info = zone_data.get("direction", {})
            direction = (
                direction_info.get("direction", "ranged")
                if isinstance(direction_info, dict)
                else "ranged"
            )
            liquidation_zones = zone_data.get("liquidation_zones", [])

            # Check if we should trade this market direction
            skip_market = (
                (
                    direction == MarketBias.BULLISH
                    and not self._config.trade_bullish_markets
                )
                or (
                    direction == MarketBias.BEARISH
                    and not self._config.trade_bearish_markets
                )
                or (
                    direction == MarketBias.RANGED
                    and not self._config.trade_ranged_markets
                )
            )
            if skip_market:
                self._logger.debug(
                    f"[{symbol}] Skipping {direction} market (disabled in config)"
                )
                return None

            if not liquidation_zones:
                return None

            self._logger.info(
                f"[{symbol}] Analyzing: {direction.upper()} | {len(liquidation_zones)} zones"
            )

            # Fetch candles
            df = await self._fetch_candles(symbol)
            if df is None or len(df) < self._config.analysis_candles:
                self._logger.debug(f"[{symbol}] Insufficient candles")
                return None

            # Check each zone for patterns
            for zone_idx, zone in enumerate(liquidation_zones):
                poi_low = zone.get("low", 0)
                poi_high = zone.get("high", 0)
                zone_type = zone.get("type") or zone.get("zone_type") or "unknown"

                if poi_low <= 0 or poi_high <= 0 or poi_high <= poi_low:
                    continue

                self._logger.debug(
                    f"[{symbol}] Zone {zone_idx + 1}: {zone_type} [{poi_low:.6f} - {poi_high:.6f}]"
                )

                # Determine pattern bias
                if direction == MarketBias.RANGED:
                    if zone_type.lower() in ("support", "demand"):
                        pattern_bias = MarketBias.BULLISH
                    elif zone_type.lower() in ("resistance", "supply"):
                        pattern_bias = MarketBias.BEARISH
                    else:
                        continue
                else:
                    pattern_bias = (
                        MarketBias(direction)
                        if isinstance(direction, str)
                        else direction
                    )

                # Try patterns
                pattern = None

                # Try Breakout Candle first
                if self._config.breakout_candle_enabled:
                    pattern = self._detect_breakout_candle_in_zone(
                        df,
                        pattern_bias,
                        poi_low,
                        poi_high,
                        symbol,
                    )
                    if pattern:
                        self._logger.info(
                            f"[{symbol}] 🔔 BREAKOUT CANDLE detected in zone {zone_idx + 1}"
                        )

                # Try Swing Point
                if not pattern and self._config.swing_point_enabled:
                    pattern = self._detect_reversal_pattern_in_zone(
                        df, pattern_bias, poi_low, poi_high, symbol
                    )
                    if pattern:
                        self._logger.info(
                            f"[{symbol}] 🔔 SWING POINT detected in zone {zone_idx + 1}"
                        )

                # Try Displacement Entry
                if not pattern and self._config.displacement_entry_enabled:
                    pattern = self._detect_displacement_entry(
                        df, pattern_bias, poi_low, poi_high, symbol
                    )
                    if pattern:
                        self._logger.info(
                            f"[{symbol}] 🔔 DISPLACEMENT ENTRY detected in zone {zone_idx + 1}"
                        )

                if pattern and pattern.get("direction"):
                    pattern["market_structure"] = direction
                    pattern["zone_type"] = zone_type
                    pattern["atr"] = self._calculate_range_atr(
                        df, self._config.adaptive_tp_atr_period
                    )

                    success = await self._execute_trade(symbol, pattern, zone)
                    if success:
                        return TradeResult(
                            symbol=symbol,
                            success=True,
                            direction=pattern["direction"],
                        )

            return None

        except Exception as e:
            self._logger.error(f"[{symbol}] Error in analysis: {e}")
            return TradeResult(symbol=symbol, success=False, error=str(e))

    # =========================================================================
    # Public Interface
    # =========================================================================

    async def analyze_symbol(self, symbol: str) -> Optional[TradeResult]:
        """Analyze and execute trades for a single symbol."""
        return await self._analyze_symbol(symbol)

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle."""
        self._logger.info("🔄 Starting execution analysis cycle")

        start_time = asyncio.get_event_loop().time()

        try:
            active_symbols = await self._get_active_symbols()
            self._logger.info(f"🎯 {len(active_symbols)} symbols with zones")

            if active_symbols:
                tasks = [self._analyze_symbol(s) for s in active_symbols]
                results = await asyncio.gather(*tasks, return_exceptions=True)

                # Count successful trades
                trades_executed = sum(
                    1 for r in results if isinstance(r, TradeResult) and r.success
                )
                patterns_found = sum(1 for r in results if isinstance(r, TradeResult))

                if patterns_found > 0:
                    self._logger.info(
                        f"📊 Patterns found: {patterns_found} | Trades executed: {trades_executed}"
                    )

        except Exception as e:
            self._logger.error(f"Error in execution cycle: {e}")

        cycle_time = asyncio.get_event_loop().time() - start_time
        self._logger.info(f"✅ Cycle completed in {cycle_time:.2f}s")

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """Run the execution service continuously."""
        if interval_seconds:
            self._config = ExecutionConfig(
                **{
                    **self._config.__dict__,
                    "analysis_interval_seconds": interval_seconds,
                }
            )

        self._logger.info("🎯 Starting Execution Service (Service C)")
        self._logger.info(f"   Interval: {self._config.analysis_interval_seconds}s")
        self._logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()
                await asyncio.sleep(self._config.analysis_interval_seconds)
            except KeyboardInterrupt:
                self._logger.info("🛑 Service stopped by user")
                break
            except Exception as e:
                self._logger.error(f"❌ Service error: {e}")
                await asyncio.sleep(60)


# =============================================================================
# Entry Point
# =============================================================================


async def main():
    """Main entry point for the execution service."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Smart Money Concept - Execution Service"
    )
    parser.add_argument(
        "--config",
        default=str(project_root / "configs" / "service_c.yaml"),
        help="Path to service config file (merged with shared.yaml if present)",
    )
    parser.add_argument(
        "--interval", type=int, default=60, help="Analysis interval in seconds"
    )

    args = parser.parse_args()

    service = ExecutionService(config_path=args.config)
    await service.run_service(interval_seconds=args.interval)


if __name__ == "__main__":
    asyncio.run(main())
