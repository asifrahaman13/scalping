import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import pandas as pd
import redis.asyncio as redis
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables from project root .env file
# When running from src/, project root is two levels up from the script
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402
from bot.core.mongodb_storage import get_mongodb_storage  # noqa: E402


class ExecutionService:
    """
    Service C: Execution Service - Smart Money Concept

    Monitors symbols within POI zones from Service B and executes trades
    when reversal patterns form within configurable timeframe candles.

    Key Features:
    - Monitors symbols with active POI zones from Service B
    - Uses configurable timeframe candles for pattern detection (default: 15m)
    - Places market orders with SL and TP when reversal patterns form
    - Runs every 1 minute for high-frequency execution
    """

    def __init__(self, config_path: str = "../config.yaml"):
        self.config_path = config_path
        self.config = self._load_config()
        self.logger = self._setup_logger()

        # Redis configuration
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )
        self.key_prefix = redis_config.get("key_prefix", "smc")
        self.execution_ttl = 3600  # 1 hour TTL for execution data

        # Service configuration - get execution interval from config
        self.analysis_interval_seconds = redis_config.get(
            "execution_interval_seconds", 60
        )  # Default: 60 seconds (1 minute)

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", [])

        # SMC Execution parameters from config
        smc_config = self.config.get("strategy", {}).get("smart_money_execution", {})
        self.candles_required = smc_config.get(
            "candles_required", 15
        )  # Total candles to fetch
        self.analysis_candles = smc_config.get(
            "analysis_candles", 10
        )  # Candles for analysis (excluding current)
        self.pattern_detection_lookback = smc_config.get(
            "pattern_detection_lookback", 4
        )
        self.swing_point_enabled = smc_config.get("swing_point_enabled", True)
        # Wick validation applied to previous N candles + failed auction check
        self.strong_wick_ratio = smc_config.get(
            "strong_wick_ratio", 0.3
        )  # Strong wick ratio for Candle A (30% of range)
        self.wick_respect_candles = smc_config.get(
            "wick_respect_candles", 10
        )  # Number of candles BEFORE Candle A that must respect swing level
        self.wick_respect_ratio = smc_config.get(
            "wick_respect_ratio", 0.5
        )  # Ratio of wick for respect level (0.5 = 50%). Steps 2 & 3 use this.

        # Displacement Candle Pattern config
        self.displacement_enabled = smc_config.get("displacement_enabled", True)
        self.displacement_scan_candles = smc_config.get(
            "displacement_scan_candles", 5
        )  # How many recent candles to scan for pattern
        self.displacement_engulf_candles = smc_config.get(
            "displacement_engulf_candles", 3
        )  # How many previous candles must be engulfed
        self.displacement_atr_period = smc_config.get("displacement_atr_period", 14)
        self.displacement_atr_multiplier = smc_config.get(
            "displacement_atr_multiplier", 1.5
        )  # Body must be >= ATR × 1.5 (50% above average)
        self.displacement_zone_tolerance = smc_config.get(
            "displacement_zone_tolerance", 0.0025
        )  # 0.25% tolerance for proximity to zone
        self.displacement_min_close_distance = smc_config.get(
            "displacement_min_close_distance", 0.002
        )

        # Breakout Candle: Zone-touch + close-through (simple breakout-confirmation entry)
        self.breakout_candle_enabled = smc_config.get("breakout_candle_enabled", False)
        self.breakout_candle_scan_candles = smc_config.get(
            "breakout_candle_scan_candles", 2
        )
        self.breakout_candle_tp_multiplier = float(
            smc_config.get("breakout_candle_tp_multiplier", 3.0)
        )
        self.breakout_candle_atr_period = smc_config.get(
            "breakout_candle_atr_period", 14
        )
        self.breakout_candle_atr_multiplier = smc_config.get(
            "breakout_candle_atr_multiplier", 2.0
        )
        self.breakout_candle_min_body_ratio = float(
            smc_config.get("breakout_candle_min_body_ratio", 0.8)
        )

        # Stop Loss Configuration
        self.sl_type = smc_config.get(
            "sl_type", "behind_candle"
        )  # "behind_candle" or "liquidity_zone"
        # SL buffer - extra distance from pattern SL level for breathing room
        self.sl_buffer_percent = smc_config.get(
            "sl_buffer_percent", 0.002
        )  # 0.2% extra distance

        self.confirmation_margin_percent = smc_config.get(
            "confirmation_margin_percent", 0.0015
        )
        self.wick_respect_tolerance = smc_config.get(
            "wick_respect_tolerance", 0.002
        )  # 0.2% tolerance
        self.zone_breakout_confirmation_enabled = smc_config.get(
            "zone_breakout_confirmation_enabled", True
        )  # Enable/disable Step 4: Zone breakout confirmation
        self.timeframe = smc_config.get(
            "execution_timeframe", "15m"
        )  # Execution timeframe

        # MongoDB storage for trade data persistence
        self.mongodb_storage = None
        self.mongodb_enabled = self.config.get("mongodb", {}).get("enabled", False)

        # Pattern detection parameters
        self.wick_ratio_threshold = 0.3  # Wick must be >30% of candle range
        self.respect_tolerance = 0.005  # 0.5% tolerance for wick respect
        self.close_above_threshold = 0.0015  # 0.15% above previous high
        self.pattern_tolerance = 0.002  # 0.2% tolerance for pattern formation

        # Risk management
        risk_config = self.config.get("risk_management", {})
        # TP multipliers per market type (configurable from config.yaml)
        self.tp_multiplier_bullish = risk_config.get("tp_multiplier_bullish", 1.3)
        self.tp_multiplier_bearish = risk_config.get("tp_multiplier_bearish", 1.3)
        self.tp_multiplier_ranged = risk_config.get("tp_multiplier_ranged", 1.0)
        self.sl_multiplier = 1.0  # SL at candle low/high

        # Adaptive TP multiplier: R:R from SL distance % of entry (see config and docs/algorithm.md)
        adaptive_cfg = risk_config.get("adaptive_tp_multiplier", {})
        self.adaptive_tp_enabled = adaptive_cfg.get("enabled", False)  # backward-compat
        self.adaptive_tp_atr_period = adaptive_cfg.get(
            "atr_period", 14
        )  # for ATR/sl_atr_ratio display only
        self.adaptive_tp_max_sl_distance_pct_cap = float(
            adaptive_cfg.get("max_sl_distance_pct_cap", 0.85)
        )
        self.adaptive_tp_enforce_max_sl_distance_pct = bool(
            adaptive_cfg.get("enforce_max_sl_distance_pct", True)
        )
        self.adaptive_tp_default = adaptive_cfg.get("default_multiplier", 1.3)
        raw_brackets = adaptive_cfg.get("brackets", [])
        self.adaptive_tp_brackets = sorted(
            raw_brackets,
            key=lambda b: float(b.get("max_sl_distance_pct", 0)),
        )

        # Per-pattern TP multiplier tables (preferred)
        self.tp_multiplier_by_pattern = risk_config.get("tp_multiplier_by_pattern", {})

        # API setup
        self._setup_api()

        self.logger.info("🚀 Execution Service (Service C) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Configured symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.execution_ttl}s")
        self.logger.info(f"   Analysis interval: {self.analysis_interval_seconds}s")
        self.logger.info(
            "   Active symbols will be determined dynamically from Service B zones"
        )

    def _get_tp_multiplier(self, direction: str) -> float:
        """Get TP multiplier based on market direction."""
        direction_lower = direction.lower()
        if direction_lower == "bullish":
            return self.tp_multiplier_bullish
        elif direction_lower == "bearish":
            return self.tp_multiplier_bearish
        else:  # ranged or any other
            return self.tp_multiplier_ranged

    def _get_adaptive_tp_multiplier(
        self, sl_distance: float, entry_price: float
    ) -> Tuple[float, float]:
        """
        Get TP multiplier (Reward:Risk) from config brackets using SL distance % of entry.

        When adaptive TP is enabled, the TP multiplier is chosen from
        risk_management.adaptive_tp_multiplier.brackets by comparing
        distance_pct = (sl_distance / entry_price) * 100 to each bracket's max_sl_distance_pct.
        The first bracket where distance_pct < max_sl_distance_pct is used; if none
        match, default_multiplier is returned.

        Rationale: Tighter stops (smaller distance % of entry) imply higher R:R target.

        Args:
            sl_distance: Absolute distance from entry to stop loss (same units as price).
            entry_price: Entry price (used to compute distance %).

        Returns:
            (tp_multiplier, distance_pct_used). distance_pct_used is the (optionally capped)
            % used for bracket lookup (useful for logging/UI).
            If brackets are empty or entry_price <= 0, returns (adaptive_tp_default, 0.0).
        """
        if not self.adaptive_tp_brackets or entry_price is None or entry_price <= 0:
            return (self.adaptive_tp_default, 0.0)
        distance_pct = (sl_distance / entry_price) * 100
        cap = self.adaptive_tp_max_sl_distance_pct_cap
        distance_pct_used = (
            min(distance_pct, cap) if cap is not None and cap > 0 else distance_pct
        )
        for b in self.adaptive_tp_brackets:
            max_pct = float(b.get("max_sl_distance_pct", 0))
            if distance_pct_used < max_pct:
                return (
                    float(b.get("tp_multiplier", self.adaptive_tp_default)),
                    distance_pct_used,
                )
        return (self.adaptive_tp_default, distance_pct_used)

    def _get_pattern_tp_multiplier(
        self, pattern_type: str, sl_distance: float, entry_price: float
    ) -> Tuple[float, float, str]:
        """
        Get TP multiplier for a specific pattern using SL distance % of entry.

        Uses risk_management.tp_multiplier_by_pattern.<pattern_type>.
        Falls back to legacy risk_management.adaptive_tp_multiplier when the per-pattern
        table is missing (backward compatibility), and finally to fixed multipliers.

        Returns:
            (tp_multiplier, distance_pct_used, tp_multiplier_source)
        """
        if entry_price is None or entry_price <= 0:
            return (self.adaptive_tp_default, 0.0, "fixed")

        distance_pct = (sl_distance / entry_price) * 100
        cap = self.adaptive_tp_max_sl_distance_pct_cap
        distance_pct_used = (
            min(distance_pct, cap) if cap is not None and cap > 0 else distance_pct
        )

        cfg = (self.tp_multiplier_by_pattern or {}).get(pattern_type)
        if isinstance(cfg, dict) and cfg.get("enabled", False):
            default_mult = float(
                cfg.get("default_multiplier", self.adaptive_tp_default)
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

        # Legacy single-table adaptive TP (only if enabled)
        if self.adaptive_tp_enabled:
            m, used = self._get_adaptive_tp_multiplier(sl_distance, entry_price)
            return (m, used, "adaptive")

        # No adaptive table for this pattern → caller keeps fixed multiplier
        return (0.0, distance_pct_used, "fixed")

    def _setup_logger(self) -> logging.Logger:
        """Setup logging for the execution service."""
        logger = logging.getLogger("service_c_execution")
        logger.setLevel(logging.DEBUG)

        # Create formatter
        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        # File handler with rotation (100 MB max per file)
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "service_c_execution.log",
            maxBytes=100 * 1024 * 1024,  # 100 MB
            backupCount=5,
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        return logger

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            import yaml

            with open(self.config_path, "r") as file:
                data = yaml.safe_load(file)
                print("Config loaded :")
            return data
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")
            return {}

    def _setup_api(self) -> None:
        """Setup CoinDCX API with credentials from environment."""
        from dotenv import load_dotenv

        load_dotenv()  # Load environment variables

        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        # Debug: Log API key status (without revealing the actual keys)
        self.logger.debug(
            f"API Key loaded: {'Yes' if api_key else 'No'} ({len(api_key) if api_key else 0} chars)"
        )
        self.logger.debug(
            f"API Secret loaded: {'Yes' if api_secret else 'No'} ({len(api_secret) if api_secret else 0} chars)"
        )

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

    def _get_redis_key(self, symbol: str) -> str:
        """Generate Redis key for execution data."""
        return f"{self.key_prefix}:execution:{symbol}"

    def _get_liquidation_key(self, symbol: str) -> str:
        """Generate Redis key for liquidation zone data."""
        return f"{self.key_prefix}:liquidation:{symbol}"

    async def _get_active_symbols(self) -> List[str]:
        """
        Get symbols that have POI zones from Service B (regardless of current price).

        Returns:
            List of symbols with liquidation zones
        """
        try:
            # Get all liquidation keys
            pattern = f"{self.key_prefix}:liquidation:*"
            keys = await self.redis_client.keys(pattern)

            active_symbols = []
            for key in keys:
                # Extract symbol from key
                symbol = key.replace(f"{self.key_prefix}:liquidation:", "")

                # Check if data exists and is valid
                data = await self.redis_client.get(key)
                if data:
                    try:
                        zone_data = json.loads(data)
                        # Check if zones data exists (now a list instead of single zone)
                        liquidation_zones = zone_data.get("liquidation_zones", [])

                        if (
                            liquidation_zones and len(liquidation_zones) > 0
                        ):  # Valid zones exist
                            active_symbols.append(symbol)
                            self.logger.debug(
                                f"[{symbol}] {len(liquidation_zones)} POI zones available"
                            )
                    except json.JSONDecodeError:
                        self.logger.warning(
                            f"[{symbol}] Invalid liquidation data in Redis"
                        )

            self.logger.info(f"📊 Found {len(active_symbols)} symbols with POI zones")
            return active_symbols

        except Exception as e:
            self.logger.error(f"Error getting active symbols: {e}")
            return []

    def _check_swing_point_pattern(
        self,
        candle_a,
        direction,
        df,
        symbol: str,
        poi_low: float,
        poi_high: float,
    ):
        """Check if Candle A forms a valid swing point with all candles respecting it.

        Bullish reversal (LONG): Candle A is swing low with:
        - Strong lower wick (rejection from support)
        - Body not below support zone
        - Previous N candles respecting the swing low
        - All subsequent candles respecting the swing low (failed auction)
        - Latest candle closing above support zone (breakout confirmation)

        Bearish reversal (SHORT): Candle A is swing high with:
        - Strong upper wick (rejection from resistance)
        - Body not above resistance zone
        - Previous N candles respecting the swing high
        - All subsequent candles respecting the swing high (failed auction)
        - Latest candle closing below resistance zone (breakout confirmation)

        N = wick_respect_candles from config (default: 10)
        """
        candle_a_idx = df.index.get_loc(candle_a.name)

        if direction == "bullish":
            self.logger.debug(
                f"[{symbol}] Checking BULLISH swing point: A(idx:{candle_a_idx})"
            )

            # Step 1: Calculate wick metrics
            candle_a_range = candle_a["high"] - candle_a["low"]
            if candle_a_range == 0:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1: Candle A has zero range"
                )
                return None

            # Calculate lower wick (for swing low validation)
            candle_a_lower_wick = (
                min(candle_a["open"], candle_a["close"]) - candle_a["low"]
            )
            lower_wick_ratio = candle_a_lower_wick / candle_a_range

            # Step 1a: Strong wick validation
            if lower_wick_ratio < self.strong_wick_ratio:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1a (Strong Wick): lower wick ratio {lower_wick_ratio:.3f} < {self.strong_wick_ratio}"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Step 1a PASSED: Strong lower wick ({lower_wick_ratio:.3f} >= {self.strong_wick_ratio})"
            )

            # Step 1b: Candle A body must NOT be below support zone
            candle_a_close = candle_a["close"]
            if candle_a_close < poi_low:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1b (Body Position): close {candle_a_close:.6f} < zone low {poi_low:.6f}"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Step 1b PASSED: Candle A close {candle_a_close:.6f} >= zone low {poi_low:.6f}"
            )

            # Step 2: Swing validation - previous N candles must respect swing level
            lookback_start = max(0, candle_a_idx - self.wick_respect_candles)

            # Wick respect level: configurable ratio of the wick (default 0.5 = 50%)
            # Bullish: level = low + (lower_wick * wick_respect_ratio)
            wick_respect_level = candle_a["low"] + (
                candle_a_lower_wick * self.wick_respect_ratio
            )
            wick_pct = int(self.wick_respect_ratio * 100)

            self.logger.debug(
                f"[{symbol}] Step 2: Checking {candle_a_idx - lookback_start} candles BEFORE Candle A (idx {lookback_start} to {candle_a_idx - 1})"
            )
            self.logger.debug(
                f"[{symbol}] Swing level: {candle_a['low']:.6f}, {wick_pct}% wick level: {wick_respect_level:.6f}"
            )

            for check_idx in range(lookback_start, candle_a_idx):
                check_candle = df.iloc[check_idx]
                if check_candle["low"] < wick_respect_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 2: Candle {check_idx} breaks {wick_pct}% wick level ({check_candle['low']:.6f} < {wick_respect_level:.6f})"
                    )
                    return None

            self.logger.debug(
                f"[{symbol}] Step 2 PASSED: All prior candles respect {wick_pct}% wick level"
            )

            # Step 3: Failed auction check - ALL candles after Candle A must respect wick level
            check_end_idx = len(df)  # Include latest candle (developing candle)
            candles_after_a = check_end_idx - candle_a_idx - 1

            self.logger.debug(
                f"[{symbol}] Step 3: Checking {candles_after_a} candles AFTER Candle A (idx {candle_a_idx + 1} to {check_end_idx - 1}), including developing candle"
            )
            self.logger.debug(
                f"[{symbol}] {wick_pct}% wick level: {wick_respect_level:.6f}"
            )

            for check_idx in range(candle_a_idx + 1, check_end_idx):
                check_candle = df.iloc[check_idx]
                if check_candle["low"] < wick_respect_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 3: Candle {check_idx} broke {wick_pct}% wick level ({check_candle['low']:.6f} < {wick_respect_level:.6f})"
                    )
                    return None

            self.logger.debug(
                f"[{symbol}] Step 3 PASSED: All {candles_after_a} candles after A respect {wick_pct}% wick level (including developing candle)"
            )

            # Get latest candle (needed for result dictionary)
            latest_candle = df.iloc[-1]

            # Step 4: Zone breakout confirmation - latest candle must close above support zone
            if self.zone_breakout_confirmation_enabled:
                latest_close = latest_candle["close"]
                if latest_close <= poi_high:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 4 (Zone Breakout): latest close {latest_close:.6f} <= zone high {poi_high:.6f}"
                    )
                    return None

                self.logger.debug(
                    f"[{symbol}] Step 4 PASSED: Latest close {latest_close:.6f} > zone high {poi_high:.6f} (bullish breakout)"
                )
            else:
                self.logger.debug(
                    f"[{symbol}] Step 4 SKIPPED: Zone breakout confirmation disabled"
                )

            # Pattern detected - LONG entry
            # SL at bottom of Candle A (with buffer)
            pattern_sl = candle_a["low"]

            result = {
                "direction": "long",
                "pattern_sl_price": pattern_sl,
                "swing_candle": {
                    "timestamp": str(candle_a.name),
                    "open": float(candle_a["open"]),
                    "high": float(candle_a["high"]),
                    "low": float(candle_a["low"]),
                    "close": float(candle_a["close"]),
                    "volume": float(candle_a["volume"]),
                },
                "pattern_candle": {
                    "timestamp": str(latest_candle.name),
                    "open": float(latest_candle["open"]),
                    "high": float(latest_candle["high"]),
                    "low": float(latest_candle["low"]),
                    "close": float(latest_candle["close"]),
                    "volume": float(latest_candle["volume"]),
                },
            }
            self.logger.debug(
                f"[{symbol}] BULLISH SWING POINT VALIDATION SUCCESSFUL - SL at Candle A low: {pattern_sl:.6f}"
            )
            return result

        elif direction == "bearish":
            self.logger.debug(
                f"[{symbol}] Checking BEARISH swing point: A(idx:{candle_a_idx})"
            )

            # Step 1: Calculate wick metrics
            candle_a_range = candle_a["high"] - candle_a["low"]
            if candle_a_range == 0:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1: Candle A has zero range"
                )
                return None

            # Calculate upper wick (for swing high validation)
            candle_a_upper_wick = candle_a["high"] - max(
                candle_a["open"], candle_a["close"]
            )
            upper_wick_ratio = candle_a_upper_wick / candle_a_range

            # Step 1a: Strong wick validation
            if upper_wick_ratio < self.strong_wick_ratio:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1a (Strong Wick): upper wick ratio {upper_wick_ratio:.3f} < {self.strong_wick_ratio}"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Step 1a PASSED: Strong upper wick ({upper_wick_ratio:.3f} >= {self.strong_wick_ratio})"
            )

            # Step 1b: Candle A body must NOT be above resistance zone
            candle_a_close = candle_a["close"]
            if candle_a_close > poi_high:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1b (Body Position): close {candle_a_close:.6f} > zone high {poi_high:.6f}"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Step 1b PASSED: Candle A close {candle_a_close:.6f} <= zone high {poi_high:.6f}"
            )

            # Step 2: Swing validation - previous N candles must respect wick level
            lookback_start = max(0, candle_a_idx - self.wick_respect_candles)

            # Wick respect level: configurable ratio of the wick (default 0.5 = 50%)
            # Bearish: level = high - (upper_wick * wick_respect_ratio)
            wick_respect_level = candle_a["high"] - (
                candle_a_upper_wick * self.wick_respect_ratio
            )
            wick_pct = int(self.wick_respect_ratio * 100)

            self.logger.debug(
                f"[{symbol}] Step 2: Checking {candle_a_idx - lookback_start} candles BEFORE Candle A (idx {lookback_start} to {candle_a_idx - 1})"
            )
            self.logger.debug(
                f"[{symbol}] Swing level: {candle_a['high']:.6f}, {wick_pct}% wick level: {wick_respect_level:.6f}"
            )

            for check_idx in range(lookback_start, candle_a_idx):
                check_candle = df.iloc[check_idx]
                if check_candle["high"] > wick_respect_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 2: Candle {check_idx} breaks {wick_pct}% wick level ({check_candle['high']:.6f} > {wick_respect_level:.6f})"
                    )
                    return None

            self.logger.debug(
                f"[{symbol}] Step 2 PASSED: All prior candles respect {wick_pct}% wick level"
            )

            # Step 3: Failed auction check - ALL candles after Candle A must respect wick level
            check_end_idx = len(df)  # Include latest candle (developing candle)
            candles_after_a = check_end_idx - candle_a_idx - 1

            self.logger.debug(
                f"[{symbol}] Step 3: Checking {candles_after_a} candles AFTER Candle A (idx {candle_a_idx + 1} to {check_end_idx - 1}), including developing candle"
            )
            self.logger.debug(
                f"[{symbol}] {wick_pct}% wick level: {wick_respect_level:.6f}"
            )

            for check_idx in range(candle_a_idx + 1, check_end_idx):
                check_candle = df.iloc[check_idx]
                if check_candle["high"] > wick_respect_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 3: Candle {check_idx} broke {wick_pct}% wick level ({check_candle['high']:.6f} > {wick_respect_level:.6f})"
                    )
                    return None

            self.logger.debug(
                f"[{symbol}] Step 3 PASSED: All {candles_after_a} candles after A respect {wick_pct}% wick level (including developing candle)"
            )

            # Get latest candle (needed for result dictionary)
            latest_candle = df.iloc[-1]

            # Step 4: Zone breakout confirmation - latest candle must close below resistance zone
            if self.zone_breakout_confirmation_enabled:
                latest_close = latest_candle["close"]
                if latest_close >= poi_low:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 4 (Zone Breakout): latest close {latest_close:.6f} >= zone low {poi_low:.6f}"
                    )
                    return None

                self.logger.debug(
                    f"[{symbol}] Step 4 PASSED: Latest close {latest_close:.6f} < zone low {poi_low:.6f} (bearish breakout)"
                )
            else:
                self.logger.debug(
                    f"[{symbol}] Step 4 SKIPPED: Zone breakout confirmation disabled"
                )

            # Pattern detected - SHORT entry
            # SL at top of Candle A (with buffer)
            pattern_sl = candle_a["high"]

            result = {
                "direction": "short",
                "pattern_sl_price": pattern_sl,
                "swing_candle": {
                    "timestamp": str(candle_a.name),
                    "open": float(candle_a["open"]),
                    "high": float(candle_a["high"]),
                    "low": float(candle_a["low"]),
                    "close": float(candle_a["close"]),
                    "volume": float(candle_a["volume"]),
                },
                "pattern_candle": {
                    "timestamp": str(latest_candle.name),
                    "open": float(latest_candle["open"]),
                    "high": float(latest_candle["high"]),
                    "low": float(latest_candle["low"]),
                    "close": float(latest_candle["close"]),
                    "volume": float(latest_candle["volume"]),
                },
            }
            self.logger.debug(
                f"[{symbol}] BEARISH SWING POINT VALIDATION SUCCESSFUL - SL at Candle A high: {pattern_sl:.6f}"
            )
            return result

        return None

    def _calculate_range_atr(self, df, period: int) -> float:
        """Calculate ATR based on full candle range (high - low)."""
        if len(df) < period:
            period = len(df)

        ranges = []
        for i in range(1, period + 1):
            if i <= len(df):
                c = df.iloc[-i]
                candle_range = c["high"] - c["low"]
                ranges.append(candle_range)

        if not ranges:
            return 0.0

        return sum(ranges) / len(ranges)

    def _check_displacement_candle(
        self,
        candle,
        direction: str,
        df,
        symbol: str,
        poi_low: float,
        poi_high: float,
    ):
        """Check if a candle is a valid displacement candle for entry.

        Displacement Candle Pattern:
        - A strong candle (body >= ATR × multiplier, i.e. 50%+ above average)
        - Close to or at the POI zone (with tolerance)
        - Low/High must NOT go beyond the zone
        - Closes outside the zone in the favorable direction

        Bullish: Low near/at support zone (not below it), closes above zone
        Bearish: High near/at resistance zone (not above it), closes below zone
        """
        candle_idx = df.index.get_loc(candle.name)

        # Calculate body size
        body_size = abs(candle["close"] - candle["open"])

        # Calculate ATR based on full candle range (high - low) of last N candles
        range_atr = self._calculate_range_atr(df, self.displacement_atr_period)
        min_body_required = range_atr * self.displacement_atr_multiplier

        if direction == "bullish":
            self.logger.debug(
                f"[{symbol}] Checking DISPLACEMENT candle at idx {candle_idx} for BULLISH entry"
            )

            # Must be a bullish candle
            if candle["close"] <= candle["open"]:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Not a bullish candle"
                )
                return None

            # Check strong move (body >= ATR × multiplier)
            if body_size < min_body_required:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Body {body_size:.6f} < required {min_body_required:.6f} (range_ATR={range_atr:.6f} × {self.displacement_atr_multiplier})"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Displacement Step 1 PASSED: Strong body {body_size:.6f} >= {min_body_required:.6f}"
            )

            # Check engulfing: close must be above ALL highs of previous N candles
            engulf_count = self.displacement_engulf_candles
            if candle_idx >= engulf_count:
                for i in range(1, engulf_count + 1):
                    prev_candle = df.iloc[candle_idx - i]
                    if candle["close"] <= prev_candle["high"]:
                        self.logger.debug(
                            f"[{symbol}] Displacement FAILED: Close {candle['close']:.6f} not above prev candle {candle_idx - i} high {prev_candle['high']:.6f}"
                        )
                        return None

                self.logger.debug(
                    f"[{symbol}] Displacement Step 1b PASSED: Close engulfs all {engulf_count} previous candles highs"
                )

            # Low must NOT go below the zone (poi_low)
            if candle["low"] < poi_low:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Low {candle['low']:.6f} went BELOW zone low {poi_low:.6f}"
                )
                return None

            # Low must be within tolerance of zone high (can be slightly above zone)
            max_low_level = poi_high * (1 + self.displacement_zone_tolerance)
            if candle["low"] > max_low_level:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Low {candle['low']:.6f} too far from zone (max: {max_low_level:.6f}, tolerance: {self.displacement_zone_tolerance * 100:.2f}%)"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Displacement Step 2 PASSED: Low {candle['low']:.6f} within zone proximity [{poi_low:.6f}, {max_low_level:.6f}]"
            )

            # Close must be above the zone
            min_close_level = poi_high * (1 + self.displacement_min_close_distance)
            if candle["close"] <= min_close_level:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Close {candle['close']:.6f} not above zone + margin {min_close_level:.6f}"
                )
                return None

            self.logger.debug(
                f"[{symbol}] DISPLACEMENT CANDLE DETECTED - BULLISH: body={body_size:.6f}, low={candle['low']:.6f}, close={candle['close']:.6f}"
            )

            # Step 3: 50% Range Respect - ALL candles after displacement candle must respect 50% of its range
            # Include the developing candle (latest candle) in the validation
            displacement_candle_range = candle["high"] - candle["low"]
            range_50_level = candle["low"] + (displacement_candle_range * 0.5)
            check_end_idx = len(df)  # Include latest candle (developing candle)

            self.logger.debug(
                f"[{symbol}] Displacement Step 3: Checking candles AFTER displacement candle (idx {candle_idx + 1} to {check_end_idx - 1}), including developing candle"
            )
            self.logger.debug(
                f"[{symbol}] Displacement candle range: {displacement_candle_range:.6f}, 50% range level: {range_50_level:.6f}"
            )

            for check_idx in range(candle_idx + 1, check_end_idx):
                check_candle = df.iloc[check_idx]
                # Must respect 50% of the range (not go below 50% range level)
                if check_candle["low"] < range_50_level:
                    self.logger.debug(
                        f"[{symbol}] Displacement FAILED at Step 3: Candle {check_idx} broke 50% range level ({check_candle['low']:.6f} < {range_50_level:.6f})"
                    )
                    return None

            self.logger.debug(
                f"[{symbol}] Displacement Step 3 PASSED: All candles after displacement candle respect 50% range level (including developing candle)"
            )

            # SL at bottom of displacement candle (with buffer)
            pattern_sl = candle["low"]

            return {
                "direction": "long",
                "pattern_type": "displacement",
                "pattern_sl_price": pattern_sl,
                "displacement_candle": {
                    "timestamp": str(candle.name),
                    "open": float(candle["open"]),
                    "high": float(candle["high"]),
                    "low": float(candle["low"]),
                    "close": float(candle["close"]),
                    "volume": float(candle["volume"]),
                    "body_size": float(body_size),
                    "range_atr": float(range_atr),
                },
                "pattern_candle": {
                    "timestamp": str(candle.name),
                    "open": float(candle["open"]),
                    "high": float(candle["high"]),
                    "low": float(candle["low"]),
                    "close": float(candle["close"]),
                    "volume": float(candle["volume"]),
                },
            }

        elif direction == "bearish":
            self.logger.debug(
                f"[{symbol}] Checking DISPLACEMENT candle at idx {candle_idx} for BEARISH entry"
            )

            # Must be a bearish candle
            if candle["close"] >= candle["open"]:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Not a bearish candle"
                )
                return None

            # Check strong move (body >= ATR × multiplier)
            if body_size < min_body_required:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Body {body_size:.6f} < required {min_body_required:.6f} (range_ATR={range_atr:.6f} × {self.displacement_atr_multiplier})"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Displacement Step 1 PASSED: Strong body {body_size:.6f} >= {min_body_required:.6f}"
            )

            # Check engulfing: close must be below ALL lows of previous N candles
            engulf_count = self.displacement_engulf_candles
            if candle_idx >= engulf_count:
                for i in range(1, engulf_count + 1):
                    prev_candle = df.iloc[candle_idx - i]
                    if candle["close"] >= prev_candle["low"]:
                        self.logger.debug(
                            f"[{symbol}] Displacement FAILED: Close {candle['close']:.6f} not below prev candle {candle_idx - i} low {prev_candle['low']:.6f}"
                        )
                        return None

                self.logger.debug(
                    f"[{symbol}] Displacement Step 1b PASSED: Close engulfs all {engulf_count} previous candles lows"
                )

            # High must NOT go above the zone (poi_high)
            if candle["high"] > poi_high:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: High {candle['high']:.6f} went ABOVE zone high {poi_high:.6f}"
                )
                return None

            # High must be within tolerance of zone low (can be slightly below zone)
            min_high_level = poi_low * (1 - self.displacement_zone_tolerance)
            if candle["high"] < min_high_level:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: High {candle['high']:.6f} too far from zone (min: {min_high_level:.6f}, tolerance: {self.displacement_zone_tolerance * 100:.2f}%)"
                )
                return None

            self.logger.debug(
                f"[{symbol}] Displacement Step 2 PASSED: High {candle['high']:.6f} within zone proximity [{min_high_level:.6f}, {poi_high:.6f}]"
            )

            # Close must be below the zone
            max_close_level = poi_low * (1 - self.displacement_min_close_distance)
            if candle["close"] >= max_close_level:
                self.logger.debug(
                    f"[{symbol}] Displacement FAILED: Close {candle['close']:.6f} not below zone - margin {max_close_level:.6f}"
                )
                return None

            self.logger.debug(
                f"[{symbol}] DISPLACEMENT CANDLE DETECTED - BEARISH: body={body_size:.6f}, high={candle['high']:.6f}, close={candle['close']:.6f}"
            )

            # Step 3: 50% Range Respect - ALL candles after displacement candle must respect 50% of its range
            # Include the developing candle (latest candle) in the validation
            displacement_candle_range = candle["high"] - candle["low"]
            range_50_level = candle["high"] - (displacement_candle_range * 0.5)
            check_end_idx = len(df)  # Include latest candle (developing candle)

            self.logger.debug(
                f"[{symbol}] Displacement Step 3: Checking candles AFTER displacement candle (idx {candle_idx + 1} to {check_end_idx - 1}), including developing candle"
            )
            self.logger.debug(
                f"[{symbol}] Displacement candle range: {displacement_candle_range:.6f}, 50% range level: {range_50_level:.6f}"
            )

            for check_idx in range(candle_idx + 1, check_end_idx):
                check_candle = df.iloc[check_idx]
                # Must respect 50% of the range (not go above 50% range level)
                if check_candle["high"] > range_50_level:
                    self.logger.debug(
                        f"[{symbol}] Displacement FAILED at Step 3: Candle {check_idx} broke 50% range level ({check_candle['high']:.6f} > {range_50_level:.6f})"
                    )
                    return None

            self.logger.debug(
                f"[{symbol}] Displacement Step 3 PASSED: All candles after displacement candle respect 50% range level (including developing candle)"
            )

            # SL at top of displacement candle (with buffer)
            pattern_sl = candle["high"]

            return {
                "direction": "short",
                "pattern_type": "displacement",
                "pattern_sl_price": pattern_sl,
                "displacement_candle": {
                    "timestamp": str(candle.name),
                    "open": float(candle["open"]),
                    "high": float(candle["high"]),
                    "low": float(candle["low"]),
                    "close": float(candle["close"]),
                    "volume": float(candle["volume"]),
                    "body_size": float(body_size),
                    "range_atr": float(range_atr),
                },
                "pattern_candle": {
                    "timestamp": str(candle.name),
                    "open": float(candle["open"]),
                    "high": float(candle["high"]),
                    "low": float(candle["low"]),
                    "close": float(candle["close"]),
                    "volume": float(candle["volume"]),
                },
            }

        return None

    def _detect_displacement_pattern_in_zone(
        self,
        df: pd.DataFrame,
        direction: str,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """
        Detect displacement candle pattern within a specific POI zone.

        Scans the last N candles for a strong displacement candle that:
        - Cuts through the POI zone
        - Closes outside the zone in the favorable direction

        Args:
            df: DataFrame with candle data
            direction: "bullish" or "bearish" from Service A
            poi_low: Lower boundary of POI zone
            poi_high: Upper boundary of POI zone
            symbol: Trading pair symbol

        Returns:
            Dict with pattern details or None
        """
        if not self.displacement_enabled:
            return None

        self.logger.debug(
            f"[{symbol}] Displacement pattern detection: direction={direction}, zone=[{poi_low:.6f}, {poi_high:.6f}]"
        )

        if len(df) < 3:
            return None

        try:
            # Check last N candles for displacement pattern
            # Skip the developing candle (-1) AND immediate previous candle (-2) - start from -3
            scan_count = min(self.displacement_scan_candles, len(df) - 3)

            self.logger.debug(
                f"[{symbol}] Checking last {scan_count} candles for displacement pattern (skipping developing candle and immediate previous candle)"
            )

            for i in range(
                3, scan_count + 3
            ):  # Start from -3 (skip -1 and -2), go back scan_count candles
                candle = df.iloc[-i]

                self.logger.debug(
                    f"[{symbol}] Checking candle {-i}: O={candle['open']:.6f} H={candle['high']:.6f} L={candle['low']:.6f} C={candle['close']:.6f}"
                )

                result = self._check_displacement_candle(
                    candle, direction, df, symbol, poi_low, poi_high
                )

                if result:
                    self.logger.debug(
                        f"[{symbol}] Displacement pattern FOUND at candle {-i}"
                    )
                    return result

            self.logger.debug(
                f"[{symbol}] No displacement pattern found in last {scan_count} candles"
            )
            return None

        except Exception as e:
            self.logger.debug(f"Error detecting displacement pattern: {e}")
            return None

    def _detect_breakout_candle_in_zone(
        self,
        df: pd.DataFrame,
        market_direction: str,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """
        Breakout Candle (zone-touch + close-through):
        - Bearish bias: bearish candle touches POI zone and CLOSES below zone low -> SHORT
        - Bullish bias: bullish candle touches POI zone and CLOSES above zone high -> LONG

        Scans last N CLOSED candles (excludes latest/developing candle).
        SL is placed at the other extreme of the trigger candle (via pattern_sl_price).
        TP multiplier is fixed via config (breakout_candle_tp_multiplier) and bypasses adaptive TP.
        """
        try:
            if not self.breakout_candle_enabled:
                return None

            if df is None or len(df) < 3:
                return None

            # Explicitly exclude the latest/developing candle
            closed_df = df.iloc[:-1]
            if len(closed_df) < 1:
                return None

            scan_n = max(1, int(self.breakout_candle_scan_candles))
            candles_to_scan = closed_df.tail(scan_n)

            self.logger.debug(
                f"[{symbol}] BreakoutCandle scan: market_direction={market_direction}, "
                f"scan_candles={scan_n}, zone=[{poi_low:.6f}, {poi_high:.6f}]"
            )

            # Prefer the most recent candle that matches
            for rel_idx in range(len(candles_to_scan) - 1, -1, -1):
                candle = candles_to_scan.iloc[rel_idx]

                candle_open = float(candle["open"])
                candle_close = float(candle["close"])
                candle_high = float(candle["high"])
                candle_low = float(candle["low"])

                # Strength filter 1: candle range must be >= ATR × breakout_candle_atr_multiplier
                range_atr = self._calculate_range_atr(
                    closed_df, self.breakout_candle_atr_period
                )
                candle_range = candle_high - candle_low
                min_range_required = range_atr * float(
                    self.breakout_candle_atr_multiplier
                )
                if range_atr > 0 and candle_range < min_range_required:
                    self.logger.debug(
                        f"[{symbol}] BreakoutCandle FAILED strength filter: "
                        f"range {candle_range:.6f} < required {min_range_required:.6f} "
                        f"(ATR={range_atr:.6f} × {self.breakout_candle_atr_multiplier})"
                    )
                    continue

                # Strength filter 2: body must be a large portion of the range (avoid long wicks)
                if candle_range > 0:
                    body_size = abs(candle_close - candle_open)
                    body_ratio = body_size / candle_range
                    if body_ratio < self.breakout_candle_min_body_ratio:
                        self.logger.debug(
                            f"[{symbol}] BreakoutCandle FAILED body ratio: "
                            f"body_ratio={body_ratio:.3f} < min {self.breakout_candle_min_body_ratio:.3f} "
                            f"(body={body_size:.6f}, range={candle_range:.6f})"
                        )
                        continue

                # Touch zone (including wicks): candle range overlaps zone range
                touches_zone = (candle_low <= poi_high) and (candle_high >= poi_low)
                if not touches_zone:
                    continue

                is_bullish = candle_close > candle_open
                is_bearish = candle_close < candle_open

                if market_direction == "bearish":
                    if is_bearish and candle_close < poi_low:
                        self.logger.debug(
                            f"[{symbol}] BreakoutCandle MATCH (SHORT): "
                            f"O:{candle_open:.6f} H:{candle_high:.6f} L:{candle_low:.6f} C:{candle_close:.6f} "
                            f"zone=[{poi_low:.6f},{poi_high:.6f}]"
                        )
                        # pattern_candle must be a dict for MongoDB/JSON (not pandas Series)
                        pattern_candle_dict = {
                            "timestamp": str(candle.name),
                            "open": candle_open,
                            "high": candle_high,
                            "low": candle_low,
                            "close": candle_close,
                            "volume": float(candle.get("volume", 0)),
                        }
                        return {
                            "direction": "short",
                            "pattern_type": "breakout_candle",
                            "pattern_candle": pattern_candle_dict,
                            "pattern_sl_price": candle_high,  # SL at other extreme
                            "tp_multiplier_override": float(
                                self.breakout_candle_tp_multiplier
                            ),
                            "tp_multiplier_source": "breakout_candle",
                            "force_sl_type": "behind_candle",
                        }

                elif market_direction == "bullish":
                    if is_bullish and candle_close > poi_high:
                        self.logger.debug(
                            f"[{symbol}] BreakoutCandle MATCH (LONG): "
                            f"O:{candle_open:.6f} H:{candle_high:.6f} L:{candle_low:.6f} C:{candle_close:.6f} "
                            f"zone=[{poi_low:.6f},{poi_high:.6f}]"
                        )
                        # pattern_candle must be a dict for MongoDB/JSON (not pandas Series)
                        pattern_candle_dict = {
                            "timestamp": str(candle.name),
                            "open": candle_open,
                            "high": candle_high,
                            "low": candle_low,
                            "close": candle_close,
                            "volume": float(candle.get("volume", 0)),
                        }
                        return {
                            "direction": "long",
                            "pattern_type": "breakout_candle",
                            "pattern_candle": pattern_candle_dict,
                            "pattern_sl_price": candle_low,  # SL at other extreme
                            "tp_multiplier_override": float(
                                self.breakout_candle_tp_multiplier
                            ),
                            "tp_multiplier_source": "breakout_candle",
                            "force_sl_type": "behind_candle",
                        }

            return None
        except Exception as e:
            self.logger.error(f"[{symbol}] Error in BreakoutCandle detection: {e}")
            return None

    def _detect_reversal_pattern_in_zone(
        self,
        df: pd.DataFrame,
        direction: str,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        """
        Detect swing point pattern within a specific POI zone.

        Finds a valid Candle A (swing point) that:
        - Has a strong wick showing rejection
        - Body doesn't close outside zone on opposite side
        - Previous N candles respect the swing level
        - All subsequent candles respect the swing level
        - Latest candle closes outside zone in favorable direction

        Args:
            df: DataFrame with candle data
            direction: "bullish" or "bearish" from Service A
            poi_low: Lower boundary of POI zone
            poi_high: Upper boundary of POI zone
            symbol: Trading pair symbol (e.g., "BTCUSDT")

        Returns:
            Dict with pattern details or None
        """
        self.logger.debug(
            f"[{symbol}] Pattern detection called with direction: {direction}, zone: [{poi_low:.6f}, {poi_high:.6f}], candles: {len(df)}"
        )

        if len(df) < 8:
            self.logger.debug(f"[{symbol}] Insufficient candles: {len(df)} < 8")
            return None

        try:
            self.logger.debug(
                f"[{symbol}] Scanning zone [{poi_low:.6f}, {poi_high:.6f}] for {direction} swing points"
            )

            self.logger.debug(f"[{symbol}] Pattern detection lookback: {df}")

            # Look back at candles for potential swing points (excluding developing candle AND immediate previous candle)
            lookback_candles = df.iloc[-(self.pattern_detection_lookback + 1) : -2]

            # Ensure attrs are copied to the sliced dataframe
            if hasattr(df, "attrs"):
                lookback_candles.attrs = df.attrs.copy()

            self.logger.debug(
                f"[{symbol}] Scanning {len(lookback_candles)} candles for swing point candidates"
            )

            # Debug: Show all candles in lookback
            self.logger.debug(f"[{symbol}] Lookback candles:")
            for idx, candle in lookback_candles.iterrows():
                self.logger.debug(
                    f"[{symbol}] Candle {idx}: O:{candle['open']:.6f} H:{candle['high']:.6f} L:{candle['low']:.6f} C:{candle['close']:.6f}"
                )

            # Check each candle as a potential Candle A (swing point)
            candidates_found = 0
            for i in range(len(lookback_candles)):
                candle_a = lookback_candles.iloc[i]

                # Log candle details
                self.logger.debug(
                    f"[{symbol}] Checking candle {i}: [{candle_a['low']:.6f}, {candle_a['high']:.6f}] vs Zone[{poi_low:.6f}, {poi_high:.6f}]"
                )

                # Check if candle touches or is within the POI zone
                candle_in_zone = (
                    poi_low <= candle_a["low"] <= poi_high
                    or poi_low <= candle_a["high"] <= poi_high
                    or (candle_a["low"] <= poi_low and candle_a["high"] >= poi_high)
                )

                if candle_in_zone:
                    candidates_found += 1
                    self.logger.debug(
                        f"[{symbol}] Found swing point candidate #{candidates_found} at idx {i} - validating..."
                    )

                    # Check if this forms a valid swing point pattern
                    pattern_result = self._check_swing_point_pattern(
                        candle_a, direction, df, symbol, poi_low, poi_high
                    )

                    if pattern_result:
                        self.logger.debug(
                            f"[{symbol}] Swing point validation PASSED - returning result"
                        )
                        return pattern_result
                    else:
                        self.logger.debug(
                            f"[{symbol}] Swing point validation FAILED at candle idx {i} "
                            f"O:{candle_a['open']:.6f} H:{candle_a['high']:.6f} "
                            f"L:{candle_a['low']:.6f} C:{candle_a['close']:.6f}"
                        )

            self.logger.debug(
                f"[{symbol}] Scanned {len(lookback_candles)} candles, found {candidates_found} zone-touching candidates"
            )
            # No pattern found in lookback period
            return None

        except Exception as e:
            self.logger.debug(f"Error detecting swing point pattern in zone: {e}")
            return None

    async def _execute_trade(
        self, symbol: str, trade_data: Dict, zone_data: Dict
    ) -> bool:
        """
        Execute market order with SL and TP.

        Args:
            symbol: Trading symbol
            trade_data: Trade details from pattern detection

        Returns:
            True if order executed successfully
        """
        try:
            direction = trade_data.get("direction")
            if direction is None:
                self.logger.error(
                    f"❌ [{symbol}] Invalid trade data - direction is None"
                )
                self.logger.error(f"   Trade data: {trade_data}")
                return False
            pattern_sl_price = trade_data["pattern_sl_price"]

            # Get market structure for TP multiplier (bullish/bearish/ranged)
            market_structure = trade_data.get("market_structure", "ranged")
            tp_multiplier = self._get_tp_multiplier(market_structure)
            tp_multiplier_source = "fixed"  # set to "adaptive" when adaptive TP is used
            atr_used = trade_data.get("atr")
            self.logger.debug(
                f"[{symbol}] Market structure: {market_structure}, TP multiplier: {tp_multiplier}"
            )

            # Entry-type overrides (e.g. Breakout Candle forces a fixed TP multiplier + candle-extreme SL)
            tp_multiplier_override = trade_data.get("tp_multiplier_override")
            if tp_multiplier_override is not None:
                tp_multiplier = float(tp_multiplier_override)
                tp_multiplier_source = trade_data.get(
                    "tp_multiplier_source", "override"
                )
                self.logger.info(
                    f"🎛️  [{symbol}] TP multiplier overridden: {tp_multiplier} ({tp_multiplier_source})"
                )

            sl_type_effective = trade_data.get("force_sl_type") or self.sl_type
            pattern_type = trade_data.get("pattern_type", "swing_point")

            # Get live current price for entry
            try:
                ticker_data = await self.api.get_ticker(symbol)
                entry_price = (
                    float(ticker_data.get("last_price", 0)) if ticker_data else 0
                )
                if entry_price <= 0:
                    self.logger.error(
                        f"❌ [{symbol}] Invalid live price: {entry_price}"
                    )
                    return False
            except Exception as e:
                self.logger.error(f"❌ [{symbol}] Failed to get live price: {e}")
                return False

            # Calculate SL and TP based on SL type configuration
            if sl_type_effective == "liquidity_zone":
                # SL behind liquidity zone (POI zone)
                zone_low = zone_data.get("low", 0)
                zone_high = zone_data.get("high", 0)

                if direction == "long":
                    # Long trade: SL below zone low (behind the liquidity zone)
                    sl_price = zone_low * (1 - self.sl_buffer_percent)

                    # Validate that SL is below entry price
                    if sl_price >= entry_price:
                        self.logger.warning(
                            f"⚠️ [{symbol}] Invalid LONG setup - Zone SL (${sl_price:.6f}) >= Entry (${entry_price:.6f})"
                        )
                        self.logger.warning(
                            f"   Zone low: {zone_low:.6f}, Zone high: {zone_high:.6f}"
                        )
                        return False

                    sl_distance = entry_price - sl_price
                    raw_distance_pct = (sl_distance / entry_price) * 100
                    cap_pct = self.adaptive_tp_max_sl_distance_pct_cap
                    if (
                        cap_pct is not None
                        and cap_pct > 0
                        and raw_distance_pct > cap_pct
                    ):
                        # Clamp SL distance to cap% of entry (move SL closer)
                        sl_distance = entry_price * (cap_pct / 100.0)
                        sl_price = entry_price - sl_distance
                        self.logger.warning(
                            f"⚠️ [{symbol}] SL clamped: {raw_distance_pct:.3f}% -> {cap_pct:.3f}% (SL moved to ${sl_price:.6f})"
                        )
                    if tp_multiplier_override is None:
                        m, used_pct, src = self._get_pattern_tp_multiplier(
                            pattern_type, sl_distance, entry_price
                        )
                        if src != "fixed" and m > 0:
                            tp_multiplier = m
                            tp_multiplier_source = src
                            self.logger.debug(
                                f"[{symbol}] Adaptive TP ({src}): sl_dist_pct_used={used_pct:.3f}% -> multiplier {tp_multiplier}"
                            )
                    tp_price = entry_price + (sl_distance * tp_multiplier)
                    self.logger.info(
                        f"   SL Type: Liquidity Zone (behind zone low: {zone_low:.6f})"
                    )
                else:  # short
                    # Short trade: SL above zone high (behind the liquidity zone)
                    sl_price = zone_high * (1 + self.sl_buffer_percent)

                    # Validate that SL is above entry price
                    if sl_price <= entry_price:
                        self.logger.warning(
                            f"⚠️ [{symbol}] Invalid SHORT setup - Zone SL (${sl_price:.6f}) <= Entry (${entry_price:.6f})"
                        )
                        self.logger.warning(
                            f"   Zone low: {zone_low:.6f}, Zone high: {zone_high:.6f}"
                        )
                        return False

                    sl_distance = sl_price - entry_price
                    raw_distance_pct = (sl_distance / entry_price) * 100
                    cap_pct = self.adaptive_tp_max_sl_distance_pct_cap
                    if (
                        cap_pct is not None
                        and cap_pct > 0
                        and raw_distance_pct > cap_pct
                    ):
                        # Clamp SL distance to cap% of entry (move SL closer)
                        sl_distance = entry_price * (cap_pct / 100.0)
                        sl_price = entry_price + sl_distance
                        self.logger.warning(
                            f"⚠️ [{symbol}] SL clamped: {raw_distance_pct:.3f}% -> {cap_pct:.3f}% (SL moved to ${sl_price:.6f})"
                        )
                    distance_pct_used = None
                    if tp_multiplier_override is None:
                        m, used_pct, src = self._get_pattern_tp_multiplier(
                            pattern_type, sl_distance, entry_price
                        )
                        distance_pct_used = used_pct
                        if src != "fixed" and m > 0:
                            tp_multiplier = m
                            tp_multiplier_source = src
                            self.logger.debug(
                                f"[{symbol}] Adaptive TP ({src}): sl_dist_pct_used={used_pct:.3f}% -> multiplier {tp_multiplier}"
                            )
                    tp_price = entry_price - (sl_distance * tp_multiplier)
                    self.logger.info(
                        f"   SL Type: Liquidity Zone (behind zone high: {zone_high:.6f})"
                    )
            else:  # sl_type == "behind_candle" (default)
                # SL at pattern candle extreme (current implementation)
                if direction == "long":
                    # Long trade: SL below candle low (with buffer for breathing room)
                    sl_price = pattern_sl_price * (1 - self.sl_buffer_percent)

                    # Validate that SL is below entry price
                    if sl_price >= entry_price:
                        self.logger.warning(
                            f"⚠️ [{symbol}] Invalid LONG setup - Pattern SL (${sl_price:.6f}) >= Entry (${entry_price:.6f})"
                        )
                        self.logger.warning(
                            f"   Pattern SL from candle low: {pattern_sl_price:.6f}"
                        )
                        return False

                    sl_distance = entry_price - sl_price  # Distance from entry to SL
                    raw_distance_pct = (sl_distance / entry_price) * 100
                    cap_pct = self.adaptive_tp_max_sl_distance_pct_cap
                    if (
                        cap_pct is not None
                        and cap_pct > 0
                        and raw_distance_pct > cap_pct
                    ):
                        # Clamp SL distance to cap% of entry (move SL closer)
                        sl_distance = entry_price * (cap_pct / 100.0)
                        sl_price = entry_price - sl_distance
                        self.logger.warning(
                            f"⚠️ [{symbol}] SL clamped: {raw_distance_pct:.3f}% -> {cap_pct:.3f}% (SL moved to ${sl_price:.6f})"
                        )
                    distance_pct_used = None
                    if tp_multiplier_override is None:
                        m, used_pct, src = self._get_pattern_tp_multiplier(
                            pattern_type, sl_distance, entry_price
                        )
                        distance_pct_used = used_pct
                        if src != "fixed" and m > 0:
                            tp_multiplier = m
                            tp_multiplier_source = src
                            self.logger.debug(
                                f"[{symbol}] Adaptive TP ({src}): sl_dist_pct_used={used_pct:.3f}% -> multiplier {tp_multiplier}"
                            )
                    tp_price = entry_price + (
                        sl_distance * tp_multiplier
                    )  # TP at multiplier distance above
                    self.logger.info(
                        f"   SL Type: Behind Candle (candle low: {pattern_sl_price:.6f})"
                    )
                else:  # short
                    # Short trade: SL above candle high (with buffer for breathing room)
                    sl_price = pattern_sl_price * (1 + self.sl_buffer_percent)

                    # Validate that SL is above entry price
                    if sl_price <= entry_price:
                        self.logger.warning(
                            f"⚠️ [{symbol}] Invalid SHORT setup - Pattern SL (${sl_price:.6f}) <= Entry (${entry_price:.6f})"
                        )
                        self.logger.warning(
                            f"   Pattern SL from candle high: {pattern_sl_price:.6f}"
                        )
                        return False

                    sl_distance = sl_price - entry_price  # Distance from entry to SL
                    raw_distance_pct = (sl_distance / entry_price) * 100
                    cap_pct = self.adaptive_tp_max_sl_distance_pct_cap
                    if (
                        cap_pct is not None
                        and cap_pct > 0
                        and raw_distance_pct > cap_pct
                    ):
                        # Clamp SL distance to cap% of entry (move SL closer)
                        sl_distance = entry_price * (cap_pct / 100.0)
                        sl_price = entry_price + sl_distance
                        self.logger.warning(
                            f"⚠️ [{symbol}] SL clamped: {raw_distance_pct:.3f}% -> {cap_pct:.3f}% (SL moved to ${sl_price:.6f})"
                        )
                    distance_pct_used = None
                    if tp_multiplier_override is None:
                        m, used_pct, src = self._get_pattern_tp_multiplier(
                            pattern_type, sl_distance, entry_price
                        )
                        distance_pct_used = used_pct
                        if src != "fixed" and m > 0:
                            tp_multiplier = m
                            tp_multiplier_source = src
                            self.logger.debug(
                                f"[{symbol}] Adaptive TP ({src}): sl_dist_pct_used={used_pct:.3f}% -> multiplier {tp_multiplier}"
                            )
                    tp_price = entry_price - (
                        sl_distance * tp_multiplier
                    )  # TP at multiplier distance below
                    self.logger.info(
                        f"   SL Type: Behind Candle (candle high: {pattern_sl_price:.6f})"
                    )

            # Check if symbol already has an open position
            try:
                open_positions = await self.api.get_open_positions()

                active_pos = [
                    item["pair"].replace("B-", "").replace("_", "")
                    for item in open_positions
                    if item["active_pos"] != 0.0
                ]

                self.logger.info(f"[{symbol}] Active positions: {active_pos}")

                if symbol in active_pos:
                    self.logger.info(f"[{symbol}] Symbol already has an open position")
                    return False

            except Exception as e:
                self.logger.warning(
                    f"⚠️ [{symbol}] Could not check for active positions: {e}"
                )
                self.logger.warning(
                    "   Proceeding with order placement (position check failed)"
                )

            # No POI zone validation needed - reversal pattern already validated within zone

            self.logger.info(f"📈 [{symbol}] Executing {direction.upper()} trade")
            self.logger.info(f"   Live Entry Price: ${entry_price:.6f} (from API)")
            if sl_type_effective == "liquidity_zone":
                zone_low = zone_data.get("low", 0)
                zone_high = zone_data.get("high", 0)
                if direction == "long":
                    self.logger.info(
                        f"   SL: ${sl_price:.6f} (Zone low: ${zone_low:.6f} - {self.sl_buffer_percent * 100:.2f}% buffer)"
                    )
                else:
                    self.logger.info(
                        f"   SL: ${sl_price:.6f} (Zone high: ${zone_high:.6f} + {self.sl_buffer_percent * 100:.2f}% buffer)"
                    )
            else:  # behind_candle
                if direction == "long":
                    self.logger.info(
                        f"   SL: ${sl_price:.6f} (Candle low: ${pattern_sl_price:.6f} - {self.sl_buffer_percent * 100:.2f}% buffer)"
                    )
                else:
                    self.logger.info(
                        f"   SL: ${sl_price:.6f} (Candle high: ${pattern_sl_price:.6f} + {self.sl_buffer_percent * 100:.2f}% buffer)"
                    )
            self.logger.info(f"   SL Distance: {sl_distance:.6f} (entry to SL)")
            self.logger.info(
                f"   TP: ${tp_price:.6f} ({sl_distance * tp_multiplier:.6f} reward, {tp_multiplier}x multiplier)"
            )
            risk_reward = abs(tp_price - entry_price) / sl_distance
            self.logger.info(f"   Risk-Reward: {risk_reward:.2f}:1")

            # 💰 Service C: Position Sizing & Execution
            trade_value_usdt = (
                self.config.get("strategy", {})
                .get("smart_money_execution", {})
                .get("trade_amount_usdt", 10.0)
            )
            quantity = trade_value_usdt / entry_price  # Quantity needed for $10 value

            self.logger.info(f"💰 [{symbol}] POSITION SIZING - SERVICE C:")
            self.logger.info(
                f"   Configured Trade Amount: ${trade_value_usdt:.2f} USDT"
            )
            self.logger.info(f"   Entry Price: ${entry_price:.6f}")
            self.logger.info(f"   Calculated Quantity: {quantity:.6f} units")
            self.logger.info(
                f"   Expected Position Value: ${(quantity * entry_price):.2f} USDT"
            )

            # Ensure minimum quantity to avoid rounding to zero
            if quantity < 0.001:
                self.logger.warning(
                    f"[{symbol}] Quantity {quantity:.6f} too small, using minimum 0.001"
                )
                quantity = 0.001

            # 🚀 Service C: Order Execution
            self.logger.info(f"🚀 [{symbol}] ORDER EXECUTION - SERVICE C:")
            self.logger.info("   Exchange: CoinDCX Futures")
            self.logger.info(f"   Symbol: {symbol}")
            self.logger.info(f"   Side: {'BUY' if direction == 'long' else 'SELL'}")
            self.logger.info("   Order Type: MARKET")
            self.logger.info(f"   Quantity: {quantity:.6f} units")
            self.logger.info(f"   Stop Loss: {sl_price:.6f}")
            self.logger.info(f"   Take Profit: {tp_price:.6f}")

            # Get current market price for execution context
            current_market_price = None
            try:
                ticker_data = await self.api.get_ticker(symbol)
                if ticker_data and "last_price" in ticker_data:
                    current_market_price = ticker_data["last_price"]
                    self.logger.info(
                        f"   Current Market Price: {current_market_price:.6f}"
                    )
                    self.logger.info(
                        f"   Slippage Check: {abs(current_market_price - entry_price) / entry_price * 100:.2f}% from signal"
                    )
                else:
                    self.logger.warning("   Current Price: Unavailable")
            except Exception as e:
                self.logger.warning(f"   Current Price: Error retrieving ({e})")

            # Place market order
            self.logger.info(f"📡 [{symbol}] SENDING ORDER TO API...")
            order_result = await self.api.place_order(
                pair=symbol,
                price=current_market_price,  # MARKET orders don't need price parameter
                side="buy" if direction == "long" else "sell",
                order_type="MARKET",
                quantity=quantity,
                stop_loss=sl_price,
                take_profit=tp_price,
            )

            if order_result:
                self.logger.info(f"✅ [{symbol}] Order executed successfully")

                # sl_atr_ratio and adaptive TP info for MongoDB/frontend
                sl_atr_ratio = (
                    (sl_distance / atr_used) if atr_used and atr_used > 0 else None
                )
                sl_distance_pct = (sl_distance / entry_price) * 100
                # Store trade data in Redis (and passed to MongoDB)
                # Use UTC for timestamps so analytics (e.g. session win rate) classify correctly
                _utc_now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                execution_data = {
                    "symbol": symbol,
                    "direction": direction,
                    "entry_price": entry_price,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "quantity": quantity,
                    "timestamp": _utc_now,
                    "pattern_candle": trade_data["pattern_candle"],
                    "order_result": order_result,
                    # SL/TP levels and adaptive TP (for MongoDB + frontend)
                    "pattern_sl_price": pattern_sl_price,
                    "sl_distance": sl_distance,
                    "sl_distance_pct": sl_distance_pct,
                    "atr": atr_used,
                    "sl_atr_ratio": sl_atr_ratio,
                    "tp_multiplier_used": tp_multiplier,
                    "tp_multiplier_source": tp_multiplier_source,
                }

                redis_key = self._get_redis_key(symbol)
                await self.redis_client.setex(
                    redis_key, self.execution_ttl, json.dumps(execution_data)
                )

                # Save comprehensive trade data to MongoDB
                await self._save_trade_to_mongodb(
                    symbol=symbol,
                    direction=direction,
                    trade_data=trade_data,
                    execution_data=execution_data,
                    zone_data=zone_data,
                    order_result=order_result,
                    market_price=current_market_price,
                    risk_reward=risk_reward,
                    sl_distance=sl_distance,
                    tp_distance=abs(tp_price - entry_price),
                )

                return True
            else:
                self.logger.error(f"❌ [{symbol}] Order execution failed")
                return False

        except Exception as e:
            self.logger.error(f"[{symbol}] Error executing trade: {e}")
            return False

    async def _save_trade_to_mongodb(
        self,
        symbol: str,
        direction: str,
        trade_data: Dict,
        execution_data: Dict,
        zone_data: Dict,
        order_result: Dict,
        market_price: Optional[float],
        risk_reward: float,
        sl_distance: float,
        tp_distance: float,
        exit_order_result: Optional[Dict] = None,
        exit_reason: Optional[str] = None,
    ) -> None:
        """
        Save comprehensive trade data to MongoDB for analysis and record-keeping.

        Args:
            symbol: Trading symbol
            direction: Trade direction (long/short)
            trade_data: Pattern detection data
            execution_data: Order execution details
            poi_low: Lower boundary of POI zone
            poi_high: Upper boundary of POI zone
            order_result: API order response
            market_price: Current market price at execution
            risk_reward: Risk-reward ratio
            sl_distance: Distance from entry to stop loss
            tp_distance: Distance from entry to take profit
        """
        try:
            # Initialize MongoDB storage if not already done
            if self.mongodb_storage is None and self.mongodb_enabled:
                mongodb_config = self.config.get("mongodb", {})
                self.mongodb_storage = await get_mongodb_storage(
                    host=mongodb_config.get("host", "localhost"),
                    port=mongodb_config.get("port", 27017),
                    database=mongodb_config.get("database", "smart_money_trading"),
                    username=mongodb_config.get("username"),
                    password=mongodb_config.get("password"),
                    logger=self.logger,
                )
                if self.mongodb_storage is None:
                    self.logger.warning(
                        "⚠️ MongoDB not available - trade data not saved"
                    )
                    return

            # Get market structure data from Redis (direction data from Service A)
            direction_data = await self._get_direction_data(symbol)

            # Extract order ID from CoinDCX API response format
            # CoinDCX returns an array of orders, each with an "id" field
            if isinstance(order_result, list) and len(order_result) > 0:
                order_data = order_result[0]  # Get first order from array
                order_id = order_data.get("id")
            elif isinstance(order_result, dict):
                # Fallback for single order response format
                order_id = order_result.get("order_id") or order_result.get("id")
            else:
                order_id = None

            # Build comprehensive trade record (UTC timestamps for session/analytics)
            _utc_ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            trade_record = {
                # Basic trade information
                "symbol": symbol,
                "direction": direction,
                "order_type": "MARKET",
                "timestamp": _utc_ts,
                "execution_timestamp": _utc_ts,
                # Entry details
                "entry_price": execution_data["entry_price"],
                "quantity": execution_data["quantity"],
                "trade_value_usdt": execution_data["quantity"]
                * execution_data["entry_price"],
                # Risk management
                "stop_loss_price": execution_data["sl_price"],
                "take_profit_price": execution_data["tp_price"],
                "sl_distance": sl_distance,
                "tp_distance": tp_distance,
                "risk_reward_ratio": risk_reward,
                # Adaptive TP and SL/ATR (for frontend / show_sl_tp_levels parity)
                "atr": execution_data.get("atr"),
                "sl_atr_ratio": execution_data.get("sl_atr_ratio"),
                "sl_distance_pct": execution_data.get("sl_distance_pct"),
                "tp_multiplier_used": execution_data.get("tp_multiplier_used"),
                "tp_multiplier_source": execution_data.get("tp_multiplier_source"),
                # POI Zone information (comprehensive)
                "poi_zone": {
                    "low": zone_data.get("low", 0),
                    "high": zone_data.get("high", 0),
                    "type": zone_data.get("type", "unknown"),
                    "confidence": zone_data.get("confidence", 0),
                    "size_percent": (
                        (zone_data.get("high", 0) - zone_data.get("low", 0))
                        / execution_data["entry_price"]
                    )
                    * 100,
                    "origin_candle": zone_data.get("origin_candle", {}),
                    "raw_low": zone_data.get("raw_low", zone_data.get("low", 0)),
                    "raw_high": zone_data.get("raw_high", zone_data.get("high", 0)),
                },
                # Legacy fields for backward compatibility
                "poi_zone_low": zone_data.get("low", 0),
                "poi_zone_high": zone_data.get("high", 0),
                "poi_zone_size_percent": (
                    (zone_data.get("high", 0) - zone_data.get("low", 0))
                    / execution_data["entry_price"]
                )
                * 100,
                "poi_zone_type": zone_data.get("type", "unknown"),
                # Market structure from Service A
                "market_structure": direction_data.get("direction", "unknown")
                if direction_data
                else "unknown",
                "swing_highs": direction_data.get("filtered_highs", [])
                if direction_data
                else [],
                "swing_lows": direction_data.get("filtered_lows", [])
                if direction_data
                else [],
                "candles_analyzed": direction_data.get("candles_analyzed", 0)
                if direction_data
                else 0,
                # Pattern details
                "pattern_candle": trade_data["pattern_candle"],
                "pattern_sl_price": trade_data["pattern_sl_price"],
                "pattern_timestamp": trade_data["pattern_candle"]["timestamp"],
                # Displacement candle details (if pattern is displacement)
                "displacement_candle": trade_data.get("displacement_candle"),
                # Swing candle details (if pattern is swing_point)
                "swing_candle": trade_data.get("swing_candle"),
                # Market conditions
                "market_price_at_execution": market_price,
                "slippage_percent": (
                    abs(market_price - execution_data["entry_price"])
                    / execution_data["entry_price"]
                    * 100
                    if market_price
                    else None
                ),
                "order_id": order_id or "unknown",
                "exchange": "CoinDCX Futures",
                # Service metadata
                "service": "smart_money_execution",
                "service_version": "C_v1.0",
                "config": {
                    "timeframe": self.timeframe,
                    "candles_required": self.candles_required,
                    "pattern_detection_lookback": self.pattern_detection_lookback,
                    "confirmation_margin_percent": self.confirmation_margin_percent,
                    "wick_respect_tolerance": self.wick_respect_tolerance,
                    "wick_respect_ratio": self.wick_respect_ratio,
                    "adaptive_tp_max_sl_distance_pct_cap": self.adaptive_tp_max_sl_distance_pct_cap,
                    "adaptive_tp_enforce_max_sl_distance_pct": self.adaptive_tp_enforce_max_sl_distance_pct,
                    "tp_multiplier": self._get_tp_multiplier(
                        trade_data.get("market_structure", "ranged")
                    ),
                },
                # Additional context
                "trend_direction": "bullish" if direction == "long" else "bearish",
                "pattern_type": trade_data.get(
                    "pattern_type", "swing_point"
                ),  # "swing_point" or "displacement"
                "zone_touch_type": "A(in_zone) B(in_zone)",  # Both candles in zone
                # Performance tracking
                "unrealized_pnl": 0.0,
                "realized_pnl": 0.0,
                "status": "open",  # open, closed, cancelled
                "exit_reason": None,
                # Audit trail
                "created_at": _utc_ts,
                "last_updated": _utc_ts,
            }

            # Save to MongoDB (storage is guaranteed to be initialized at this point)
            assert self.mongodb_storage is not None, (
                "MongoDB storage should be initialized"
            )
            success = await self.mongodb_storage.save_order_execution(trade_record)

            if success:
                order_id_display = order_id or "unknown"
                self.logger.info(
                    f"💾 [{symbol}] Trade data saved to MongoDB: {order_id_display}"
                )
            else:
                self.logger.warning(
                    f"⚠️ [{symbol}] Failed to save trade data to MongoDB"
                )

        except Exception as e:
            self.logger.error(f"❌ [{symbol}] Error saving trade to MongoDB: {e}")

    async def _get_direction_data(self, symbol: str) -> Optional[Dict]:
        """
        Retrieve direction data from Redis for the given symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Direction data dictionary or None if not found
        """
        try:
            redis_key = f"{self.key_prefix}:direction:{symbol}"
            data = await self.redis_client.get(redis_key)

            if data:
                return json.loads(data)
            return None

        except Exception as e:
            self.logger.debug(f"Could not retrieve direction data for {symbol}: {e}")
            return None

    async def _analyze_symbol(self, symbol: str) -> None:
        """
        Analyze a single symbol for execution patterns.

        Args:
            symbol: Trading symbol to analyze
        """
        try:
            # Get fresh direction data from Service A
            direction_data = await self._get_direction_data(symbol)
            if not direction_data:
                self.logger.debug(f"[{symbol}] No direction data available")
                return

            direction = direction_data.get("direction")
            self.logger.debug(f"[{symbol}] Direction from Service A: {direction}")

            if not direction:
                self.logger.debug(f"[{symbol}] No direction data available")
                return

            # Get liquidation zone data from Service B
            liquidation_key = self._get_liquidation_key(symbol)
            zone_data = await self.redis_client.get(liquidation_key)

            if not zone_data:
                self.logger.debug(
                    f"[{symbol}] No liquidation zone data found for key: {liquidation_key}"
                )
                return

            self.logger.debug(f"[{symbol}] Retrieved zone data: {zone_data[:200]}...")

            try:
                zone_info = json.loads(zone_data)
                self.logger.debug(
                    f"[{symbol}] Zone data keys: {list(zone_info.keys())}"
                )

                # Extract liquidation zones
                liquidation_zones = zone_info.get("liquidation_zones", [])
                self.logger.debug(
                    f"[{symbol}] Loaded {len(liquidation_zones)} zones from Service B"
                )

                if not liquidation_zones:
                    self.logger.debug(f"[{symbol}] No liquidation zones found")
                    return

                if not direction:
                    self.logger.debug(f"[{symbol}] No direction data available")
                    return

                # 🔍 Service A: Direction Analysis Details (from zone data)
                service_a_direction = direction
                candles_analyzed = (
                    direction_data.get("candles_analyzed", 0)
                    if isinstance(direction_data, dict)
                    else 0
                )
                last_candle = (
                    direction_data.get("last_candle", {})
                    if isinstance(direction_data, dict)
                    else {}
                )
                zone_count = len(liquidation_zones)

                self.logger.info(
                    f"🔍 [{symbol}] DIRECTION FROM SERVICE A (via Service B):"
                )
                self.logger.info(f"   Market Direction: {service_a_direction.upper()}")
                self.logger.info(f"   Analysis Window: {candles_analyzed} candles")
                self.logger.info(f"   POI Zones Available: {zone_count}")
                if last_candle and isinstance(last_candle, dict):
                    self.logger.info(
                        f"   Last Candle: O:{last_candle.get('open', 0):.6f} H:{last_candle.get('high', 0):.6f} L:{last_candle.get('low', 0):.6f} C:{last_candle.get('close', 0):.6f}"
                    )
                self.logger.info(
                    f"   Bias: {'BULLISH' if service_a_direction == 'bullish' else 'BEARISH' if service_a_direction == 'bearish' else 'NEUTRAL'}"
                )

                if not liquidation_zones:
                    self.logger.debug(f"[{symbol}] No liquidation zones found")
                    return

                self.logger.info(
                    f"📍 [{symbol}] POI ZONES FROM SERVICE B: {len(liquidation_zones)} zones"
                )

                for i, zone in enumerate(liquidation_zones):
                    # Initialize zone variables to ensure they're always defined
                    poi_low = zone.get("low", 0)
                    poi_high = zone.get("high", 0)
                    zone_type = zone.get("type", "unknown")
                    confidence = zone.get("confidence", 0)
                    zone_size_percent = 0.0  # Initialize to ensure it's always defined

                    # Calculate zone size percentage
                    zone_size_percent = (
                        ((poi_high - poi_low) / poi_low * 100) if poi_low > 0 else 0
                    )

                    self.logger.info(
                        f"   Zone #{i + 1}: {zone_type.upper()} [{poi_low:.6f}, {poi_high:.6f}] ({zone_size_percent:.2f}%)"
                    )

                # Get live current price from API
                try:
                    ticker_data = await self.api.get_ticker(symbol)
                    current_price = (
                        float(ticker_data.get("last_price", 0)) if ticker_data else 0
                    )
                except Exception as e:
                    self.logger.warning(
                        f"[{symbol}] Failed to get live price: {e}, using cached price"
                    )
                    # Use last price from first zone as fallback
                    current_price = (
                        liquidation_zones[0].get("last_price", 0)
                        if liquidation_zones
                        else 0
                    )

                self.logger.info(f"   Current Price: {current_price:.6f}")

            except json.JSONDecodeError:
                self.logger.warning(f"[{symbol}] Invalid zone data format")
                return

            # Fetch 5-minute candle data
            df = await self.api.get_klines(
                pair=symbol, interval=self.timeframe, limit=self.candles_required
            )

            if (
                df is None or len(df) < self.analysis_candles
            ):  # Need analysis_candles for analysis
                self.logger.debug(
                    f"[{symbol}] Insufficient 5m candle data: got {len(df) if df is not None else 0}, need {self.analysis_candles}"
                )
                return

            # Set symbol on dataframe for logging
            if not hasattr(df, "attrs"):
                df.attrs = {}
            df.attrs["symbol"] = symbol
            self.logger.debug(
                f"[{symbol}] Set symbol attribute on main dataframe: {df.attrs}"
            )

            # Use all candles for analysis (include the latest complete candle)
            df_analysis = df  # Include all candles including the latest
            # Copy symbol attribute to analysis dataframe
            if not hasattr(df_analysis, "attrs"):
                df_analysis.attrs = {}
            df_analysis.attrs["symbol"] = symbol
            self.logger.debug(
                f"[{symbol}] Set symbol attribute on analysis dataframe: {df_analysis.attrs}"
            )

            if len(df_analysis) < self.analysis_candles:
                self.logger.debug(
                    f"[{symbol}] Not enough complete candles for analysis: {len(df_analysis)} < {self.analysis_candles}"
                )
                return

            # Check ALL POI zones for reversal patterns
            trade_executed = False

            for i, zone in enumerate(liquidation_zones):
                poi_low = zone.get("low", 0)
                poi_high = zone.get("high", 0)
                zone_type = zone.get("type", "unknown")
                confidence = zone.get("confidence", 0)
                zone_size_percent = (
                    ((poi_high - poi_low) / poi_low * 100) if poi_low > 0 else 0
                )

                # Validate zone data
                if poi_low <= 0 or poi_high <= 0 or poi_high <= poi_low:
                    self.logger.debug(
                        f"[{symbol}] Skipping invalid zone #{i + 1}: [{poi_low:.6f}, {poi_high:.6f}]"
                    )
                    continue

                self.logger.debug(
                    f"[{symbol}] Checking Zone #{i + 1} [{poi_low:.6f}, {poi_high:.6f}] for patterns"
                )

                # Pattern priority (configurable enable/disable):
                # 1) Breakout Candle → 2) Swing Point → 3) Displacement
                pattern = None

                # Try Pattern 1: Breakout Candle (if enabled)
                if self.breakout_candle_enabled:
                    self.logger.debug(
                        f"[{symbol}] Trying BreakoutCandle (zone-touch + close-through)..."
                    )
                    pattern = self._detect_breakout_candle_in_zone(
                        df_analysis, direction, poi_low, poi_high, symbol
                    )
                    if not pattern or pattern.get("direction") is None:
                        self.logger.debug(
                            f"[{symbol}] No breakout candle pattern, trying next..."
                        )

                # Try Pattern 2: Swing Point Pattern (if enabled and no pattern yet)
                if (
                    not pattern or pattern.get("direction") is None
                ) and self.swing_point_enabled:
                    pattern = self._detect_reversal_pattern_in_zone(
                        df_analysis, direction, poi_low, poi_high, symbol
                    )
                    if not pattern or pattern.get("direction") is None:
                        self.logger.debug(
                            f"[{symbol}] No swing point pattern, trying next..."
                        )

                # Try Pattern 3: Displacement Candle Pattern (if enabled and no pattern yet)
                if (
                    not pattern or pattern.get("direction") is None
                ) and self.displacement_enabled:
                    self.logger.debug(f"[{symbol}] Trying displacement pattern...")
                    pattern = self._detect_displacement_pattern_in_zone(
                        df_analysis, direction, poi_low, poi_high, symbol
                    )

                if pattern and pattern.get("direction") is not None:
                    # Add comprehensive zone information to pattern
                    pattern["zone_index"] = i
                    pattern["poi_zone"] = {
                        "low": poi_low,
                        "high": poi_high,
                        "type": zone_type,
                        "confidence": confidence,
                        "size_percent": zone_size_percent,
                        "origin_candle": zone.get("origin_candle", {}),
                        "raw_low": zone.get("raw_low", poi_low),
                        "raw_high": zone.get("raw_high", poi_high),
                    }

                if pattern and pattern.get("direction") is not None:
                    # Add zone information to pattern
                    pattern["zone_index"] = i
                    pattern["poi_low"] = poi_low
                    pattern["poi_high"] = poi_high
                    pattern["zone_type"] = zone_type
                    # Add market structure (bullish/bearish/ranged) from Service A
                    pattern["market_structure"] = (
                        direction  # direction here is still the market direction
                    )

                    # 🎯 Service C: Pattern Detection Analysis
                    trade_direction = pattern["direction"]  # This is long/short
                    pattern_sl_price = pattern["pattern_sl_price"]
                    candle = pattern["pattern_candle"]

                    self.logger.info(
                        f"🎯 [{symbol}] REVERSAL PATTERN DETECTED - SERVICE C:"
                    )
                    self.logger.info(
                        f"   Zone #{i + 1}: {zone_type.upper()} [{poi_low:.6f}, {poi_high:.6f}]"
                    )
                    self.logger.info(
                        f"   Signal Type: {trade_direction.upper()} reversal at POI zone"
                    )
                    self.logger.info(
                        f"   Pattern Candle: O:{candle['open']:.6f} H:{candle['high']:.6f} L:{candle['low']:.6f} C:{candle['close']:.6f}"
                    )
                    self.logger.info(
                        f"   Reversal: Price reversed from {'bullish' if trade_direction == 'short' else 'bearish'} to {trade_direction}"
                    )
                    pattern_type = pattern.get("pattern_type", "swing_point")
                    if pattern_type == "swing_point":
                        candle_ref = "Candle A"
                    elif pattern_type == "breakout_candle":
                        candle_ref = "Breakout candle"
                    else:
                        candle_ref = "Displacement candle"

                    if trade_direction == "long":
                        self.logger.info(
                            f"   Pattern SL Level: ${pattern_sl_price:.6f} (from {candle_ref} low)"
                        )
                    else:
                        self.logger.info(
                            f"   Pattern SL Level: ${pattern_sl_price:.6f} (from {candle_ref} high)"
                        )

                    # ATR for adaptive TP multiplier (sl_distance/ATR → R:R).
                    # Used in _execute_trade when adaptive_tp_enabled; see docs/algorithm.md.
                    pattern["atr"] = self._calculate_range_atr(
                        df_analysis, self.adaptive_tp_atr_period
                    )
                    # Execute trade
                    success = await self._execute_trade(symbol, pattern, zone)

                    if success:
                        self.logger.info(f"✅ [{symbol}] TRADE EXECUTION COMPLETE:")
                        self.logger.info("   Status: Order placed successfully")
                        self.logger.info("   Next: Monitor for fill confirmation")
                        trade_executed = True
                        break  # Only execute one trade per symbol per cycle
                    else:
                        self.logger.warning(f"⚠️ [{symbol}] TRADE EXECUTION SKIPPED:")
                        self.logger.warning("   Status: Trade not executed")
                        self.logger.warning(
                            "   Reason: Active position already exists or validation failed"
                        )

            if not trade_executed:
                self.logger.debug(
                    f"[{symbol}] No reversal pattern detected in any zone - conditions not met"
                )

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in execution analysis: {e}")

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all active symbols."""
        self.logger.info("🔄 Starting execution analysis cycle")

        start_time = asyncio.get_event_loop().time()

        try:
            # Get symbols with active POI zones
            active_symbols = await self._get_active_symbols()

            # Log total symbols with zone data available
            total_symbols_with_zones = len(active_symbols)
            self.logger.info(
                f"🎯 Execution cycle: {total_symbols_with_zones} symbols have zone data available"
            )

            if not active_symbols:
                self.logger.info("ℹ️ No symbols with active POI zones")
                return

            # Analyze each active symbol concurrently
            tasks = [self._analyze_symbol(symbol) for symbol in active_symbols]
            await asyncio.gather(*tasks, return_exceptions=True)

        except Exception as e:
            self.logger.error(f"Error in execution cycle: {e}")

        cycle_time = asyncio.get_event_loop().time() - start_time
        self.logger.info(f"✅ Execution cycle completed in {cycle_time:.2f} seconds")

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the execution service continuously.

        Args:
            interval_seconds: Override default analysis interval
        """
        if interval_seconds:
            self.analysis_interval_seconds = interval_seconds

        self.logger.info(
            "🎯 Starting Execution Service (Service C) - Pattern Execution"
        )
        self.logger.info(
            f"   Analysis interval: {self.analysis_interval_seconds} seconds"
        )
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()

                # Wait for next cycle
                await asyncio.sleep(self.analysis_interval_seconds)

            except Exception as e:
                self.logger.error(f"Error in execution service loop: {e}")
                await asyncio.sleep(60)  # Wait before retrying


async def main():
    """Main entry point for the execution service."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Smart Money Concept - Execution Service"
    )
    parser.add_argument(
        "--config", default="../config.yaml", help="Path to config file"
    )
    parser.add_argument(
        "--interval", type=int, default=60, help="Analysis interval in seconds"
    )

    args = parser.parse_args()

    service = ExecutionService(config_path=args.config)
    await service.run_service(interval_seconds=args.interval)


if __name__ == "__main__":
    asyncio.run(main())
