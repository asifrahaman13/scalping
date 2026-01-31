#!/usr/bin/env python3
"""
Simple SMC Backtest Script

Reuses the refactored service modules (A, B, C) for maximum code reuse.

Algorithm:
1. Fetch 4h candles, use Service A logic for direction
2. Use Service B logic for POI zone creation
3. Fetch 15m candles, use Service C pattern detection
4. Simulate trades and track outcomes
"""

import asyncio
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
import yaml
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.exchange.coindcx_api import CoinDCXAPI

# Import service classes - backtest REUSES their methods directly
from bot.services.smart_money.service_a_direction import DirectionService
from bot.services.smart_money.service_b_liquidation import (
    LiquidationService,
    DirectionData,
)
from bot.services.smart_money.service_c_execution import ExecutionService

# Suppress service logs
logging.getLogger("service_a_direction").setLevel(logging.WARNING)
logging.getLogger("service_b_liquidation").setLevel(logging.WARNING)
logging.getLogger("service_c_execution").setLevel(logging.WARNING)

# Load environment
project_root = Path(__file__).parent.parent
load_dotenv(dotenv_path=project_root / ".env")


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class Trade:
    """Represents a single trade."""

    symbol: str
    direction: str
    market_direction: str
    pattern_type: str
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
    status: str = "open"
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    pnl_pct: float = 0.0
    pnl_usdt: float = 0.0
    candles_checked: int = 0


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
    def closed_count(self) -> int:
        return self.wins + self.losses

    @property
    def win_rate(self) -> float:
        return (self.wins / self.closed_count * 100) if self.closed_count > 0 else 0.0

    @property
    def total_pnl_pct(self) -> float:
        return sum(t.pnl_pct for t in self.trades if t.status in ["win", "loss"])

    @property
    def total_pnl_usdt(self) -> float:
        return sum(t.pnl_usdt for t in self.trades if t.status in ["win", "loss"])


# =============================================================================
# Backtester
# =============================================================================


