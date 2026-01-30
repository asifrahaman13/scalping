#!/usr/bin/env python3
"""
Simple SMC Backtest Script

Algorithm:
1. For each symbol, pull N candles (default: 120) of 4h timeframe
2. Use Service A algorithm to find market direction
3. Use Service B algorithm to create POI zones
4. Pull 15m candles for the same range (N * 4 * 4 = N*16 candles)
5. Use Service C algorithm to detect patterns and simulate execution (REUSES PRODUCTION CODE)
6. Track outcomes: did trade hit SL or TP?

Output: Per-symbol and per-trade statistics
"""

import asyncio
import sys
import os
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
import pandas as pd
import yaml

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.exchange.coindcx_api import CoinDCXAPI
from bot.core.swing_analysis import (
    analyze_market_structure,
    find_swing_points,
    apply_bullish_criteria,
    apply_bearish_criteria,
)
from bot.core.poi_zones import create_poi_zones_from_swings
from dotenv import load_dotenv

# Try to import ExecutionService (requires motor for MongoDB)
# If not available, pattern detection will use simplified logic
try:
    from bot.services.smart_money.service_c_execution import ExecutionService
    EXECUTION_SERVICE_AVAILABLE = True
except ImportError as e:
    print(f"⚠️ ExecutionService not available (missing dependency: {e})")
    print("   Using simplified pattern detection logic")
    EXECUTION_SERVICE_AVAILABLE = False
    ExecutionService = None  # type: ignore

# Load environment variables
project_root = Path(__file__).parent.parent
load_dotenv(dotenv_path=project_root / ".env")


@dataclass
class Trade:
    """Represents a single trade."""
    symbol: str
    direction: str  # "long" or "short"
    market_direction: str  # "bullish", "bearish", "ranged"
    pattern_type: str  # "swing_point" or "breakout_candle"
    entry_time: datetime
    entry_price: float
    sl_price: float
    tp_price: float
    sl_distance_pct: float
    tp_distance_pct: float
    tp_multiplier: float
    zone_type: str
    zone_low: float
    zone_high: float
    # Outcome
    status: str = "open"  # "open", "win", "loss"
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    pnl_pct: float = 0.0
    pnl_usdt: float = 0.0
    candles_checked: int = 0  # Number of candles scanned for outcome


@dataclass
class BacktestResult:
    """Results for a single symbol."""
    symbol: str
    market_direction: str
    num_zones: int
    trades: List[Trade] = field(default_factory=list)
    
    @property
    def num_trades(self) -> int:
        return len(self.trades)
    
    @property
    def wins(self) -> int:
        return len([t for t in self.trades if t.status == "win"])
    
    @property
    def losses(self) -> int:
        return len([t for t in self.trades if t.status == "loss"])
    
    @property
    def open_count(self) -> int:
        return len([t for t in self.trades if t.status == "open"])
    
    @property
    def closed_count(self) -> int:
        return self.wins + self.losses
    
    @property
    def win_rate(self) -> float:
        closed = self.closed_count
        return (self.wins / closed * 100) if closed > 0 else 0.0
    
    @property
    def total_pnl_pct(self) -> float:
        return sum(t.pnl_pct for t in self.trades if t.status in ["win", "loss"])
    
    @property
    def total_pnl_usdt(self) -> float:
        return sum(t.pnl_usdt for t in self.trades if t.status in ["win", "loss"])


