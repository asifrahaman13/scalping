import asyncio
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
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

        # Service configuration
        self.analysis_interval_seconds = 60  # Run every 1 minute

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
        # Wick validation applied to previous N candles + failed auction check
        self.min_wick_ratio = smc_config.get("min_wick_ratio", 0.2)
        self.wick_respect_candles = smc_config.get(
            "wick_respect_candles", 5
        )  # Number of candles that must respect wick level
        self.confirmation_margin_percent = smc_config.get(
            "confirmation_margin_percent", 0.0015
        )
        self.wick_respect_tolerance = smc_config.get(
            "wick_respect_tolerance", 0.002
        )  # 0.2% tolerance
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

        # File handler
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)
        file_handler = logging.FileHandler(log_dir / "service_c_execution.log")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        return logger

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            import yaml

            with open(self.config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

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

    def _check_reversal_pattern(
        self,
        candle_a,
        candle_b,
        direction,
        df,
        symbol: str,
        poi_low: float,
        poi_high: float,
    ):
        """Check if two specific candles form a valid reversal pattern with wick validation

        Bullish reversal (LONG): Candle A is swing low with previous N candles respecting
        wick bottom + tolerance, Candle B bullish closing above Candle A high.

        Bearish reversal (SHORT): Candle A is swing high with previous N candles respecting
        wick top - tolerance, Candle B bearish closing below Candle A low.
        
        N = wick_respect_candles from config (default: 5)
        """

        if direction == "bullish":
            self.logger.debug(
                f"[{symbol}] Checking BULLISH pattern: A(idx:{df.index.get_loc(candle_a.name)}) B(idx:{df.index.get_loc(candle_b.name)})"
            )

            # Step 1: Calculate wick metrics (Candle A can be any direction)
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

            # Candle A should have some lower wick (>min_wick_ratio of range is acceptable for swing lows)
            if (
                lower_wick_ratio < self.min_wick_ratio
            ):  # Not enough lower wick to be a swing low
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1: Candle A wick ratio {lower_wick_ratio:.3f} < {self.min_wick_ratio} (wick: {candle_a_lower_wick:.6f}, range: {candle_a_range:.6f})"
                )
                return None

            # Step 1.5: Swing validation - previous N candles must respect wick levels
            candle_a_idx = df.index.get_loc(candle_a.name)
            lookback_start = max(
                0, candle_a_idx - self.wick_respect_candles
            )  # Look back N candles before Candle A

            self.logger.debug(
                f"[{symbol}] Step 1.5: Checking swing validation for Candle A at idx {candle_a_idx} (lookback: {lookback_start} to {candle_a_idx - 1}, {self.wick_respect_candles} candles)"
            )

            # Calculate wick bottom level with tolerance for validation
            wick_bottom_level = candle_a["low"] + candle_a_lower_wick
            wick_respect_level = wick_bottom_level * (1 + self.wick_respect_tolerance)

            self.logger.debug(
                f"[{symbol}] Wick bottom level: {wick_bottom_level:.6f}, Respect level (+{self.wick_respect_tolerance * 100:.1f}%): {wick_respect_level:.6f}"
            )

            for check_idx in range(lookback_start, candle_a_idx):
                check_candle = df.iloc[check_idx]

                # Check swing low validity
                swing_low_diff = check_candle["low"] - candle_a["low"]
                if check_candle["low"] < candle_a["low"]:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 1.5: Candle {check_idx} breaks swing low (low: {check_candle['low']:.6f} < A.low: {candle_a['low']:.6f}, diff: {swing_low_diff:.6f})"
                    )
                    return None  # Not a valid swing low

                # Check wick respect
                wick_diff = check_candle["low"] - wick_respect_level
                if check_candle["low"] < wick_respect_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 1.5: Candle {check_idx} violates wick respect (low: {check_candle['low']:.6f} < respect_level: {wick_respect_level:.6f}, diff: {wick_diff:.6f})"
                    )
                    return None

            # Step 2: Candle B should be strong bullish candle that closes above Candle A's high
            if candle_b["close"] <= candle_b["open"]:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 2: Candle B not bullish (O:{candle_b['open']:.6f} <= C:{candle_b['close']:.6f})"
                )
                return None  # Candle B not bullish

            # Calculate configured percentage above Candle A's high for confirmation
            confirmation_level = candle_a["high"] * (
                1 + self.confirmation_margin_percent
            )
            close_distance = candle_b["close"] - confirmation_level

            self.logger.debug(
                f"[{symbol}] Step 2: Candle B close: {candle_b['close']:.6f}, Required: {confirmation_level:.6f} (+{self.confirmation_margin_percent * 100:.1f}%), Distance: {close_distance:.6f}"
            )

            if candle_b["close"] <= confirmation_level:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 2: Candle B close {candle_b['close']:.6f} not above required level {confirmation_level:.6f} (short by {-close_distance:.6f})"
                )
                return None  # Didn't close high enough above Candle A's high

            # Step 3: Failed auction check - Candle B and subsequent candles must respect swing level
            candle_b_idx = df.index.get_loc(candle_b.name)
            failed_auction_level = candle_a["low"] * (1 - self.wick_respect_tolerance)

            self.logger.debug(
                f"[{symbol}] Step 3: Failed auction check from Candle B (idx:{candle_b_idx}) to latest candle"
            )
            self.logger.debug(
                f"[{symbol}] Failed auction level: {failed_auction_level:.6f} (Candle A low - {self.wick_respect_tolerance * 100:.1f}%)"
            )

            # Check all candles from Candle B to the end of the dataframe
            for check_idx in range(candle_b_idx, len(df)):
                check_candle = df.iloc[check_idx]
                if check_idx == candle_b_idx:
                    continue  # Skip Candle B itself

                # For bullish patterns, subsequent candles should not break below the swing level
                if check_candle["low"] < failed_auction_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 3: Candle {check_idx} broke failed auction level "
                        f"(low: {check_candle['low']:.6f} < level: {failed_auction_level:.6f}, diff: {failed_auction_level - check_candle['low']:.6f})"
                    )
                    return None  # Failed auction - pattern invalidated

            self.logger.debug(
                f"[{symbol}] Step 3 PASSED: No candles broke failed auction level"
            )

            # Pattern detected - LONG entry (bullish reversal confirmed)
            # Calculate risk distance from pattern, will apply to live price later
            pattern_sl = poi_low  # SL at lower boundary of support zone

            result = {
                "direction": "long",
                "pattern_sl_price": pattern_sl,  # SL level from zone boundary
                "pattern_candle": {
                    "timestamp": str(candle_b.name),
                    "open": float(candle_b["open"]),
                    "high": float(candle_b["high"]),
                    "low": float(candle_b["low"]),
                    "close": float(candle_b["close"]),
                    "volume": float(candle_b["volume"]),
                },
            }
            self.logger.debug(
                f"[{symbol}] BULLISH PATTERN VALIDATION SUCCESSFUL - SL: {pattern_sl:.6f}"
            )
            return result

        elif direction == "bearish":
            self.logger.debug(
                f"[{symbol}] Checking BEARISH pattern: A(idx:{df.index.get_loc(candle_a.name)}) B(idx:{df.index.get_loc(candle_b.name)})"
            )

            # Step 1: Calculate wick metrics (Candle A can be any direction)
            candle_a_range = candle_a["high"] - candle_a["low"]
            if candle_a_range == 0:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1: Candle A has zero range"
                )
                return None

            # Calculate upper wick for validation
            candle_a_upper_wick = candle_a["high"] - max(
                candle_a["open"], candle_a["close"]
            )
            upper_wick_ratio = candle_a_upper_wick / candle_a_range

            if upper_wick_ratio < self.min_wick_ratio:  # Not enough upper wick
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 1: Candle A wick ratio {upper_wick_ratio:.3f} < {self.min_wick_ratio} (wick: {candle_a_upper_wick:.6f}, range: {candle_a_range:.6f})"
                )
                return None

            # Step 1.5: Swing validation - previous N candles must respect wick levels
            candle_a_idx = df.index.get_loc(candle_a.name)
            lookback_start = max(
                0, candle_a_idx - self.wick_respect_candles
            )  # Look back N candles before Candle A

            self.logger.debug(
                f"[{symbol}] Step 1.5: Checking swing validation for Candle A at idx {candle_a_idx} (lookback: {lookback_start} to {candle_a_idx - 1}, {self.wick_respect_candles} candles)"
            )

            # Calculate wick top level with tolerance for validation
            wick_top_level = candle_a["high"] - candle_a_upper_wick
            wick_respect_level = wick_top_level * (1 - self.wick_respect_tolerance)

            self.logger.debug(
                f"[{symbol}] Wick top level: {wick_top_level:.6f}, Respect level (-{self.wick_respect_tolerance * 100:.1f}%): {wick_respect_level:.6f}"
            )

            for check_idx in range(lookback_start, candle_a_idx):
                check_candle = df.iloc[check_idx]

                # Check swing high validity
                swing_high_diff = candle_a["high"] - check_candle["high"]
                if check_candle["high"] > candle_a["high"]:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 1.5: Candle {check_idx} breaks swing high (high: {check_candle['high']:.6f} > A.high: {candle_a['high']:.6f}, diff: {-swing_high_diff:.6f})"
                    )
                    return None  # Not a valid swing high

                # Check wick respect
                wick_diff = wick_respect_level - check_candle["high"]
                if check_candle["high"] > wick_respect_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 1.5: Candle {check_idx} violates wick respect (high: {check_candle['high']:.6f} > respect_level: {wick_respect_level:.6f}, diff: {-wick_diff:.6f})"
                    )
                    return None

            # Step 2: Candle B should be strong bearish candle that closes below Candle A's low
            if candle_b["close"] >= candle_b["open"]:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 2: Candle B not bearish (O:{candle_b['open']:.6f} >= C:{candle_b['close']:.6f})"
                )
                return None  # Candle B not bearish

            # Calculate configured percentage below Candle A's low for confirmation
            confirmation_level = candle_a["low"] * (
                1 - self.confirmation_margin_percent
            )
            close_distance = confirmation_level - candle_b["close"]

            self.logger.debug(
                f"[{symbol}] Step 2: Candle B close: {candle_b['close']:.6f}, Required: {confirmation_level:.6f} (-{self.confirmation_margin_percent * 100:.1f}%), Distance: {close_distance:.6f}"
            )

            if candle_b["close"] >= confirmation_level:
                self.logger.debug(
                    f"[{symbol}] Pattern FAILED at Step 2: Candle B close {candle_b['close']:.6f} not below required level {confirmation_level:.6f} (high by {close_distance:.6f})"
                )
                return None  # Didn't close low enough below Candle A's low

            # Step 3: Failed auction check - Candle B and subsequent candles must respect swing level
            candle_b_idx = df.index.get_loc(candle_b.name)
            failed_auction_level = candle_a["high"] * (1 + self.wick_respect_tolerance)

            self.logger.debug(
                f"[{symbol}] Step 3: Failed auction check from Candle B (idx:{candle_b_idx}) to latest candle"
            )
            self.logger.debug(
                f"[{symbol}] Failed auction level: {failed_auction_level:.6f} (Candle A high + {self.wick_respect_tolerance * 100:.1f}%)"
            )

            # Check all candles from Candle B to the end of the dataframe
            for check_idx in range(candle_b_idx, len(df)):
                check_candle = df.iloc[check_idx]
                if check_idx == candle_b_idx:
                    continue  # Skip Candle B itself

                # For bearish patterns, subsequent candles should not break above the swing level
                if check_candle["high"] > failed_auction_level:
                    self.logger.debug(
                        f"[{symbol}] Pattern FAILED at Step 3: Candle {check_idx} broke failed auction level "
                        f"(high: {check_candle['high']:.6f} > level: {failed_auction_level:.6f}, diff: {check_candle['high'] - failed_auction_level:.6f})"
                    )
                    return None  # Failed auction - pattern invalidated

            self.logger.debug(
                f"[{symbol}] Step 3 PASSED: No candles broke failed auction level"
            )

            # Pattern detected - SHORT entry (bearish reversal confirmed)
            # Calculate risk distance from pattern, will apply to live price later
            pattern_sl = poi_high  # SL at upper boundary of resistance zone

            result = {
                "direction": "short",
                "pattern_sl_price": pattern_sl,  # SL level from zone boundary
                "pattern_candle": {
                    "timestamp": str(candle_b.name),
                    "open": float(candle_b["open"]),
                    "high": float(candle_b["high"]),
                    "low": float(candle_b["low"]),
                    "close": float(candle_b["close"]),
                    "volume": float(candle_b["volume"]),
                },
            }
            self.logger.debug(
                f"[{symbol}] BEARISH PATTERN VALIDATION SUCCESSFUL - SL: {pattern_sl:.6f}"
            )
            return result

        return None

    def _detect_reversal_pattern_in_zone(
        self,
        df: pd.DataFrame,
        direction: str,
        poi_low: float,
        poi_high: float,
        symbol: str,
    ) -> Optional[Dict]:
        self.logger.debug(
            f"[{symbol}] Pattern detection called with direction: {direction}, zone: [{poi_low:.6f}, {poi_high:.6f}], candles: {len(df)}"
        )
        """
        Detect 2-candle reversal pattern within a specific POI zone.

        Args:
            df: DataFrame with 5-minute candle data
            direction: "bullish" or "bearish" from Service A
            poi_low: Lower boundary of POI zone
            poi_high: Upper boundary of POI zone
            symbol: Trading pair symbol (e.g., "BTCUSDT")

        Returns:
            Dict with pattern details or None
        """
        self.logger.debug(
            f"[{symbol}] Zone detection called with {len(df)} candles for zone [{poi_low:.6f}, {poi_high:.6f}]"
        )

        if len(df) < 8:
            self.logger.debug(f"[{symbol}] Insufficient candles: {len(df)} < 8")
            return None

        try:
            self.logger.debug(
                f"[{symbol}] Scanning zone [{poi_low:.6f}, {poi_high:.6f}] for {direction} patterns"
            )

            # Look back at last N candles, check for pattern formation (skip latest candle)
            lookback_candles = df.iloc[
                -(self.pattern_detection_lookback + 1) : -1
            ]  # Last N candles excluding the absolute latest

            # Ensure attrs are copied to the sliced dataframe
            if hasattr(df, "attrs"):
                lookback_candles.attrs = df.attrs.copy()

            self.logger.debug(
                f"[{symbol}] Scanning {len(lookback_candles)} candles for pattern candidates"
            )

            # Debug: Show all candles in lookback (most recent first)
            self.logger.debug(
                f"[{symbol}] Pattern detection lookback candles (most recent first):"
            )
            for idx, candle in lookback_candles.iterrows():
                self.logger.debug(
                    f"[{symbol}] Lookback candle {idx}: O:{candle['open']:.6f} H:{candle['high']:.6f} L:{candle['low']:.6f} C:{candle['close']:.6f}"
                )

            # Check for pattern in sliding windows within the lookback period
            candidates_found = 0
            for i in range(len(lookback_candles) - 1):
                candle_a = lookback_candles.iloc[i]
                candle_b = lookback_candles.iloc[i + 1]

                # Log candle ranges for debugging
                self.logger.debug(
                    f"[{symbol}] Checking pair {i}: A[{candle_a['low']:.6f}, {candle_a['high']:.6f}] B[{candle_b['low']:.6f}, {candle_b['high']:.6f}] vs Zone[{poi_low:.6f}, {poi_high:.6f}]"
                )

                # Check if pattern formed within the POI zone
                # At least one of the candles should be within the zone
                candle_a_in_zone = (
                    poi_low <= candle_a["low"] <= poi_high
                    or poi_low <= candle_a["high"] <= poi_high
                )
                candle_b_in_zone = (
                    poi_low <= candle_b["low"] <= poi_high
                    or poi_low <= candle_b["high"] <= poi_high
                )

                if candle_a_in_zone or candle_b_in_zone:
                    candidates_found += 1
                    self.logger.debug(
                        f"[{symbol}] Found pattern candidate #{candidates_found}: A{'(in_zone)' if candle_a_in_zone else ''} B{'(in_zone)' if candle_b_in_zone else ''} - validating..."
                    )
                    # Check if this forms a valid reversal pattern
                    pattern_result = self._check_reversal_pattern(
                        candle_a, candle_b, direction, df, symbol, poi_low, poi_high
                    )
                    if pattern_result:
                        self.logger.debug(
                            f"[{symbol}] Pattern validation PASSED - returning result"
                        )
                        return pattern_result
                    else:
                        self.logger.debug(f"[{symbol}] Pattern validation FAILED")

            self.logger.debug(
                f"[{symbol}] Scanned {len(lookback_candles) - 1} pairs, found {candidates_found} zone-touching candidates"
            )
            # No pattern found in lookback period
            return None

        except Exception as e:
            self.logger.debug(f"Error detecting reversal pattern in zone: {e}")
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
            self.logger.debug(
                f"[{symbol}] Market structure: {market_structure}, TP multiplier: {tp_multiplier}"
            )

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

            # Calculate SL and TP using pattern SL level (from zone boundary) and live entry price
            if direction == "long":
                # Long trade: SL at Candle A low (bearish rejection level)
                sl_price = pattern_sl_price

                # Validate that SL is below entry price
                if sl_price >= entry_price:
                    self.logger.warning(
                        f"⚠️ [{symbol}] Invalid LONG setup - Pattern SL (${sl_price:.6f}) >= Entry (${entry_price:.6f})"
                    )
                    self.logger.warning(
                        f"   Pattern SL from zone lower boundary: {pattern_sl_price:.6f}"
                    )
                    return False

                sl_distance = entry_price - sl_price  # Distance from entry to SL
                tp_price = entry_price + (
                    sl_distance * tp_multiplier
                )  # TP at multiplier distance above
            else:  # short
                # Short trade: SL at Candle A high (bullish rejection level)
                sl_price = pattern_sl_price

                # Validate that SL is above entry price
                if sl_price <= entry_price:
                    self.logger.warning(
                        f"⚠️ [{symbol}] Invalid SHORT setup - Pattern SL (${sl_price:.6f}) <= Entry (${entry_price:.6f})"
                    )
                    self.logger.warning(
                        f"   Pattern SL from zone upper boundary: {pattern_sl_price:.6f}"
                    )
                    return False

                sl_distance = sl_price - entry_price  # Distance from entry to SL
                tp_price = entry_price - (
                    sl_distance * tp_multiplier
                )  # TP at multiplier distance below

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
            self.logger.info(
                f"   SL: ${sl_price:.6f} (Candle A {'low' if direction == 'long' else 'high'}: ${pattern_sl_price:.6f})"
            )
            self.logger.info(f"   SL Distance: {sl_distance:.6f} (entry to pattern SL)")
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

                # Store trade data in Redis
                execution_data = {
                    "symbol": symbol,
                    "direction": direction,
                    "entry_price": entry_price,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "quantity": quantity,
                    "timestamp": datetime.now().isoformat(),
                    "pattern_candle": trade_data["pattern_candle"],
                    "order_result": order_result,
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

            # Build comprehensive trade record
            trade_record = {
                # Basic trade information
                "symbol": symbol,
                "direction": direction,
                "order_type": "MARKET",
                "timestamp": datetime.now().isoformat(),
                "execution_timestamp": datetime.now().isoformat(),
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
                    "tp_multiplier": self._get_tp_multiplier(
                        trade_data.get("market_structure", "ranged")
                    ),
                },
                # Additional context
                "trend_direction": "bullish" if direction == "long" else "bearish",
                "pattern_type": "reversal",
                "zone_touch_type": "A(in_zone) B(in_zone)",  # Both candles in zone
                # Performance tracking
                "unrealized_pnl": 0.0,
                "realized_pnl": 0.0,
                "status": "open",  # open, closed, cancelled
                "exit_reason": None,
                # Audit trail
                "created_at": datetime.now().isoformat(),
                "last_updated": datetime.now().isoformat(),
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

                # Detect reversal pattern within this specific zone (using only complete candles)
                pattern = self._detect_reversal_pattern_in_zone(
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
                    self.logger.info(
                        f"   Pattern SL Level: ${pattern_sl_price:.6f} (from zone boundary)"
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