class SimpleBacktester:
    """Simple backtester reusing refactored service modules."""

    def __init__(self, config_path: Optional[str] = None):
        """Initialize backtester."""
        if config_path is None:
            config_path = str(project_root / "config.yaml")

        self._config_path = config_path
        self._raw_config = self._load_config()
        self._logger = self._setup_logger()
        self._api = self._setup_api()

        # Initialize services to reuse their methods
        self._direction_service = DirectionService(config_path=config_path)
        self._liquidation_service = LiquidationService(config_path=config_path)
        self._execution_service = ExecutionService(config_path=config_path)

        # Load backtest parameters
        self._load_parameters()
        self._print_config()

    def _load_config(self) -> dict:
        """Load YAML config."""
        with open(self._config_path, "r") as f:
            return yaml.safe_load(f)

    def _setup_logger(self) -> logging.Logger:
        """Setup logger."""
        logger = logging.getLogger("backtest")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s - %(message)s"))
            logger.addHandler(handler)
        return logger

    def _setup_api(self) -> CoinDCXAPI:
        """Setup API client."""
        return CoinDCXAPI(
            api_key=os.getenv("COINDCX_API_KEY", "backtest"),
            api_secret=os.getenv("COINDCX_API_SECRET", "backtest"),
            base_url=self._raw_config.get("exchange", {}).get(
                "base_url", "https://api.coindcx.com"
            ),
            logger=self._logger,
            use_futures=True,
            config=self._raw_config,
        )

    def _load_parameters(self) -> None:
        """Load backtest parameters."""
        market_config = self._raw_config.get("market", {})
        self._symbols = market_config.get("symbols", [])

        # Candle counts
        self._candles_4h = 120
        self._candles_15m = self._candles_4h * 16

        # Get configs from services (already parsed)
        self._dir_config = self._direction_service._config
        self._exec_config = self._execution_service._config

        # Trade amount
        smc_config = self._raw_config.get("strategy", {}).get(
            "smart_money_execution", {}
        )
        self._trade_amount_usdt = smc_config.get("trade_amount_usdt", 30.0)

        # Trading fee (for PnL calculation)
        risk_config = self._raw_config.get("risk_management", {})
        self._trading_fee_pct = risk_config.get("trading_fee_percent", 0.12)

        # Market direction filters
        self._trade_bullish = smc_config.get("trade_bullish_markets", True)
        self._trade_bearish = smc_config.get("trade_bearish_markets", True)
        self._trade_ranged = smc_config.get("trade_ranged_markets", True)

        # Ranged market zone limits
        redis_config = self._raw_config.get("redis", {})
        self._ranged_max_resistance = redis_config.get("ranged_max_resistance_zones", 1)
        self._ranged_max_support = redis_config.get("ranged_max_support_zones", 1)

    def _print_config(self) -> None:
        """Print configuration summary."""
        print("\n" + "=" * 80)
        print("🚀 SIMPLE SMC BACKTESTER (Refactored)")
        print("=" * 80)
        print(f"   4H Candles: {self._candles_4h}")
        print(f"   15M Candles: {self._candles_15m}")
        print(f"   Trade Amount: ${self._trade_amount_usdt}")
        print(f"   Trading Fee: {self._trading_fee_pct}% per trade")
        print(f"   Symbols: {len(self._symbols)}")
        print(
            f"   Markets: Bullish={'✅' if self._trade_bullish else '❌'}, Bearish={'✅' if self._trade_bearish else '❌'}, Ranged={'✅' if self._trade_ranged else '❌'}"
        )
        print("\n📋 DIRECTION CONFIG (from Service A):")
        print(f"   Cascade Configs: {self._dir_config.direction_cascade}")
        print(f"   Min Swings: {self._dir_config.min_swings_required}")
        print("\n📊 LIQUIDATION CONFIG (from Service B):")
        fvg_status = (
            "✅ enabled"
            if self._liquidation_service._config.fvg_zones_enabled
            else "❌ disabled"
        )
        print(f"   FVG Zones: {fvg_status}")
        print("\n📊 EXECUTION CONFIG (from Service C):")
        print(
            f"   Swing Point: {'enabled' if self._exec_config.swing_point_enabled else 'disabled'}"
        )
        print(
            f"   Breakout Candle: {'enabled' if self._exec_config.breakout_candle_enabled else 'disabled'}"
        )
        print(f"   Strong Wick Ratio: {self._exec_config.strong_wick_ratio}")
        print(f"   Wick Respect Candles: {self._exec_config.wick_respect_candles}")
        print(
            f"   SL Type: {self._exec_config.sl_type} (Breakout always uses behind_candle)"
        )
        print(f"   SL Buffer: {self._exec_config.sl_buffer_percent * 100:.2f}%")
        print(
            f"   Max SL Cap: {self._exec_config.adaptive_tp_max_sl_distance_pct_cap}% (skip={self._exec_config.skip_if_sl_exceeds_cap})"
        )
        print(f"   Min SL: {self._exec_config.adaptive_tp_min_sl_distance_pct}%")
        print("=" * 80)

    # =========================================================================
    # Service A: Direction (REUSES DirectionService._run_cascade_detection)
    # =========================================================================

    def _analyze_direction(
        self, df: pd.DataFrame, symbol: str
    ) -> Tuple[str, List, List]:
        """Analyze market direction by calling DirectionService method directly."""
        # Call Service A's cascade detection method directly
        result = self._direction_service._run_cascade_detection(df, symbol)
        return result.direction, result.filtered_highs, result.filtered_lows

    # =========================================================================
    # Service B: POI Zones (REUSES LiquidationService._find_all_poi_zones)
    # =========================================================================

    def _create_poi_zones(
        self, df: pd.DataFrame, direction: str, highs: List, lows: List
    ) -> List[Dict]:
        """Create POI zones by calling LiquidationService method directly."""
        # Create DirectionData object (same structure Service B expects from Redis)
        direction_data = DirectionData(
            symbol="BACKTEST",
            direction=direction,
            filtered_highs=highs,
            filtered_lows=lows,
            timestamp="",
            raw_data={},
        )

        # Call Service B's _find_all_poi_zones method directly
        raw_zones = self._liquidation_service._find_all_poi_zones(
            df, direction, direction_data, "BACKTEST"
        )

        # Normalize zones using Service B's _build_liquidation_zone method
        last_price = float(df.iloc[-1]["close"])
        normalized_zones = []

        for poi_zone in raw_zones:
            zone = self._liquidation_service._build_liquidation_zone(
                poi_zone, direction, len(df), last_price
            )
            if zone:
                normalized_zones.append(
                    {
                        "type": zone.zone_type,
                        "low": zone.low,
                        "high": zone.high,
                        "last_price": last_price,
                    }
                )

        return normalized_zones

    # =========================================================================
    # Service C: Pattern Detection (reuses ExecutionService methods)
    # =========================================================================

    def _check_pattern(
        self, df: pd.DataFrame, direction: str, zone: Dict, symbol: str
    ) -> Optional[Dict]:
        """Check for patterns using Service C methods."""
        zone_type = zone.get("type", "")
        poi_low = zone.get("low", 0)
        poi_high = zone.get("high", 0)

        # Determine pattern bias
        if direction == "bullish" and zone_type != "support":
            return None
        if direction == "bearish" and zone_type != "resistance":
            return None

        if direction == "ranged":
            pattern_bias = (
                "bullish"
                if zone_type == "support"
                else "bearish"
                if zone_type == "resistance"
                else None
            )
            if not pattern_bias:
                return None
        else:
            pattern_bias = direction

        # Try Breakout Candle first (reuse ExecutionService method)
        if self._exec_config.breakout_candle_enabled:
            result = self._execution_service._detect_breakout_candle_in_zone(
                df, pattern_bias, poi_low, poi_high, symbol
            )
            if result and result.get("direction"):
                return {
                    "pattern_type": "breakout_candle",
                    "direction": result["direction"],
                    "pattern_sl_price": result.get("pattern_sl_price"),
                    "force_sl_type": result.get(
                        "force_sl_type"
                    ),  # Always behind_candle for breakout
                }

        # Try Swing Point (reuse ExecutionService method)
        if self._exec_config.swing_point_enabled:
            result = self._execution_service._detect_reversal_pattern_in_zone(
                df, pattern_bias, poi_low, poi_high, symbol
            )
            if result and result.get("direction"):
                return {
                    "pattern_type": "swing_point",
                    "direction": result["direction"],
                    "pattern_sl_price": result.get("pattern_sl_price"),
                    "force_sl_type": None,  # Uses config sl_type setting
                }

        return None

    # =========================================================================
    # SL/TP Calculation (REUSES ExecutionService._calculate_sl_tp directly)
    # =========================================================================

    def _calculate_sl_tp(
        self,
        entry_price: float,
        trade_dir: str,
        zone: Dict,
        pattern_type: str,
        market_dir: str,
        pattern_sl: Optional[float],
        force_sl_type: Optional[str] = None,
    ) -> Optional[Tuple[float, float, float, float, float]]:
        """Calculate SL/TP prices by calling ExecutionService method directly.

        Returns:
            Tuple of (sl_price, tp_price, sl_pct, tp_pct, tp_mult) or None if trade should be skipped
        """
        zone_low = zone.get("low", 0)
        zone_high = zone.get("high", 0)

        # Call Service C's _calculate_sl_tp method directly (with pattern SL support)
        sl_price, tp_price, sl_distance, tp_mult, tp_source = (
            self._execution_service._calculate_sl_tp(
                direction=trade_dir,
                entry_price=entry_price,
                zone_low=zone_low,
                zone_high=zone_high,
                pattern_type=pattern_type,
                tp_multiplier_override=None,
                pattern_sl_price=pattern_sl,
                force_sl_type=force_sl_type,
            )
        )

        # Check if trade was skipped due to SL cap
        if tp_source == "skipped":
            return None

        # Calculate percentages for reporting
        sl_pct = (abs(entry_price - sl_price) / entry_price) * 100
        tp_pct = (abs(tp_price - entry_price) / entry_price) * 100

        return sl_price, tp_price, sl_pct, tp_pct, tp_mult

    # =========================================================================
    # Trade Simulation
    # =========================================================================

    def _simulate_trade(
        self, df: pd.DataFrame, entry_idx: int, trade_dir: str, sl: float, tp: float
    ) -> Tuple[str, Optional[int], Optional[float], int]:
        """Simulate trade outcome by scanning candles."""
        for i in range(entry_idx + 1, len(df)):
            candle = df.iloc[i]
            if trade_dir == "long":
                if candle["high"] >= tp:
                    return "win", i, tp, i - entry_idx
                if candle["low"] <= sl:
                    return "loss", i, sl, i - entry_idx
            else:
                if candle["low"] <= tp:
                    return "win", i, tp, i - entry_idx
                if candle["high"] >= sl:
                    return "loss", i, sl, i - entry_idx

        return "open", None, None, len(df) - entry_idx - 1

    # =========================================================================
    # Main Backtest
    # =========================================================================

    async def backtest_symbol(self, symbol: str) -> BacktestResult:
        """Run backtest for a single symbol."""
        print(f"\n{'=' * 60}")
        print(f"📊 {symbol}")
        print(f"{'=' * 60}")

        result = BacktestResult(symbol=symbol, market_direction="unknown", num_zones=0)

        try:
            # Step 1: Fetch 4h candles
            df_4h = await self._api.get_klines(
                pair=symbol, interval="4h", limit=self._candles_4h
            )
            if df_4h is None or len(df_4h) < 50:
                print("   ❌ Insufficient 4h data")
                return result
            print(f"   ✅ {len(df_4h)} 4h candles")

            # Step 2: Direction (Service A)
            direction, highs, lows = self._analyze_direction(df_4h, symbol)
            result.market_direction = direction
            print(
                f"   ✅ Direction: {direction.upper()} ({len(highs)}H/{len(lows)}L swings)"
            )

            # Check if we should trade this market direction
            skip_market = (
                (direction == "bullish" and not self._trade_bullish)
                or (direction == "bearish" and not self._trade_bearish)
                or (direction == "ranged" and not self._trade_ranged)
            )
            if skip_market:
                print(f"   ⏭️ Skipping {direction.upper()} market (disabled in config)")
                return result

            # Step 3: POI Zones (Service B)
            zones = self._create_poi_zones(df_4h, direction, highs, lows)
            result.num_zones = len(zones)
            if not zones:
                print("   ⚠️ No zones found")
                return result
            print(f"   ✅ {len(zones)} POI zones")

            # Step 4: Fetch 15m candles
            first_idx_dt: pd.Timestamp = pd.Timestamp(df_4h.index[0])  # type: ignore[assignment]
            start_ts = int(first_idx_dt.timestamp() * 1000)
            df_15m = await self._api.get_klines(
                pair=symbol,
                interval="15m",
                limit=self._candles_15m,
                start_time=start_ts,
            )
            if df_15m is None or len(df_15m) < 100:
                print("   ❌ Insufficient 15m data")
                return result
            print(f"   ✅ {len(df_15m)} 15m candles")

            # Filter zones by direction
            valid_zones = [
                z
                for z in zones
                if (direction == "bullish" and z["type"] == "support")
                or (direction == "bearish" and z["type"] == "resistance")
                or direction == "ranged"
            ]

            # Step 5: Simulate trades candle-by-candle
            active_trade: Optional[Dict] = None
            min_candles = max(self._exec_config.wick_respect_candles + 10, 50)

            for idx in range(min_candles, len(df_15m)):
                candle = df_15m.iloc[idx]

                # Check active trade
                if active_trade:
                    high, low = float(candle["high"]), float(candle["low"])
                    trade_dir = active_trade["direction"]
                    sl, tp = active_trade["sl_price"], active_trade["tp_price"]

                    closed = False
                    if trade_dir == "long":
                        if high >= tp:
                            (
                                active_trade["status"],
                                active_trade["exit_price"],
                                closed,
                            ) = "win", tp, True
                        elif low <= sl:
                            (
                                active_trade["status"],
                                active_trade["exit_price"],
                                closed,
                            ) = "loss", sl, True
                    else:
                        if low <= tp:
                            (
                                active_trade["status"],
                                active_trade["exit_price"],
                                closed,
                            ) = "win", tp, True
                        elif high >= sl:
                            (
                                active_trade["status"],
                                active_trade["exit_price"],
                                closed,
                            ) = "loss", sl, True

                    if closed:
                        active_trade["exit_time"] = pd.Timestamp(
                            str(df_15m.index[idx])
                        ).to_pydatetime()
                        active_trade["candles_checked"] = (
                            idx - active_trade["entry_idx"]
                        )

                        # Calculate PnL (with trading fees deducted)
                        entry = active_trade["entry_price"]
                        exit_p = active_trade["exit_price"]
                        gross_pnl_pct = (
                            ((exit_p - entry) / entry * 100)
                            if trade_dir == "long"
                            else ((entry - exit_p) / entry * 100)
                        )
                        if active_trade["status"] == "loss":
                            gross_pnl_pct = -abs(gross_pnl_pct)
                        # Deduct trading fee from PnL
                        pnl_pct = gross_pnl_pct - self._trading_fee_pct
                        active_trade["pnl_pct"] = pnl_pct
                        active_trade["pnl_usdt"] = (
                            pnl_pct / 100 * self._trade_amount_usdt
                        )

                        # Record trade
                        trade = Trade(
                            **{
                                k: v
                                for k, v in active_trade.items()
                                if k != "entry_idx"
                            }
                        )
                        result.trades.append(trade)

                        status_emoji = "✅" if trade.status == "win" else "❌"
                        print(
                            f"   {status_emoji} #{len(result.trades)}: {trade.direction.upper()} | {trade.pnl_pct:+.2f}%"
                        )

                        active_trade = None
                        continue

                # Look for new signals
                if active_trade is None:
                    df_window = df_15m.iloc[: idx + 1]
                    current_candle = df_15m.iloc[idx]
                    current_high = float(current_candle["high"])
                    current_low = float(current_candle["low"])

                    for zone in valid_zones:
                        poi_low = zone.get("low", 0)
                        poi_high = zone.get("high", 0)

                        # CRITICAL: Only check for patterns if CURRENT candle touches the zone
                        # This prevents re-detecting old patterns when price is far from zone
                        current_touches_zone = (
                            (poi_low <= current_low <= poi_high)
                            or (poi_low <= current_high <= poi_high)
                            or (current_low <= poi_low and current_high >= poi_high)
                        )

                        if not current_touches_zone:
                            continue

                        pattern = self._check_pattern(
                            df_window, direction, zone, symbol
                        )

                        if pattern and idx + 1 < len(df_15m):
                            entry_candle = df_15m.iloc[idx + 1]
                            entry_price = float(entry_candle["open"])
                            entry_time = pd.Timestamp(
                                str(df_15m.index[idx + 1])
                            ).to_pydatetime()

                            sl_tp_result = self._calculate_sl_tp(
                                entry_price,
                                pattern["direction"],
                                zone,
                                pattern["pattern_type"],
                                direction,
                                pattern.get("pattern_sl_price"),
                                pattern.get("force_sl_type"),
                            )

                            # Skip if SL exceeds cap (when skip_if_sl_exceeds_cap=true)
                            if sl_tp_result is None:
                                continue

                            sl, tp, sl_pct, tp_pct, tp_mult = sl_tp_result

                            # Skip if SL too small
                            if (
                                sl_pct
                                < self._exec_config.adaptive_tp_min_sl_distance_pct
                            ):
                                continue

                            active_trade = {
                                "symbol": symbol,
                                "direction": pattern["direction"],
                                "market_direction": direction,
                                "pattern_type": pattern["pattern_type"],
                                "entry_idx": idx + 1,
                                "entry_time": entry_time,
                                "entry_price": entry_price,
                                "sl_price": sl,
                                "tp_price": tp,
                                "sl_distance_pct": sl_pct,
                                "tp_distance_pct": tp_pct,
                                "tp_multiplier": tp_mult,
                                "zone_type": zone.get("type", "unknown"),
                                "zone_low": zone.get("low", 0),
                                "zone_high": zone.get("high", 0),
                                "status": "open",
                            }

                            print(
                                f"   🔔 Signal: {pattern['direction'].upper()} @ ${entry_price:.4f}"
                            )
                            break

            # Handle remaining open trade
            if active_trade:
                active_trade["candles_checked"] = (
                    len(df_15m) - 1 - active_trade["entry_idx"]
                )
                trade = Trade(
                    **{k: v for k, v in active_trade.items() if k != "entry_idx"}
                )
                result.trades.append(trade)
                print(
                    f"   ⏳ #{len(result.trades)}: OPEN after {trade.candles_checked} candles"
                )

            print(
                f"\n   📊 Summary: {result.num_trades} trades | {result.wins}W/{result.losses}L | {result.win_rate:.0f}% WR | ${result.total_pnl_usdt:+.2f}"
            )

        except Exception as e:
            print(f"   ❌ Error: {e}")
            import traceback

            traceback.print_exc()

        return result

    async def run(self, symbols: Optional[List[str]] = None):
        """Run backtest for all symbols."""
        symbols_to_test = symbols or self._symbols

        print(f"\n🚀 STARTING BACKTEST: {len(symbols_to_test)} symbols")

        results: List[BacktestResult] = []
        for i, symbol in enumerate(symbols_to_test, 1):
            print(f"\n[{i}/{len(symbols_to_test)}]", end="")
            result = await self.backtest_symbol(symbol)
            results.append(result)
            await asyncio.sleep(0.3)

        self._print_report(results)

    def _print_report(self, results: List[BacktestResult]) -> None:
        """Print backtest report."""
        all_trades = [t for r in results for t in r.trades]
        closed = [t for t in all_trades if t.status in ("win", "loss")]
        wins = len([t for t in closed if t.status == "win"])
        total_pnl = sum(t.pnl_usdt for t in closed)

        print("\n" + "=" * 80)
        print("📊 BACKTEST REPORT")
        print("=" * 80)
        print(f"   Total Signals: {len(all_trades)}")
        print(f"   Closed: {len(closed)} (W: {wins}, L: {len(closed) - wins})")
        print(
            f"   Win Rate: {wins / len(closed) * 100:.1f}%"
            if closed
            else "   Win Rate: N/A"
        )
        print(f"   Total PnL: ${total_pnl:+.2f}")

        # By pattern
        print("\n📊 BY PATTERN")
        for pt in ["swing_point", "breakout_candle"]:
            pt_trades = [t for t in closed if t.pattern_type == pt]
            if pt_trades:
                pt_wins = len([t for t in pt_trades if t.status == "win"])
                pt_pnl = sum(t.pnl_usdt for t in pt_trades)
                print(f"   {pt}: {len(pt_trades)} trades, {pt_wins}W, ${pt_pnl:+.2f}")

        # By direction
        print("\n📊 BY MARKET DIRECTION")
        for md in ["bullish", "bearish", "ranged"]:
            md_trades = [t for t in closed if t.market_direction == md]
            if md_trades:
                md_wins = len([t for t in md_trades if t.status == "win"])
                md_pnl = sum(t.pnl_usdt for t in md_trades)
                print(f"   {md}: {len(md_trades)} trades, {md_wins}W, ${md_pnl:+.2f}")

        # Per symbol
        print("\n📋 PER SYMBOL")
        for r in sorted(results, key=lambda x: x.total_pnl_usdt, reverse=True):
            if r.num_trades > 0:
                emoji = (
                    "✅"
                    if r.total_pnl_usdt > 0
                    else "❌"
                    if r.total_pnl_usdt < 0
                    else "➖"
                )
                print(
                    f"   {emoji} {r.symbol}: {r.market_direction.upper()}, {r.wins}W/{r.losses}L, ${r.total_pnl_usdt:+.2f}"
                )

        print("=" * 80)

        # Export
        self._export_to_excel(all_trades)

    def _export_to_excel(self, trades: List[Trade]) -> None:
        """Export trades to Excel with multiple sheets."""
        if not trades:
            return

        import pytz

        ist = pytz.timezone("Asia/Kolkata")

        def format_time(dt: Optional[datetime]) -> str:
            """Format datetime to IST string."""
            if dt is None:
                return ""
            if dt.tzinfo is None:
                dt = pytz.utc.localize(dt)
            return dt.astimezone(ist).strftime("%Y-%m-%d %H:%M IST")

        # Sheet 1: Trade Details
        trade_rows = []
        for t in trades:
            trade_rows.append(
                {
                    "Symbol": t.symbol,
                    "Entry Time (IST)": format_time(t.entry_time),
                    "Direction": t.direction.upper(),
                    "Market": t.market_direction.upper(),
                    "Pattern": t.pattern_type,
                    "Zone Type": t.zone_type.upper(),
                    "Zone Low": t.zone_low,
                    "Zone High": t.zone_high,
                    "Entry Price": t.entry_price,
                    "SL Price": t.sl_price,
                    "TP Price": t.tp_price,
                    "SL%": f"{t.sl_distance_pct:.2f}%",
                    "TP%": f"{t.tp_distance_pct:.2f}%",
                    "TP Mult": t.tp_multiplier,
                    "Status": t.status.upper(),
                    "Exit Time (IST)": format_time(t.exit_time),
                    "Exit Price": t.exit_price if t.exit_price else "",
                    "Candles": t.candles_checked,
                    "Duration (hrs)": f"{t.candles_checked * 0.25:.1f}",
                    "PnL%": f"{t.pnl_pct:+.2f}%" if t.status != "open" else "",
                    "PnL$": f"${t.pnl_usdt:+.2f}" if t.status != "open" else "",
                }
            )
        df_trades = pd.DataFrame(trade_rows)

        # Sheet 2: Per-Symbol Statistics
        symbols = set(t.symbol for t in trades)
        symbol_rows = []
        for sym in sorted(symbols):
            sym_trades = [t for t in trades if t.symbol == sym]
            closed = [t for t in sym_trades if t.status in ("win", "loss")]
            wins = len([t for t in closed if t.status == "win"])
            losses = len([t for t in closed if t.status == "loss"])
            open_count = len([t for t in sym_trades if t.status == "open"])
            total_pnl = sum(t.pnl_usdt for t in closed)
            total_pnl_pct = sum(t.pnl_pct for t in closed)
            win_rate = (wins / len(closed) * 100) if closed else 0
            market_dir = sym_trades[0].market_direction if sym_trades else "unknown"

            symbol_rows.append(
                {
                    "Symbol": sym,
                    "Market Direction": market_dir.upper(),
                    "Total Trades": len(sym_trades),
                    "Closed": len(closed),
                    "Open": open_count,
                    "Wins": wins,
                    "Losses": losses,
                    "Win Rate": f"{win_rate:.1f}%",
                    "Net PnL%": f"{total_pnl_pct:+.2f}%",
                    "Net PnL$": f"${total_pnl:+.2f}",
                    "Avg PnL/Trade": f"${total_pnl / len(closed):.2f}"
                    if closed
                    else "$0.00",
                }
            )
        df_symbols = pd.DataFrame(symbol_rows)

        # Sheet 3: Overall Summary
        closed_trades = [t for t in trades if t.status in ("win", "loss")]
        total_wins = len([t for t in closed_trades if t.status == "win"])
        total_losses = len([t for t in closed_trades if t.status == "loss"])
        total_open = len([t for t in trades if t.status == "open"])
        net_pnl = sum(t.pnl_usdt for t in closed_trades)
        net_pnl_pct = sum(t.pnl_pct for t in closed_trades)
        win_rate = (total_wins / len(closed_trades) * 100) if closed_trades else 0

        # By pattern type
        swing_trades = [t for t in closed_trades if t.pattern_type == "swing_point"]
        breakout_trades = [
            t for t in closed_trades if t.pattern_type == "breakout_candle"
        ]

        # By market direction
        bullish_trades = [t for t in closed_trades if t.market_direction == "bullish"]
        bearish_trades = [t for t in closed_trades if t.market_direction == "bearish"]
        ranged_trades = [t for t in closed_trades if t.market_direction == "ranged"]

        def calc_stats(trade_list: List[Trade]) -> Tuple[int, int, float, float]:
            if not trade_list:
                return 0, 0, 0.0, 0.0
            wins = len([t for t in trade_list if t.status == "win"])
            wr = (wins / len(trade_list) * 100) if trade_list else 0
            pnl = sum(t.pnl_usdt for t in trade_list)
            return len(trade_list), wins, wr, pnl

        summary_rows = [
            {"Metric": "OVERALL STATISTICS", "Value": ""},
            {"Metric": "Total Trades", "Value": len(trades)},
            {"Metric": "Closed Trades", "Value": len(closed_trades)},
            {"Metric": "Open Trades", "Value": total_open},
            {"Metric": "Wins", "Value": total_wins},
            {"Metric": "Losses", "Value": total_losses},
            {"Metric": "Win Rate", "Value": f"{win_rate:.1f}%"},
            {"Metric": "Net PnL%", "Value": f"{net_pnl_pct:+.2f}%"},
            {"Metric": "Net PnL$", "Value": f"${net_pnl:+.2f}"},
            {
                "Metric": "Avg PnL/Trade",
                "Value": f"${net_pnl / len(closed_trades):.2f}"
                if closed_trades
                else "$0.00",
            },
            {"Metric": "", "Value": ""},
            {"Metric": "BY PATTERN TYPE", "Value": ""},
        ]

        for name, tlist in [
            ("Swing Point", swing_trades),
            ("Breakout Candle", breakout_trades),
        ]:
            cnt, wins, wr, pnl = calc_stats(tlist)
            if cnt > 0:
                summary_rows.append({"Metric": f"  {name} - Trades", "Value": cnt})
                summary_rows.append(
                    {"Metric": f"  {name} - Win Rate", "Value": f"{wr:.1f}%"}
                )
                summary_rows.append(
                    {"Metric": f"  {name} - PnL$", "Value": f"${pnl:+.2f}"}
                )

        summary_rows.append({"Metric": "", "Value": ""})
        summary_rows.append({"Metric": "BY MARKET DIRECTION", "Value": ""})

        for name, tlist in [
            ("Bullish", bullish_trades),
            ("Bearish", bearish_trades),
            ("Ranged", ranged_trades),
        ]:
            cnt, wins, wr, pnl = calc_stats(tlist)
            if cnt > 0:
                summary_rows.append({"Metric": f"  {name} - Trades", "Value": cnt})
                summary_rows.append(
                    {"Metric": f"  {name} - Win Rate", "Value": f"{wr:.1f}%"}
                )
                summary_rows.append(
                    {"Metric": f"  {name} - PnL$", "Value": f"${pnl:+.2f}"}
                )

        df_summary = pd.DataFrame(summary_rows)

        # Write to Excel with multiple sheets
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filepath = project_root / "logs" / f"backtest_{timestamp}.xlsx"
        (project_root / "logs").mkdir(exist_ok=True)

        try:
            with pd.ExcelWriter(filepath, engine="openpyxl") as writer:
                df_trades.to_excel(writer, sheet_name="Trades", index=False)
                df_symbols.to_excel(writer, sheet_name="Per Symbol", index=False)
                df_summary.to_excel(writer, sheet_name="Summary", index=False)

            print(f"\n📄 Exported: {filepath}")
            print("   Sheets: Trades, Per Symbol, Summary")
        except Exception:
            csv_path = project_root / "logs" / f"backtest_{timestamp}.csv"
            df_trades.to_csv(csv_path, index=False)
            print(f"\n📄 Exported (CSV, trades only): {csv_path}")


# =============================================================================
# Entry Point
# =============================================================================


async def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="SMC Backtester")
    parser.add_argument("--symbols", nargs="+", help="Symbols to test")
    parser.add_argument("--candles", type=int, default=120, help="4h candles count")
    args = parser.parse_args()

    backtester = SimpleBacktester()
    if args.candles != 120:
        backtester._candles_4h = args.candles
        backtester._candles_15m = args.candles * 16

    await backtester.run(symbols=args.symbols)


if __name__ == "__main__":
    asyncio.run(main())