class SimpleBacktester:
    """Simple backtester following the exact user specification."""

    def __init__(self, config_path: str | None= None):
        """Initialize backtester."""
        if config_path is None:
            config_path = str(project_root / "config.yaml")
        
        self.config_path = config_path
        self.config = self._load_config()
        self.logger = self._setup_logger()
        self._setup_api()
        self._load_parameters()
        
        # Initialize ExecutionService for pattern detection (REUSES PRODUCTION CODE)
        self.execution_service = None
        if EXECUTION_SERVICE_AVAILABLE:
            try:
                # Suppress its logs during backtest
                logging.getLogger("service_c_execution").setLevel(logging.WARNING)
                self.execution_service = ExecutionService(config_path=config_path)
                print("   ✅ Using PRODUCTION ExecutionService for pattern detection")
            except Exception as e:
                print(f"   ⚠️ Failed to initialize ExecutionService: {e}")
                print("   Using simplified pattern detection logic")
        else:
            print("   ⚠️ ExecutionService not available, using simplified pattern detection")
        
        print("\n" + "=" * 80)
        print("🚀 SIMPLE SMC BACKTESTER")
        print("=" * 80)
        print(f"   4H Candles: {self.candles_4h}")
        print(f"   15M Candles: {self.candles_15m} (4h × 4 × 4)")
        print(f"   Trade Amount: ${self.trade_amount_usdt}")
        print(f"   Symbols: {len(self.symbols)}")
        print("\n📋 LOADED CONFIG PARAMETERS:")
        print(f"   Direction Cascade: {self.direction_cascade}")
        print(f"   Min Swings Required: {self.min_swings_required}")
        print(f"   Subsequence Threshold: {self.subsequence_threshold_pct}%")
        print(f"   Tiebreaker Delta Threshold: {self.tiebreaker_delta_threshold_pct}%")
        print(f"   Manipulation Filter: {self.manipulation_filter_enabled}")
        print(f"   Manipulation Wick Threshold: {self.manipulation_wick_threshold}")
        print(f"   Manipulation ATR Multiplier: {self.manipulation_atr_multiplier}")
        print("\n📊 EXECUTION CONFIG:")
        print(f"   Pattern Lookback: {self.pattern_detection_lookback}")
        print(f"   Strong Wick Ratio: {self.strong_wick_ratio}")
        print(f"   Wick Respect Candles: {self.wick_respect_candles}")
        print(f"   SL Buffer: {self.sl_buffer_percent * 100:.2f}%")
        print(f"   Swing Point Enabled: {self.swing_point_enabled}")
        print(f"   Breakout Candle Enabled: {self.breakout_candle_enabled}")
        print(f"   Breakout Min Body Ratio: {self.breakout_candle_min_body_ratio}")
        print(f"   Breakout ATR Period: {self.breakout_candle_atr_period}")
        print(f"   Breakout ATR Multiplier: {self.breakout_candle_atr_multiplier}")
        print(f"   Breakout Respect Candles: {self.breakout_candle_respect_candles}")
        print("\n💰 RISK MANAGEMENT:")
        print(f"   Max SL Distance Cap: {self.max_sl_distance_pct_cap}%")
        print(f"   Min SL Distance: {self.min_sl_distance_pct}%")
        print(f"   TP Multiplier Bullish: {self.tp_multiplier_bullish}")
        print(f"   TP Multiplier Bearish: {self.tp_multiplier_bearish}")
        print(f"   TP Multiplier Ranged: {self.tp_multiplier_ranged}")
        
        # Show adaptive TP bracket summary
        for pattern in ["swing_point", "breakout_candle"]:
            cfg = self.tp_multiplier_by_pattern.get(pattern, {})
            if cfg.get("enabled"):
                brackets = cfg.get("brackets", [])
                print(f"   {pattern} brackets: {len(brackets)} levels (default: {cfg.get('default_multiplier', 'N/A')})")
            else:
                print(f"   {pattern} brackets: DISABLED (using fixed multiplier)")
        print("=" * 80)

    def _load_config(self) -> dict:
        """Load configuration."""
        with open(self.config_path, "r") as f:
            return yaml.safe_load(f)

    def _setup_logger(self) -> logging.Logger:
        """Setup logger."""
        logger = logging.getLogger("simple_backtest")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s - %(message)s"))
            logger.addHandler(handler)
        return logger

    def _setup_api(self) -> None:
        """Setup API."""
        api_key = os.getenv("COINDCX_API_KEY", "backtest_key")
        api_secret = os.getenv("COINDCX_API_SECRET", "backtest_secret")
        base_url = self.config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
        
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

    def _load_parameters(self) -> None:
        """Load all parameters from config."""
        # Market config
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", [])
        
        # Candle counts
        self.candles_4h = 120  # User specified
        self.candles_15m = self.candles_4h * 4 * 4  # 1920 candles
        
        # Redis/Direction config
        redis_config = self.config.get("redis", {})
        self.direction_cascade = redis_config.get(
            "direction_detection_cascade", [[120, 5], [70, 3], [30, 3]]
        )
        self.min_swings_required = redis_config.get("min_swings_required", 3)
        self.subsequence_threshold_pct = redis_config.get("subsequence_threshold_pct", 50.0)
        self.tiebreaker_delta_threshold_pct = redis_config.get("tiebreaker_delta_threshold_pct", 3.0)
        self.manipulation_filter_enabled = redis_config.get("manipulation_filter_enabled", True)
        self.manipulation_wick_threshold = redis_config.get("manipulation_wick_threshold", 0.65)
        self.manipulation_atr_multiplier = redis_config.get("manipulation_atr_multiplier", 3.0)
        
        # Ranged market config
        self.ranged_max_resistance_zones = redis_config.get("ranged_max_resistance_zones", 1)
        self.ranged_max_support_zones = redis_config.get("ranged_max_support_zones", 1)
        
        # Execution config (must match Service C production loading)
        smc_config = self.config.get("strategy", {}).get("smart_money_execution", {})
        self.trade_amount_usdt = smc_config.get("trade_amount_usdt", 30.0)
        self.pattern_detection_lookback = smc_config.get("pattern_detection_lookback", 3)
        self.strong_wick_ratio = smc_config.get("strong_wick_ratio", 0.1)
        self.wick_respect_candles = smc_config.get("wick_respect_candles", 45)
        self.wick_respect_ratio = smc_config.get("wick_respect_ratio", 0.0)
        self.wick_respect_tolerance = smc_config.get("wick_respect_tolerance", 0.0015)
        self.confirmation_margin_percent = smc_config.get("confirmation_margin_percent", 0.0015)
        self.sl_buffer_percent = smc_config.get("sl_buffer_percent", 0.001)
        self.swing_point_enabled = smc_config.get("swing_point_enabled", True)
        
        # Breakout candle config (matching config.yaml key names exactly)
        self.breakout_candle_enabled = smc_config.get("breakout_candle_enabled", True)
        self.breakout_candle_scan_candles = smc_config.get("breakout_candle_scan_candles", 2)
        self.breakout_candle_respect_candles = smc_config.get("breakout_candle_respect_candles", 5)
        self.breakout_candle_min_body_ratio = smc_config.get("breakout_candle_min_body_ratio", 0.35)  # FIX: correct key name
        self.breakout_candle_atr_period = smc_config.get("breakout_candle_atr_period", 14)  # FIX: add ATR period
        self.breakout_candle_atr_multiplier = smc_config.get("breakout_candle_atr_multiplier", 0.3)  # FIX: correct default
        
        # Risk management
        risk_config = self.config.get("risk_management", {})
        self.tp_multiplier_bullish = risk_config.get("tp_multiplier_bullish", 2.0)
        self.tp_multiplier_bearish = risk_config.get("tp_multiplier_bearish", 2.0)
        self.tp_multiplier_ranged = risk_config.get("tp_multiplier_ranged", 2.0)
        
        # Adaptive TP (values from config.yaml risk_management.adaptive_tp_multiplier)
        adaptive_config = risk_config.get("adaptive_tp_multiplier", {})
        max_sl_cap = adaptive_config.get("max_sl_distance_pct_cap")
        min_sl_dist = adaptive_config.get("min_sl_distance_pct")
        
        if max_sl_cap is None:
            raise ValueError("config.yaml: risk_management.adaptive_tp_multiplier.max_sl_distance_pct_cap is required")
        if min_sl_dist is None:
            raise ValueError("config.yaml: risk_management.adaptive_tp_multiplier.min_sl_distance_pct is required")
        
        self.max_sl_distance_pct_cap = float(max_sl_cap)
        self.min_sl_distance_pct = float(min_sl_dist)
        self.tp_multiplier_by_pattern = risk_config.get("tp_multiplier_by_pattern", {})

    # =========================================================================
    # SERVICE A: Direction Determination
    # =========================================================================
    
    def _analyze_direction(self, df: pd.DataFrame, symbol: str) -> Tuple[str, List, List]:
        """
        Analyze market direction using cascading detection.
        Returns: (direction, filtered_highs, filtered_lows)
        """
        final_direction = "ranged"
        final_highs = []
        final_lows = []
        
        for idx, (candles_required, lookback) in enumerate(self.direction_cascade):
            if len(df) < candles_required:
                continue
            
            cascade_df = df.tail(candles_required).copy()
            
            # Get swing points
            swing_highs, swing_lows = find_swing_points(
                cascade_df,
                lookback=lookback,
                filter_manipulation=self.manipulation_filter_enabled,
                manipulation_wick_threshold=self.manipulation_wick_threshold,
                manipulation_atr_multiplier=self.manipulation_atr_multiplier,
            )
            
            if len(swing_highs) < self.min_swings_required or len(swing_lows) < self.min_swings_required:
                continue
            
            # Analyze market structure
            result = analyze_market_structure(
                cascade_df,
                lookback=lookback,
                subsequence_threshold_pct=self.subsequence_threshold_pct,
                min_swings_required=self.min_swings_required,
                tiebreaker_delta_threshold_pct=self.tiebreaker_delta_threshold_pct,
                filter_manipulation=self.manipulation_filter_enabled,
                manipulation_wick_threshold=self.manipulation_wick_threshold,
                manipulation_atr_multiplier=self.manipulation_atr_multiplier,
            )
            
            direction = result["direction"]
            raw_highs = result["swing_highs"]
            raw_lows = result["swing_lows"]
            tiebreaker_inconclusive = result.get("tiebreaker_inconclusive", False)
            
            # If tiebreaker was inconclusive, try next cascade
            if tiebreaker_inconclusive:
                continue
            
            # Filter swings based on direction
            if direction == "bullish":
                filtered_highs, filtered_lows = apply_bullish_criteria(cascade_df, raw_highs, raw_lows)
            elif direction == "bearish":
                filtered_highs, filtered_lows = apply_bearish_criteria(cascade_df, raw_highs, raw_lows)
            else:
                filtered_highs, filtered_lows = raw_highs, raw_lows
            
            if direction in ("bullish", "bearish"):
                final_direction = direction
                final_highs = filtered_highs
                final_lows = filtered_lows
                break
            else:
                # Keep ranged result but continue trying
                final_highs = filtered_highs
                final_lows = filtered_lows
        
        return final_direction, final_highs, final_lows

    # =========================================================================
    # SERVICE B: POI Zone Creation
    # =========================================================================
    
    def _create_poi_zones(
        self, df: pd.DataFrame, direction: str, filtered_highs: List, filtered_lows: List
    ) -> List[Dict]:
        """Create POI zones from filtered swing points."""
        if direction == "ranged":
            max_resistance = self.ranged_max_resistance_zones
            max_support = self.ranged_max_support_zones
        else:
            max_resistance = 10  # Higher for trending markets
            max_support = 10
        
        raw_zones = create_poi_zones_from_swings(
            df=df,
            swing_highs=filtered_highs,
            swing_lows=filtered_lows,
            max_resistance_zones=max_resistance,
            max_support_zones=max_support,
            direction=direction,
        )
        
        # Normalize zone keys to match expected format (type, low, high)
        last_price = df.iloc[-1]["close"]
        zones = []
        for zone in raw_zones:
            normalized_zone = {
                "type": zone.get("zone_type", "unknown"),
                "low": zone.get("zone_low", 0),
                "high": zone.get("zone_high", 0),
                "swing_idx": zone.get("swing_idx"),
                "swing_price": zone.get("swing_price"),
                "last_price": last_price,
                "direction": direction,
            }
            zones.append(normalized_zone)
        
        return zones

    # =========================================================================
    # SERVICE C: Pattern Detection (REUSES PRODUCTION ExecutionService)
    # =========================================================================
    
    def _check_pattern_at_candle(
        self, df_up_to_candle: pd.DataFrame, direction: str, zone: Dict, symbol: str
    ) -> Optional[Dict]:
        """
        Check if a pattern exists at the current candle using PRODUCTION ExecutionService.
        
        This simulates what Service C does at each execution cycle - checks if
        the current market state produces a valid entry signal.
        
        Args:
            df_up_to_candle: DataFrame including all candles up to and including current
            direction: Market direction ("bullish", "bearish", "ranged")
            zone: POI zone dict with "low", "high", "type"
            symbol: Symbol name for logging
            
        Returns:
            Pattern dict if signal found, None otherwise
        """
        zone_type = zone.get("type", "")
        
        # Determine valid trade direction based on market direction and zone type
        # - Bullish market: only LONG from support zones
        # - Bearish market: only SHORT from resistance zones  
        # - Ranged market: LONG from support, SHORT from resistance
        if direction == "bullish" and zone_type != "support":
            return None
        if direction == "bearish" and zone_type != "resistance":
            return None
        
        # For ranged, support → long, resistance → short
        if direction == "ranged":
            if zone_type == "support":
                pattern_bias = "bullish"
            elif zone_type == "resistance":
                pattern_bias = "bearish"
            else:
                return None
        else:
            pattern_bias = direction
        
        # Use production ExecutionService if available
        if self.execution_service is not None:
            return self._check_pattern_production(df_up_to_candle, pattern_bias, zone, symbol)
        else:
            return self._check_pattern_simplified(df_up_to_candle, pattern_bias, zone)
    
    def _check_pattern_production(
        self, df: pd.DataFrame, pattern_bias: str, zone: Dict, symbol: str
    ) -> Optional[Dict]:
        """Use production ExecutionService pattern detection."""
        poi_low = zone.get("low", 0)
        poi_high = zone.get("high", 0)
        
        # === TRY SWING POINT PATTERN (production code) ===
        if self.execution_service.swing_point_enabled:
            lookback = self.execution_service.pattern_detection_lookback
            
            for offset in range(lookback):
                candle_a_idx = len(df) - 2 - offset  # -1 is developing, -2 is last closed
                if candle_a_idx < self.execution_service.wick_respect_candles:
                    continue
                
                candle_a = df.iloc[candle_a_idx]
                
                pattern_result = self.execution_service._check_swing_point_pattern(
                    candle_a, pattern_bias, df, symbol, poi_low, poi_high
                )
                
                if pattern_result and pattern_result.get("direction"):
                    return {
                        "pattern_type": "swing_point",
                        "direction": pattern_result["direction"],
                        "pattern_sl_price": pattern_result.get("pattern_sl_price"),
                        "production_result": pattern_result,
                    }
        
        # === TRY BREAKOUT CANDLE PATTERN (production code) ===
        if self.execution_service.breakout_candle_enabled:
            pattern_result = self.execution_service._detect_breakout_candle_in_zone(
                df, pattern_bias, poi_low, poi_high, symbol
            )
            
            if pattern_result and pattern_result.get("direction"):
                return {
                    "pattern_type": "breakout_candle",
                    "direction": pattern_result["direction"],
                    "pattern_sl_price": pattern_result.get("pattern_sl_price"),
                    "production_result": pattern_result,
                }
        
        return None
    
    def _check_pattern_simplified(
        self, df: pd.DataFrame, pattern_bias: str, zone: Dict
    ) -> Optional[Dict]:
        """Simplified pattern detection when ExecutionService is not available."""
        poi_low = zone.get("low", 0)
        poi_high = zone.get("high", 0)
        zone_type = zone.get("type", "")
        
        if zone_type == "support":
            trade_direction = "long"
        elif zone_type == "resistance":
            trade_direction = "short"
        else:
            return None
        
        # Check the last few candles for a pattern
        lookback = self.pattern_detection_lookback
        
        for offset in range(lookback):
            candle_idx = len(df) - 2 - offset
            if candle_idx < self.wick_respect_candles:
                continue
            
            candle = df.iloc[candle_idx]
            
            # Check zone overlap
            zone_touches = candle["low"] <= poi_high and candle["high"] >= poi_low
            if not zone_touches:
                continue
            
            candle_range = candle["high"] - candle["low"]
            if candle_range <= 0:
                continue
            
            body_high = max(candle["open"], candle["close"])
            body_low = min(candle["open"], candle["close"])
            
            # Check wick ratio
            if trade_direction == "long":
                lower_wick = body_low - candle["low"]
                wick_ratio = lower_wick / candle_range
                wick_level = candle["low"]
            else:
                upper_wick = candle["high"] - body_high
                wick_ratio = upper_wick / candle_range
                wick_level = candle["high"]
            
            if wick_ratio < self.strong_wick_ratio:
                continue
            
            # Check prior candles respect wick level
            respect_passed = True
            start_idx = max(0, candle_idx - self.wick_respect_candles)
            for i in range(start_idx, candle_idx):
                prev_candle = df.iloc[i]
                if trade_direction == "long" and prev_candle["low"] < wick_level:
                    respect_passed = False
                    break
                if trade_direction == "short" and prev_candle["high"] > wick_level:
                    respect_passed = False
                    break
            
            if not respect_passed:
                continue
            
            return {
                "pattern_type": "swing_point",
                "direction": trade_direction,
                "pattern_sl_price": wick_level,
            }
        
        return None

    # =========================================================================
    # SL/TP Calculation
    # =========================================================================
    
    def _get_tp_multiplier(self, pattern_type: str, sl_distance_pct: float, direction: str) -> float:
        """
        Get TP multiplier based on pattern type and SL distance.
        
        Uses risk_management.tp_multiplier_by_pattern.<pattern_type> from config.
        Matches production Service C logic exactly.
        """
        # Try per-pattern adaptive TP first (matching production Service C)
        pattern_config = self.tp_multiplier_by_pattern.get(pattern_type, {})
        
        if isinstance(pattern_config, dict) and pattern_config.get("enabled", False):
            default_mult = float(pattern_config.get("default_multiplier", 1.2))
            brackets = pattern_config.get("brackets", [])
            
            if isinstance(brackets, list) and brackets:
                # Sort brackets by max_sl_distance_pct (ascending)
                brackets_sorted = sorted(
                    brackets, 
                    key=lambda b: float(b.get("max_sl_distance_pct", 0))
                )
                
                # Find first bracket where sl_distance_pct < max_sl_distance_pct
                for bracket in brackets_sorted:
                    max_pct = float(bracket.get("max_sl_distance_pct", 0))
                    if sl_distance_pct < max_pct:
                        return float(bracket.get("tp_multiplier", default_mult))
                
                # If no bracket matched (SL too large), use default
                return default_mult
            
            return default_mult
        
        # Fallback to fixed multipliers per market direction
        if direction == "bullish":
            return self.tp_multiplier_bullish
        elif direction == "bearish":
            return self.tp_multiplier_bearish
        else:
            return self.tp_multiplier_ranged

    def _calculate_sl_tp(
        self, entry_price: float, trade_direction: str, zone: Dict, pattern_type: str, 
        market_direction: str, pattern_sl_price: Optional[float] = None
    ) -> Tuple[float, float, float, float, float]:
        """
        Calculate SL and TP prices.
        
        Args:
            pattern_sl_price: Optional SL price from production pattern detection.
                              If provided, uses this instead of zone-based SL.
        
        Returns: (sl_price, tp_price, sl_distance_pct, tp_distance_pct, tp_multiplier)
        """
        zone_low = zone.get("low", 0)
        zone_high = zone.get("high", 0)
        
        # Use pattern SL if available (from production Service C), otherwise zone-based
        if pattern_sl_price is not None:
            # Production Service C provides pattern_sl_price (candle A extreme)
            if trade_direction == "long":
                sl_price = pattern_sl_price * (1 - self.sl_buffer_percent)
                sl_distance = entry_price - sl_price
            else:
                sl_price = pattern_sl_price * (1 + self.sl_buffer_percent)
                sl_distance = sl_price - entry_price
        else:
            # Fallback to zone-based SL
            if trade_direction == "long":
                sl_price = zone_low * (1 - self.sl_buffer_percent)
                sl_distance = entry_price - sl_price
            else:
                sl_price = zone_high * (1 + self.sl_buffer_percent)
                sl_distance = sl_price - entry_price
        
        sl_distance_pct = (sl_distance / entry_price) * 100
        
        # Cap SL distance if needed
        if sl_distance_pct > self.max_sl_distance_pct_cap:
            capped_distance = entry_price * (self.max_sl_distance_pct_cap / 100)
            if trade_direction == "long":
                sl_price = entry_price - capped_distance
            else:
                sl_price = entry_price + capped_distance
            sl_distance = capped_distance
            sl_distance_pct = self.max_sl_distance_pct_cap
        
        # Get TP multiplier
        tp_multiplier = self._get_tp_multiplier(pattern_type, sl_distance_pct, market_direction)
        
        # Calculate TP
        if trade_direction == "long":
            tp_price = entry_price + (sl_distance * tp_multiplier)
        else:
            tp_price = entry_price - (sl_distance * tp_multiplier)
        
        tp_distance_pct = (abs(tp_price - entry_price) / entry_price) * 100
        
        return sl_price, tp_price, sl_distance_pct, tp_distance_pct, tp_multiplier

    # =========================================================================
    # Outcome Tracking
    # =========================================================================
    
    def _check_outcome(
        self, df: pd.DataFrame, entry_idx: int, entry_price: float, 
        trade_direction: str, sl_price: float, tp_price: float
    ) -> Tuple[str, Optional[int], Optional[float], int]:
        """
        Check trade outcome by scanning subsequent candles.
        
        Returns: (status, exit_idx, exit_price, candles_checked)
        """
        candles_checked = 0
        for i in range(entry_idx + 1, len(df)):
            candles_checked += 1
            candle = df.iloc[i]
            high = candle["high"]
            low = candle["low"]
            
            if trade_direction == "long":
                # Check TP first (bullish)
                if high >= tp_price:
                    return "win", i, tp_price, candles_checked
                # Check SL
                if low <= sl_price:
                    return "loss", i, sl_price, candles_checked
            else:
                # Check TP first (bearish)
                if low <= tp_price:
                    return "win", i, tp_price, candles_checked
                # Check SL
                if high >= sl_price:
                    return "loss", i, sl_price, candles_checked
        
        return "open", None, None, candles_checked

    # =========================================================================
    # Main Backtest Logic
    # =========================================================================
    
    async def backtest_symbol(self, symbol: str) -> BacktestResult:
        """Run backtest for a single symbol."""
        print(f"\n{'=' * 70}")
        print(f"📊 {symbol}")
        print(f"{'=' * 70}")
        
        result = BacktestResult(symbol=symbol, market_direction="unknown", num_zones=0)
        
        try:
            # Step 1: Fetch 4h candles
            print(f"   📥 Fetching {self.candles_4h} 4h candles...")
            df_4h = await self.api.get_klines(
                pair=symbol,
                interval="4h",
                limit=self.candles_4h,
            )
            
            if df_4h is None or len(df_4h) < 50:
                print(f"   ❌ Insufficient 4h data: {len(df_4h) if df_4h is not None else 0}")
                return result
            
            print(f"   ✅ Got {len(df_4h)} 4h candles")
            
            # Step 2: Determine direction (Service A)
            print("   🔍 Analyzing market direction...")
            direction, filtered_highs, filtered_lows = self._analyze_direction(df_4h, symbol)
            result.market_direction = direction
            print(f"   ✅ Direction: {direction.upper()}")
            print(f"      Filtered swings: {len(filtered_highs)} highs, {len(filtered_lows)} lows")
            
            # Step 3: Create POI zones (Service B)
            print("   🔍 Creating POI zones...")
            zones = self._create_poi_zones(df_4h, direction, filtered_highs, filtered_lows)
            result.num_zones = len(zones)
            print(f"   ✅ Found {len(zones)} zones")
            
            if not zones:
                print("   ⚠️ No zones found, skipping")
                return result
            
            for i, zone in enumerate(zones):
                print(f"      Zone #{i+1}: {zone.get('type', 'unknown')} [{zone.get('low', 0):.6f}, {zone.get('high', 0):.6f}]")
            
            # Step 4: Fetch 15m candles
            print(f"   📥 Fetching {self.candles_15m} 15m candles...")
            
            # Calculate time range from 4h data
            start_time_ts = int(pd.Timestamp(str(df_4h.index[0])).timestamp() * 1000)  # type: ignore[union-attr]
            
            df_15m = await self.api.get_klines(
                pair=symbol,
                interval="15m",
                limit=self.candles_15m,
                start_time=start_time_ts,
            )
            
            if df_15m is None or len(df_15m) < 100:
                print(f"   ❌ Insufficient 15m data: {len(df_15m) if df_15m is not None else 0}")
                return result
            
            print(f"   ✅ Got {len(df_15m)} 15m candles")
            print(f"      Range: {df_15m.index[0]} to {df_15m.index[-1]}")
            
            # Step 5: Simulate Service C candle-by-candle (EXACTLY like production)
            print("   🔍 Running Service C simulation (candle by candle)...")
            
            # Filter zones by market direction
            valid_zones = []
            for zone in zones:
                zone_type = zone.get("type", "")
                if direction == "bullish" and zone_type == "support":
                    valid_zones.append(zone)
                elif direction == "bearish" and zone_type == "resistance":
                    valid_zones.append(zone)
                elif direction == "ranged":
                    valid_zones.append(zone)
            
            print(f"      Valid zones for {direction.upper()}: {len(valid_zones)}")
            
            # Track active trade (only one at a time per symbol, like production)
            active_trade: Optional[Dict] = None
            min_candles = max(
                self.wick_respect_candles + self.pattern_detection_lookback + 5,
                50
            )
            
            # Process each 15m candle sequentially (simulating real-time)
            for current_idx in range(min_candles, len(df_15m)):
                current_candle = df_15m.iloc[current_idx]
                
                # If we have an active trade, check if it hit SL or TP
                if active_trade is not None:
                    high = current_candle["high"]
                    low = current_candle["low"]
                    trade_dir = active_trade["direction"]
                    sl = active_trade["sl_price"]
                    tp = active_trade["tp_price"]
                    
                    trade_closed = False
                    if trade_dir == "long":
                        if high >= tp:
                            active_trade["status"] = "win"
                            active_trade["exit_price"] = tp
                            trade_closed = True
                        elif low <= sl:
                            active_trade["status"] = "loss"
                            active_trade["exit_price"] = sl
                            trade_closed = True
                    else:  # short
                        if low <= tp:
                            active_trade["status"] = "win"
                            active_trade["exit_price"] = tp
                            trade_closed = True
                        elif high >= sl:
                            active_trade["status"] = "loss"
                            active_trade["exit_price"] = sl
                            trade_closed = True
                    
                    if trade_closed:
                        active_trade["exit_idx"] = current_idx
                        active_trade["exit_time"] = pd.Timestamp(str(df_15m.index[current_idx])).to_pydatetime()
                        active_trade["candles_checked"] = current_idx - active_trade["entry_idx"]
                        
                        # Calculate P&L
                        entry_price = active_trade["entry_price"]
                        if active_trade["status"] == "win":
                            if trade_dir == "long":
                                pnl_pct = (tp - entry_price) / entry_price * 100
                            else:
                                pnl_pct = (entry_price - tp) / entry_price * 100
                        else:
                            if trade_dir == "long":
                                pnl_pct = (sl - entry_price) / entry_price * 100
                            else:
                                pnl_pct = (entry_price - sl) / entry_price * 100
                        
                        active_trade["pnl_pct"] = pnl_pct
                        active_trade["pnl_usdt"] = pnl_pct / 100 * self.trade_amount_usdt
                        
                        # Create Trade object and add to results
                        trade = Trade(
                            symbol=symbol,
                            direction=active_trade["direction"],
                            market_direction=direction,
                            pattern_type=active_trade["pattern_type"],
                            entry_time=active_trade["entry_time"],
                            entry_price=active_trade["entry_price"],
                            sl_price=active_trade["sl_price"],
                            tp_price=active_trade["tp_price"],
                            sl_distance_pct=active_trade["sl_pct"],
                            tp_distance_pct=active_trade["tp_pct"],
                            tp_multiplier=active_trade["tp_mult"],
                            zone_type=active_trade["zone_type"],
                            zone_low=active_trade["zone_low"],
                            zone_high=active_trade["zone_high"],
                            status=active_trade["status"],
                            exit_time=active_trade["exit_time"],
                            exit_price=active_trade["exit_price"],
                            pnl_pct=active_trade["pnl_pct"],
                            pnl_usdt=active_trade["pnl_usdt"],
                            candles_checked=active_trade["candles_checked"],
                        )
                        result.trades.append(trade)
                        
                        # Print trade result
                        status_emoji = "✅" if trade.status == "win" else "❌"
                        print(f"\n   {status_emoji} Trade #{len(result.trades)}: {trade.direction.upper()} ({trade.pattern_type})")
                        print(f"      Entry: ${trade.entry_price:.6f} at {trade.entry_time}")
                        print(f"      Exit: ${trade.exit_price:.6f} at {trade.exit_time}")
                        print(f"      SL: ${trade.sl_price:.6f} ({trade.sl_distance_pct:.2f}%), TP: ${trade.tp_price:.6f} ({trade.tp_distance_pct:.2f}%)")
                        print(f"      PnL: {trade.pnl_pct:+.2f}% (${trade.pnl_usdt:+.2f})")
                        
                        active_trade = None  # Ready for next trade
                        continue  # Don't look for new signals on the same candle we closed
                
                # No active trade - look for new signals
                if active_trade is None:
                    # Create sub-dataframe up to current candle (what Service C would see)
                    df_up_to_now = df_15m.iloc[:current_idx + 1]
                    
                    # Check each valid zone for a pattern
                    for zone in valid_zones:
                        pattern = self._check_pattern_at_candle(df_up_to_now, direction, zone, symbol)
                        
                        if pattern is not None:
                            # Signal detected! Entry will be at NEXT candle's open
                            if current_idx + 1 >= len(df_15m):
                                continue  # No next candle for entry
                            
                            entry_candle = df_15m.iloc[current_idx + 1]
                            entry_price = entry_candle["open"]
                            entry_time = pd.Timestamp(str(df_15m.index[current_idx + 1])).to_pydatetime()
                            
                            # Get pattern SL price
                            pattern_sl_price = pattern.get("pattern_sl_price")
                            
                            # Calculate SL/TP
                            sl_price, tp_price, sl_pct, tp_pct, tp_mult = self._calculate_sl_tp(
                                entry_price, pattern["direction"], zone, 
                                pattern["pattern_type"], direction, pattern_sl_price
                            )
                            
                            # Skip if SL distance too small
                            if sl_pct < self.min_sl_distance_pct:
                                continue
                            
                            # Create active trade
                            active_trade = {
                                "direction": pattern["direction"],
                                "pattern_type": pattern["pattern_type"],
                                "entry_idx": current_idx + 1,
                                "entry_time": entry_time,
                                "entry_price": entry_price,
                                "sl_price": sl_price,
                                "tp_price": tp_price,
                                "sl_pct": sl_pct,
                                "tp_pct": tp_pct,
                                "tp_mult": tp_mult,
                                "zone_type": zone.get("type", "unknown"),
                                "zone_low": zone.get("low", 0),
                                "zone_high": zone.get("high", 0),
                                "status": "open",
                            }
                            
                            print(f"\n   🔔 Signal #{len(result.trades) + 1}: {pattern['direction'].upper()} ({pattern['pattern_type']})")
                            print(f"      Entry: ${entry_price:.6f} at candle {current_idx + 1}")
                            print(f"      SL: ${sl_price:.6f} ({sl_pct:.2f}%), TP: ${tp_price:.6f} ({tp_pct:.2f}%)")
                            
                            break  # Only one trade at a time
            
            # Handle any remaining open trade at end of data
            if active_trade is not None:
                active_trade["status"] = "open"
                active_trade["candles_checked"] = len(df_15m) - 1 - active_trade["entry_idx"]
                
                trade = Trade(
                    symbol=symbol,
                    direction=active_trade["direction"],
                    market_direction=direction,
                    pattern_type=active_trade["pattern_type"],
                    entry_time=active_trade["entry_time"],
                    entry_price=active_trade["entry_price"],
                    sl_price=active_trade["sl_price"],
                    tp_price=active_trade["tp_price"],
                    sl_distance_pct=active_trade["sl_pct"],
                    tp_distance_pct=active_trade["tp_pct"],
                    tp_multiplier=active_trade["tp_mult"],
                    zone_type=active_trade["zone_type"],
                    zone_low=active_trade["zone_low"],
                    zone_high=active_trade["zone_high"],
                    status="open",
                    exit_time=None,
                    exit_price=None,
                    pnl_pct=0.0,
                    pnl_usdt=0.0,
                    candles_checked=active_trade["candles_checked"],
                )
                result.trades.append(trade)
                
                print(f"\n   ⏳ Trade #{len(result.trades)}: STILL OPEN after {trade.candles_checked} candles")
            
            # Count zones by type
            resistance_zones = len([z for z in zones if z.get("type") == "resistance"])
            support_zones = len([z for z in zones if z.get("type") == "support"])
            
            # Summary for symbol
            print(f"\n   📊 Summary: {result.num_trades} trades, {result.closed_count} closed ({result.wins}W/{result.losses}L), {result.open_count} open")
            print(f"      Zones: {len(zones)} total ({resistance_zones}R/{support_zones}S), {len(valid_zones)} valid for {direction.upper()}")
            print(f"      Win Rate: {result.win_rate:.1f}% (of closed)")
            print(f"      Total PnL: {result.total_pnl_pct:+.2f}% (${result.total_pnl_usdt:+.2f})")
            
        except Exception as e:
            print(f"   ❌ Error: {e}")
            import traceback
            traceback.print_exc()
        
        return result

    async def run(self, symbols: Optional[List[str]] = None):
        """Run backtest for all symbols."""
        symbols_to_test: List[str] = symbols if symbols is not None else self.symbols
        
        print("\n" + "=" * 80)
        print("🚀 STARTING SIMPLE BACKTEST")
        print("=" * 80)
        print(f"   Symbols: {len(symbols_to_test)}")
        print(f"   4H Candles: {self.candles_4h}")
        print(f"   15M Candles: {self.candles_15m}")
        print("=" * 80)
        
        all_results: List[BacktestResult] = []
        
        for i, symbol in enumerate(symbols_to_test, 1):
            print(f"\n[{i}/{len(symbols_to_test)}] Processing {symbol}...")
            result = await self.backtest_symbol(symbol)
            all_results.append(result)
            await asyncio.sleep(0.3)  # Rate limiting
        
        # Print final report
        self._print_report(all_results)

    def _print_report(self, results: List[BacktestResult]):
        """Print comprehensive backtest report."""
        print("\n" + "=" * 80)
        print("📊 BACKTEST REPORT")
        print("=" * 80)
        
        # Aggregate statistics
        all_trades = [t for r in results for t in r.trades]
        closed_trades = [t for t in all_trades if t.status in ["win", "loss"]]
        open_trades = [t for t in all_trades if t.status == "open"]
        
        total_signals = len(all_trades)
        total_closed = len(closed_trades)
        total_open = len(open_trades)
        wins = len([t for t in closed_trades if t.status == "win"])
        losses = len([t for t in closed_trades if t.status == "loss"])
        win_rate = (wins / total_closed * 100) if total_closed > 0 else 0
        total_pnl_pct = sum(t.pnl_pct for t in closed_trades)
        total_pnl_usdt = sum(t.pnl_usdt for t in closed_trades)
        
        print("\n📈 OVERALL STATISTICS")
        print("-" * 40)
        print(f"   Total Signals: {total_signals}")
        print(f"   Closed Trades: {total_closed} (Wins: {wins}, Losses: {losses})")
        print(f"   Open Trades: {total_open} (still running, no SL/TP hit)")
        print(f"   Win Rate: {win_rate:.1f}% (of closed)")
        print(f"   Total PnL: {total_pnl_pct:+.2f}% (${total_pnl_usdt:+.2f})")
        
        if wins > 0:
            avg_win = sum(t.pnl_usdt for t in closed_trades if t.status == "win") / wins
            print(f"   Avg Win: ${avg_win:.2f}")
        if losses > 0:
            avg_loss = sum(t.pnl_usdt for t in closed_trades if t.status == "loss") / losses
            print(f"   Avg Loss: ${avg_loss:.2f}")
        
        # Open trade statistics
        if open_trades:
            avg_candles_open = sum(t.candles_checked for t in open_trades) / len(open_trades)
            avg_hours_open = avg_candles_open * 15 / 60
            print("\n   📊 Open Trade Stats:")
            print(f"      Avg candles scanned: {avg_candles_open:.0f} (~{avg_hours_open:.1f}h)")
            avg_sl_open = sum(t.sl_distance_pct for t in open_trades) / len(open_trades)
            avg_tp_open = sum(t.tp_distance_pct for t in open_trades) / len(open_trades)
            print(f"      Avg SL distance: {avg_sl_open:.2f}%")
            print(f"      Avg TP distance: {avg_tp_open:.2f}%")
        
        # By pattern type
        print("\n📊 BY PATTERN TYPE")
        print("-" * 40)
        for pattern_type in ["swing_point", "breakout_candle"]:
            pt_trades = [t for t in closed_trades if t.pattern_type == pattern_type]
            if pt_trades:
                pt_wins = len([t for t in pt_trades if t.status == "win"])
                pt_total = len(pt_trades)
                pt_pnl = sum(t.pnl_usdt for t in pt_trades)
                print(f"   {pattern_type}: {pt_total} trades, {pt_wins}W/{pt_total - pt_wins}L ({pt_wins/pt_total*100:.1f}%), PnL: ${pt_pnl:+.2f}")
        
        # By market direction
        print("\n📊 BY MARKET DIRECTION")
        print("-" * 40)
        for md in ["bullish", "bearish", "ranged"]:
            md_trades = [t for t in closed_trades if t.market_direction == md]
            if md_trades:
                md_wins = len([t for t in md_trades if t.status == "win"])
                md_total = len(md_trades)
                md_pnl = sum(t.pnl_usdt for t in md_trades)
                print(f"   {md}: {md_total} trades, {md_wins}W/{md_total - md_wins}L ({md_wins/md_total*100:.1f}%), PnL: ${md_pnl:+.2f}")
        
        # Per-symbol breakdown
        print("\n📋 PER-SYMBOL RESULTS")
        print("-" * 40)
        
        # Sort by PnL
        sorted_results = sorted(results, key=lambda r: r.total_pnl_usdt, reverse=True)
        
        for r in sorted_results:
            if r.num_trades > 0:
                emoji = "✅" if r.total_pnl_usdt > 0 else "❌" if r.total_pnl_usdt < 0 else "➖"
                print(f"   {emoji} {r.symbol}: {r.market_direction.upper()}, {r.num_trades} trades, {r.wins}W/{r.losses}L ({r.win_rate:.0f}%), PnL: ${r.total_pnl_usdt:+.2f}")
        
        # Trade details
        print("\n📝 TRADE DETAILS (Last 20)")
        print("-" * 40)
        for i, trade in enumerate(closed_trades[-20:], 1):
            emoji = "✅" if trade.status == "win" else "❌"
            print(f"   {i}. {emoji} {trade.symbol} {trade.direction.upper()} ({trade.pattern_type})")
            print(f"      Entry: ${trade.entry_price:.6f} → Exit: ${trade.exit_price:.6f}")
            print(f"      PnL: {trade.pnl_pct:+.2f}% (${trade.pnl_usdt:+.2f})")
        
        print("\n" + "=" * 80)
        
        # Export to Excel
        self._export_to_excel(all_trades)

    def _export_to_excel(self, trades: List[Trade]):
        """Export trades to Excel file with IST timestamps."""
        import pytz
        from datetime import datetime as dt
        
        if not trades:
            print("\n⚠️ No trades to export")
            return
        
        # IST timezone
        ist = pytz.timezone("Asia/Kolkata")
        
        # Build rows for Excel
        rows = []
        for trade in trades:
            # Convert entry time to IST
            entry_time_ist = ""
            if trade.entry_time:
                if trade.entry_time.tzinfo is None:
                    # Assume UTC if no timezone
                    entry_time_utc = pytz.utc.localize(trade.entry_time)
                else:
                    entry_time_utc = trade.entry_time
                entry_time_ist = entry_time_utc.astimezone(ist).strftime("%Y-%m-%d %H:%M:%S IST")
            
            # Convert exit time to IST
            exit_time_ist = ""
            if trade.exit_time:
                if isinstance(trade.exit_time, str):
                    exit_time = pd.to_datetime(trade.exit_time)
                else:
                    exit_time = trade.exit_time
                if exit_time.tzinfo is None:
                    exit_time_utc = pytz.utc.localize(exit_time)
                else:
                    exit_time_utc = exit_time
                exit_time_ist = exit_time_utc.astimezone(ist).strftime("%Y-%m-%d %H:%M:%S IST")
            
            rows.append({
                "Symbol": trade.symbol,
                "Entry Time (IST)": entry_time_ist,
                "Trade Direction": trade.direction.upper(),
                "Market Direction": trade.market_direction.upper(),
                "Pattern Type": trade.pattern_type,
                "Entry Price": trade.entry_price,
                "Stop Loss": trade.sl_price,
                "Take Profit": trade.tp_price,
                "SL Distance %": f"{trade.sl_distance_pct:.2f}%",
                "TP Distance %": f"{trade.tp_distance_pct:.2f}%",
                "TP Multiplier": trade.tp_multiplier,
                "Zone Type": trade.zone_type.upper(),
                "Zone Low": trade.zone_low,
                "Zone High": trade.zone_high,
                "Status": trade.status.upper(),
                "Candles Checked": trade.candles_checked,
                "Hours Monitored": f"{trade.candles_checked * 15 / 60:.1f}h",
                "Exit Time (IST)": exit_time_ist,
                "Exit Price": trade.exit_price if trade.exit_price else "",
                "PnL %": f"{trade.pnl_pct:+.2f}%" if trade.status in ["win", "loss"] else "",
                "PnL USDT": f"${trade.pnl_usdt:+.2f}" if trade.status in ["win", "loss"] else "",
            })
        
        # Create DataFrame
        df = pd.DataFrame(rows)
        
        # Generate filename with timestamp
        timestamp = dt.now().strftime("%Y%m%d_%H%M%S")
        filename = f"backtest_results_{timestamp}.xlsx"
        filepath = project_root / "logs" / filename
        
        # Ensure logs directory exists
        (project_root / "logs").mkdir(exist_ok=True)
        
        # Export to Excel with formatting
        try:
            with pd.ExcelWriter(filepath, engine="openpyxl") as writer:
                df.to_excel(writer, sheet_name="Trades", index=False)
                
                # Get worksheet for formatting
                worksheet = writer.sheets["Trades"]
                
                # Auto-adjust column widths
                for idx, col in enumerate(df.columns):
                    max_length = max(
                        df[col].astype(str).map(len).max(),
                        len(col)
                    ) + 2
                    worksheet.column_dimensions[chr(65 + idx)].width = min(max_length, 25)
            
            print(f"\n📄 Excel export: {filepath}")
            print(f"   Total rows: {len(rows)}")
        except ImportError:
            # Fallback to CSV if openpyxl not installed
            csv_filepath = project_root / "logs" / f"backtest_results_{timestamp}.csv"
            df.to_csv(csv_filepath, index=False)
            print(f"\n📄 CSV export (openpyxl not installed): {csv_filepath}")
            print(f"   Total rows: {len(rows)}")


async def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Simple SMC Backtester")
    parser.add_argument("--symbols", nargs="+", help="Specific symbols to test")
    parser.add_argument("--candles", type=int, default=120, help="Number of 4h candles (default: 120)")
    args = parser.parse_args()
    
    backtester = SimpleBacktester()
    
    if args.candles != 120:
        backtester.candles_4h = args.candles
        backtester.candles_15m = args.candles * 4 * 4
    
    await backtester.run(symbols=args.symbols)


if __name__ == "__main__":
    asyncio.run(main())
