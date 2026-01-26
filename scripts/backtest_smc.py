#!/usr/bin/env python3
"""
Smart Money Concept Backtesting Script

Simulates the SMC trading system for the last 3 days across all symbols.
Uses 1-minute candles to accurately determine trade outcomes.

Backtesting Flow:
1. For each symbol, fetch historical 4h candles (Service A - Direction)
2. Determine market direction (bullish/bearish/ranged)
3. Find liquidation zones (Service B - POI zones)
4. Detect reversal patterns in zones (Service C - Pattern detection)
5. Execute trades and track outcomes using 1-minute candles
6. Generate comprehensive report
"""

import asyncio
import sys
import os
import logging
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, List, Tuple
import pandas as pd
import yaml

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.exchange.coindcx_api import CoinDCXAPI
from bot.services.smart_money.service_a_direction import DirectionService
from bot.services.smart_money.service_b_liquidation import LiquidationService
from bot.services.smart_money.service_c_execution import ExecutionService
from dotenv import load_dotenv

# Load environment variables
project_root = Path(__file__).parent.parent
load_dotenv(dotenv_path=project_root / ".env")


class SMCBacktester:
    """Backtesting engine for Smart Money Concept trading system."""

    def __init__(self, config_path: str = None):
        """Initialize backtester with config."""
        # Resolve config path to absolute path
        if config_path is None:
            # Default: config.yaml in project root
            project_root = Path(__file__).parent.parent
            config_path = str(project_root / "config.yaml")
        elif not os.path.isabs(config_path):
            # If relative path, resolve from project root
            project_root = Path(__file__).parent.parent
            config_path = str(project_root / config_path.replace("../", ""))

        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        self.logger = logging.getLogger("backtester")
        self.logger.setLevel(logging.INFO)
        if not self.logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s - %(message)s"))
            self.logger.addHandler(handler)

        # Setup API
        self._setup_api()

        # Initialize services with absolute config path
        self.direction_service = DirectionService(self.config_path)
        self.liquidation_service = LiquidationService(self.config_path)
        self.execution_service = ExecutionService(self.config_path)

        # Get symbols from config
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", [])

        # Get execution config
        smc_config = self.config.get("strategy", {}).get("smart_money_execution", {})
        self.execution_timeframe = smc_config.get("execution_timeframe", "15m")
        self.trade_amount_usdt = smc_config.get("trade_amount_usdt", 30.0)
        self.sl_type = smc_config.get("sl_type", "behind_candle")
        self.sl_buffer_percent = smc_config.get("sl_buffer_percent", 0.0)

        # Risk management
        risk_config = self.config.get("risk_management", {})
        self.tp_multiplier_bullish = risk_config.get("tp_multiplier_bullish", 1.0)
        self.tp_multiplier_bearish = risk_config.get("tp_multiplier_bearish", 1.0)
        self.tp_multiplier_ranged = risk_config.get("tp_multiplier_ranged", 1.0)

        # Backtest results
        self.trades: List[Dict] = []
        self.stats = {
            "total_trades": 0,
            "winning_trades": 0,
            "losing_trades": 0,
            "total_pnl": 0.0,
            "total_pnl_percent": 0.0,
            "max_drawdown": 0.0,
            "win_rate": 0.0,
        }

        print("🚀 SMC Backtester Initialized")
        print(f"   Symbols: {len(self.symbols)}")
        print(f"   Execution Timeframe: {self.execution_timeframe}")
        print(f"   Trade Amount: ${self.trade_amount_usdt} USDT")
        print(f"   SL Type: {self.sl_type}")

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        with open(self.config_path, "r") as f:
            return yaml.safe_load(f)

    def _setup_api(self) -> None:
        """Setup CoinDCX API with credentials from environment."""
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            # For backtesting, we can use dummy credentials if not set
            # The API will still work for public endpoints (market data)
            api_key = api_key or "backtest_key"
            api_secret = api_secret or "backtest_secret"
            self.logger.warning(
                "API credentials not found, using dummy credentials for backtesting"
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

    def _get_tp_multiplier(self, direction: str) -> float:
        """Get TP multiplier based on market direction."""
        direction_lower = direction.lower()
        if direction_lower == "bullish":
            return self.tp_multiplier_bullish
        elif direction_lower == "bearish":
            return self.tp_multiplier_bearish
        else:
            return self.tp_multiplier_ranged

    async def _get_direction(
        self, symbol: str, df_4h: pd.DataFrame
    ) -> Tuple[str, dict]:
        """Simulate Service A: Determine market direction from 4h candles."""
        try:
            # Use DirectionService logic to determine direction
            # Returns: (direction, filtered_highs, filtered_lows)
            direction, filtered_highs, filtered_lows = (
                self.direction_service._analyze_market_direction_from_filtered_swings(
                    df_4h, symbol
                )
            )

            # Format direction data similar to Service A output
            direction_data = {
                "direction": direction,
                "filtered_highs": [
                    {"index": idx, "price": price} for idx, price in filtered_highs
                ],
                "filtered_lows": [
                    {"index": idx, "price": price} for idx, price in filtered_lows
                ],
            }

            return direction, direction_data
        except Exception as e:
            print(f"   ⚠️ Error determining direction for {symbol}: {e}")
            import traceback

            traceback.print_exc()
            return "ranged", {}

    async def _get_liquidation_zones(
        self, symbol: str, df_4h: pd.DataFrame, direction: str, direction_data: dict
    ) -> List[Dict]:
        """Simulate Service B: Find liquidation zones (POI zones)."""
        try:
            zones = self.liquidation_service._find_liquidation_zone(
                df_4h, direction, symbol, direction_data
            )
            return zones if zones else []
        except Exception as e:
            print(f"   ⚠️ Error finding zones for {symbol}: {e}")
            return []

    async def _detect_patterns(
        self,
        symbol: str,
        df_15m: pd.DataFrame,
        direction: str,
        zones: List[Dict],
    ) -> List[Dict]:
        """Simulate Service C: Detect reversal patterns in zones."""
        patterns = []

        print(
            f"         🔍 Pattern detection: {len(zones)} zones, {len(df_15m)} candles, direction={direction}"
        )

        for i, zone in enumerate(zones):
            poi_low = zone.get("low", 0)
            poi_high = zone.get("high", 0)
            zone_type = zone.get("type", "unknown")

            print(
                f"         Zone #{i + 1}: {zone_type} [{poi_low:.6f}, {poi_high:.6f}]"
            )

            if poi_low <= 0 or poi_high <= 0:
                print("         ⚠️ Invalid zone bounds, skipping")
                continue

            # Try swing point pattern
            try:
                pattern = self.execution_service._detect_reversal_pattern_in_zone(
                    df_15m, direction, poi_low, poi_high, symbol
                )

                if pattern and pattern.get("direction"):
                    print(
                        f"         ✅ Found swing point pattern: {pattern.get('direction')}"
                    )
                    pattern["zone"] = zone
                    patterns.append(pattern)
                else:
                    print("         ❌ No swing point pattern found")
                    # Try displacement pattern
                    if self.execution_service.displacement_enabled:
                        pattern = (
                            self.execution_service._detect_displacement_pattern_in_zone(
                                df_15m, direction, poi_low, poi_high, symbol
                            )
                        )
                        if pattern and pattern.get("direction"):
                            print(
                                f"         ✅ Found displacement pattern: {pattern.get('direction')}"
                            )
                            pattern["zone"] = zone
                            patterns.append(pattern)
                        else:
                            print("         ❌ No displacement pattern found")
            except Exception as e:
                print(f"         ⚠️ Error detecting pattern in zone #{i + 1}: {e}")
                import traceback

                traceback.print_exc()

        return patterns

    def _calculate_sl_tp(
        self, entry_price: float, direction: str, pattern: Dict, zone: Dict
    ) -> Tuple[float, float]:
        """Calculate stop loss and take profit prices."""
        pattern_sl_price = pattern.get("pattern_sl_price", 0)
        tp_multiplier = self._get_tp_multiplier(
            pattern.get("market_structure", "ranged")
        )

        if self.sl_type == "liquidity_zone":
            zone_low = zone.get("low", 0)
            zone_high = zone.get("high", 0)

            if direction == "long":
                sl_price = zone_low * (1 - self.sl_buffer_percent)
                sl_distance = entry_price - sl_price
                tp_price = entry_price + (sl_distance * tp_multiplier)
            else:  # short
                sl_price = zone_high * (1 + self.sl_buffer_percent)
                sl_distance = sl_price - entry_price
                tp_price = entry_price - (sl_distance * tp_multiplier)
        else:  # behind_candle
            if direction == "long":
                sl_price = pattern_sl_price * (1 - self.sl_buffer_percent)
                sl_distance = entry_price - sl_price
                tp_price = entry_price + (sl_distance * tp_multiplier)
            else:  # short
                sl_price = pattern_sl_price * (1 + self.sl_buffer_percent)
                sl_distance = sl_price - entry_price
                tp_price = entry_price - (sl_distance * tp_multiplier)

        return sl_price, tp_price

    async def _check_trade_outcome(
        self,
        symbol: str,
        entry_time: datetime,
        entry_price: float,
        direction: str,
        sl_price: float,
        tp_price: float,
        window_end: datetime,
    ) -> Dict:
        """Check trade outcome using 5-minute candles within the window range."""
        try:
            # Fetch 5-minute candles from entry time to window end (or 24 hours max)
            max_check_time = min(entry_time + timedelta(hours=24), window_end)
            current_time = entry_time

            # Fetch 5-minute candles in batches
            batch_size = 500
            candles_checked = 0
            max_candles = int(
                (max_check_time - entry_time).total_seconds() / 300
            )  # 5min = 300 seconds

            while candles_checked < max_candles:
                batch_start_time = entry_time + timedelta(minutes=candles_checked * 5)
                if batch_start_time > max_check_time:
                    break

                df_5m = await self.api.get_klines(
                    pair=symbol,
                    interval="5m",
                    limit=min(batch_size, max_candles - candles_checked),
                    start_time=int(batch_start_time.timestamp() * 1000),
                )

                if df_5m is None or len(df_5m) == 0:
                    break

                # Check each 5-minute candle for SL/TP hit
                for idx, candle in df_5m.iterrows():
                    candle_time = pd.to_datetime(idx)

                    if candle_time > max_check_time:
                        break

                    if candle_time <= entry_time:
                        continue  # Skip candles before entry

                    high = candle["high"]
                    low = candle["low"]

                    if direction == "long":
                        # Check for TP hit first (above entry)
                        if high >= tp_price:
                            # TP hit - winning trade
                            return {
                                "status": "win",
                                "exit_time": candle_time,
                                "exit_price": tp_price,
                                "pnl": (tp_price - entry_price) / entry_price,
                                "pnl_usdt": (tp_price - entry_price)
                                / entry_price
                                * self.trade_amount_usdt,
                            }
                        # Check for SL hit
                        if low <= sl_price:
                            # SL hit - losing trade
                            return {
                                "status": "loss",
                                "exit_time": candle_time,
                                "exit_price": sl_price,
                                "pnl": (sl_price - entry_price) / entry_price,
                                "pnl_usdt": (sl_price - entry_price)
                                / entry_price
                                * self.trade_amount_usdt,
                            }
                    else:  # short
                        # Check for TP hit first (below entry)
                        if low <= tp_price:
                            # TP hit - winning trade
                            return {
                                "status": "win",
                                "exit_time": candle_time,
                                "exit_price": tp_price,
                                "pnl": (entry_price - tp_price) / entry_price,
                                "pnl_usdt": (entry_price - tp_price)
                                / entry_price
                                * self.trade_amount_usdt,
                            }
                        # Check for SL hit
                        if high >= sl_price:
                            # SL hit - losing trade
                            return {
                                "status": "loss",
                                "exit_time": candle_time,
                                "exit_price": sl_price,
                                "pnl": (entry_price - sl_price) / entry_price,
                                "pnl_usdt": (entry_price - sl_price)
                                / entry_price
                                * self.trade_amount_usdt,
                            }

                candles_checked += len(df_5m)

                # Small delay to avoid rate limits
                await asyncio.sleep(0.1)

            # No SL/TP hit within window - mark as open
            return {
                "status": "open",
                "exit_time": None,
                "exit_price": None,
                "pnl": 0.0,
            }

        except Exception as e:
            print(f"   ⚠️ Error checking outcome for {symbol}: {e}")
            return {
                "status": "error",
                "exit_time": None,
                "exit_price": None,
                "pnl": 0.0,
            }

    async def backtest_symbol(self, symbol: str, days: int = 7) -> List[Dict]:
        """
        Backtest a single symbol using sliding window approach.

        Process:
        1. Fetch 7 days of data
        2. Use sliding window (360 hours = 15 days) with 5-hour steps
        3. For each window: determine direction/zones using 4h, detect patterns using 15m, check outcomes using 5m
        """
        print(f"\n{'=' * 80}")
        print(f"📊 Backtesting {symbol} for last {days} days")
        print(f"{'=' * 80}")

        trades = []

        try:
            # Calculate overall time range
            end_time = datetime.now()
            start_time = end_time - timedelta(days=days)

            # Sliding window parameters
            # Window size: 360 hours = 15 days (interpreted from "30*120 hours" as 30*12 = 360)
            # For trend analysis, we need enough historical data
            window_size_hours = 360  # 15 days
            step_size_hours = 5

            # We need to fetch historical data going back (window_size_hours) from start_time
            # to properly analyze the first window
            historical_start = start_time - timedelta(hours=window_size_hours)

            # Calculate number of windows within the backtest period
            total_hours = days * 24
            num_windows = max(
                1, int((total_hours - window_size_hours) / step_size_hours) + 1
            )

            print(
                f"   Historical data needed: {historical_start.strftime('%Y-%m-%d %H:%M')} to {end_time.strftime('%Y-%m-%d %H:%M')}"
            )

            print("   Using sliding window approach:")
            print(
                f"      Window size: {window_size_hours} hours ({window_size_hours / 24:.1f} days)"
            )
            print(f"      Step size: {step_size_hours} hours")
            print(f"      Number of windows: {num_windows}")

            # Process each sliding window
            for window_idx in range(num_windows):
                # Calculate window boundaries
                window_start = start_time + timedelta(
                    hours=window_idx * step_size_hours
                )
                window_end = window_start + timedelta(hours=window_size_hours)

                # Don't process windows that extend beyond the backtest period
                if window_start > end_time:
                    break

                # Clamp window_end to backtest end_time
                window_end = min(window_end, end_time)

                print(
                    f"\n   🔄 Window {window_idx + 1}/{num_windows}: "
                    f"{window_start.strftime('%Y-%m-%d %H:%M')} to {window_end.strftime('%Y-%m-%d %H:%M')}"
                )

                # Step 1: Fetch 4h candles for direction and zone analysis
                # Fetch from historical_start to ensure we have enough data for trend analysis
                print("      📊 Fetching 4h candles for direction analysis...")
                df_4h = await self.api.get_klines(
                    pair=symbol,
                    interval="4h",
                    limit=500,
                    start_time=int(historical_start.timestamp() * 1000),
                )

                if df_4h is None or len(df_4h) < 50:
                    print(
                        f"      ❌ Insufficient 4h data: {len(df_4h) if df_4h is not None else 0} candles"
                    )
                    continue

                # For direction analysis, use all data from historical_start to window_end
                # This ensures we have enough context for trend analysis
                df_4h_window = df_4h[
                    (df_4h.index >= pd.to_datetime(historical_start))
                    & (df_4h.index <= pd.to_datetime(window_end))
                ]

                if len(df_4h_window) < 50:
                    print(
                        f"      ❌ Insufficient 4h data for analysis: {len(df_4h_window)} candles"
                    )
                    continue

                print(f"      ✅ Got {len(df_4h_window)} 4h candles for analysis")

                # Step 2: Determine direction (Service A) using historical data
                print("      🔍 Determining market direction...")
                direction, direction_data = await self._get_direction(
                    symbol, df_4h_window
                )
                print(f"      ✅ Direction: {direction.upper()}")

                # Step 3: Find liquidation zones (Service B) using historical data
                print("      🔍 Finding liquidation zones...")
                zones = await self._get_liquidation_zones(
                    symbol, df_4h_window, direction, direction_data
                )
                print(f"      ✅ Found {len(zones)} zones")

                if not zones:
                    continue

                # Step 4: Fetch 15m candles for pattern detection
                # Need to fetch enough historical data for pattern detection to work
                # Pattern detection needs at least analysis_candles (10) + pattern_detection_lookback (4) + buffer
                # Fetch from historical_start to ensure we have enough context
                print("      📊 Fetching 15m candles for pattern detection...")
                df_15m = await self.api.get_klines(
                    pair=symbol,
                    interval="15m",
                    limit=500,
                    start_time=int(historical_start.timestamp() * 1000),
                )

                if df_15m is None or len(df_15m) < 20:
                    print(
                        f"      ❌ Insufficient 15m data: {len(df_15m) if df_15m is not None else 0} candles"
                    )
                    continue

                # Ensure dataframe is sorted chronologically
                df_15m = df_15m.sort_index()

                # Ensure index is DatetimeIndex
                if not isinstance(df_15m.index, pd.DatetimeIndex):
                    df_15m.index = pd.to_datetime(df_15m.index)

                # Verify required columns exist
                required_cols = ["open", "high", "low", "close", "volume"]
                missing_cols = [
                    col for col in required_cols if col not in df_15m.columns
                ]
                if missing_cols:
                    print(f"      ❌ Missing columns in 15m data: {missing_cols}")
                    continue

                # Set attrs attribute (required by pattern detection)
                if not hasattr(df_15m, "attrs"):
                    df_15m.attrs = {}
                df_15m.attrs["symbol"] = symbol

                # For pattern detection, use all data up to window_end (pattern detection needs historical context)
                # But only process trades that occur within window range
                df_15m_analysis = df_15m[
                    (df_15m.index >= pd.to_datetime(historical_start))
                    & (df_15m.index <= pd.to_datetime(window_end))
                ].copy()

                # Ensure we have enough candles for pattern detection
                min_candles_needed = max(
                    self.execution_service.analysis_candles,
                    self.execution_service.pattern_detection_lookback
                    + 3,  # lookback + buffer
                )

                if len(df_15m_analysis) < min_candles_needed:
                    print(
                        f"      ❌ Insufficient 15m data for analysis: {len(df_15m_analysis)} candles (need {min_candles_needed})"
                    )
                    continue

                # Copy attrs to analysis dataframe
                if not hasattr(df_15m_analysis, "attrs"):
                    df_15m_analysis.attrs = {}
                df_15m_analysis.attrs["symbol"] = symbol

                # Ensure analysis dataframe is sorted
                df_15m_analysis = df_15m_analysis.sort_index()

                print(
                    f"      ✅ Got {len(df_15m_analysis)} 15m candles for analysis (from {historical_start.strftime('%Y-%m-%d %H:%M')} to {window_end.strftime('%Y-%m-%d %H:%M')})"
                )

                # Step 5: Detect patterns (Service C) using 15m candles
                print("      🔍 Detecting reversal patterns...")
                patterns = await self._detect_patterns(
                    symbol, df_15m_analysis, direction, zones
                )
                print(f"      ✅ Found {len(patterns)} patterns")

                # Step 6: Process each pattern as a trade
                for i, pattern in enumerate(patterns):
                    trade_direction = pattern.get("direction")
                    pattern_candle = pattern.get("pattern_candle", {})
                    zone = pattern.get("zone", {})

                    # Get entry price (close of pattern candle)
                    entry_price = pattern_candle.get("close", 0)
                    if entry_price <= 0:
                        continue

                    # Handle timestamp
                    timestamp = pattern_candle.get("timestamp")
                    if isinstance(timestamp, str):
                        entry_time = pd.to_datetime(timestamp)
                    else:
                        entry_time = pd.to_datetime(timestamp)

                    # Skip if entry time is outside window range
                    if entry_time < window_start or entry_time > window_end:
                        continue

                    # Skip if entry time is outside overall backtest period
                    if entry_time < start_time or entry_time > end_time:
                        continue

                    # Skip if entry time is in the future
                    if entry_time > datetime.now():
                        continue

                    # Calculate SL and TP
                    sl_price, tp_price = self._calculate_sl_tp(
                        entry_price, trade_direction, pattern, zone
                    )

                    print(
                        f"\n      📈 Trade #{len(trades) + 1}: {trade_direction.upper()}"
                    )
                    print(
                        f"         Entry: ${entry_price:.6f} at {entry_time.strftime('%Y-%m-%d %H:%M')}"
                    )
                    print(f"         SL: ${sl_price:.6f}, TP: ${tp_price:.6f}")

                    # Step 7: Check trade outcome using 5m candles within window range
                    print("         Checking outcome with 5m candles...")
                    outcome = await self._check_trade_outcome(
                        symbol,
                        entry_time,
                        entry_price,
                        trade_direction,
                        sl_price,
                        tp_price,
                        window_end,
                    )

                    trade = {
                        "symbol": symbol,
                        "direction": trade_direction,
                        "entry_time": entry_time,
                        "entry_price": entry_price,
                        "sl_price": sl_price,
                        "tp_price": tp_price,
                        "zone": zone,
                        "pattern_type": pattern.get("pattern_type", "swing_point"),
                        "window_start": window_start,
                        "window_end": window_end,
                        **outcome,
                    }

                    trades.append(trade)

                    status_emoji = (
                        "✅"
                        if outcome["status"] == "win"
                        else "❌"
                        if outcome["status"] == "loss"
                        else "⏳"
                    )
                    print(
                        f"         {status_emoji} Result: {outcome['status'].upper()}"
                    )
                    if outcome["status"] in ["win", "loss"]:
                        print(
                            f"            Exit: ${outcome['exit_price']:.6f} at {outcome['exit_time']}"
                        )
                        print(
                            f"            PnL: {outcome['pnl'] * 100:.2f}% (${outcome['pnl_usdt']:.2f})"
                        )

                # Small delay between windows
                await asyncio.sleep(0.2)

        except Exception as e:
            print(f"   ❌ Error backtesting {symbol}: {e}")
            import traceback

            traceback.print_exc()

        return trades

    async def run_backtest(self, days: int = 3):
        """Run backtest for all symbols."""
        print("\n" + "=" * 80)
        print("🚀 STARTING SMC BACKTEST")
        print("=" * 80)
        print(f"Period: Last {days} days")
        print(f"Symbols: {len(self.symbols)}")
        print(f"Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("=" * 80)

        all_trades = []

        # Backtest each symbol
        for i, symbol in enumerate(self.symbols, 1):
            print(f"\n[{i}/{len(self.symbols)}] Processing {symbol}...")
            trades = await self.backtest_symbol(symbol, days)
            all_trades.extend(trades)

            # Small delay to avoid rate limits
            await asyncio.sleep(0.5)

        self.trades = all_trades
        self._calculate_stats()
        self._print_report()

    def _calculate_stats(self):
        """Calculate backtest statistics."""
        if not self.trades:
            return

        closed_trades = [t for t in self.trades if t["status"] in ["win", "loss"]]
        self.stats["total_trades"] = len(closed_trades)
        self.stats["winning_trades"] = len(
            [t for t in closed_trades if t["status"] == "win"]
        )
        self.stats["losing_trades"] = len(
            [t for t in closed_trades if t["status"] == "loss"]
        )
        self.stats["total_pnl"] = sum(t.get("pnl_usdt", 0) for t in closed_trades)
        self.stats["total_pnl_percent"] = (
            sum(t.get("pnl", 0) for t in closed_trades) * 100
        )
        self.stats["win_rate"] = (
            self.stats["winning_trades"] / self.stats["total_trades"] * 100
            if self.stats["total_trades"] > 0
            else 0
        )

        # Calculate max drawdown
        cumulative_pnl = 0
        max_pnl = 0
        max_drawdown = 0

        for trade in closed_trades:
            cumulative_pnl += trade.get("pnl_usdt", 0)
            if cumulative_pnl > max_pnl:
                max_pnl = cumulative_pnl
            drawdown = max_pnl - cumulative_pnl
            if drawdown > max_drawdown:
                max_drawdown = drawdown

        self.stats["max_drawdown"] = max_drawdown

        # Calculate per-symbol stats
        self.stats["symbol_stats"] = {}
        for symbol in set(t["symbol"] for t in self.trades):
            symbol_trades = [t for t in closed_trades if t["symbol"] == symbol]
            if symbol_trades:
                wins = len([t for t in symbol_trades if t["status"] == "win"])
                losses = len([t for t in symbol_trades if t["status"] == "loss"])
                pnl = sum(t.get("pnl_usdt", 0) for t in symbol_trades)
                self.stats["symbol_stats"][symbol] = {
                    "trades": len(symbol_trades),
                    "wins": wins,
                    "losses": losses,
                    "win_rate": wins / len(symbol_trades) * 100 if symbol_trades else 0,
                    "pnl": pnl,
                }

    def _print_report(self):
        """Print backtest report."""
        print("\n" + "=" * 80)
        print("📊 BACKTEST RESULTS")
        print("=" * 80)

        if not self.trades:
            print("❌ No trades executed during backtest period")
            return

        closed_trades = [t for t in self.trades if t["status"] in ["win", "loss"]]
        open_trades = [t for t in self.trades if t["status"] == "open"]

        print("\n📈 Overall Statistics:")
        print(f"   Total Trades: {self.stats['total_trades']}")
        print(
            f"   Winning Trades: {self.stats['winning_trades']} ({self.stats['win_rate']:.2f}%)"
        )
        print(f"   Losing Trades: {self.stats['losing_trades']}")
        print(f"   Open Trades: {len(open_trades)}")
        print(
            f"   Total PnL: ${self.stats['total_pnl']:.2f} ({self.stats['total_pnl_percent']:.2f}%)"
        )
        print(f"   Max Drawdown: ${self.stats['max_drawdown']:.2f}")

        if closed_trades:
            avg_win = sum(
                t.get("pnl_usdt", 0) for t in closed_trades if t["status"] == "win"
            ) / max(self.stats["winning_trades"], 1)
            avg_loss = sum(
                t.get("pnl_usdt", 0) for t in closed_trades if t["status"] == "loss"
            ) / max(self.stats["losing_trades"], 1)
            print(f"   Average Win: ${avg_win:.2f}")
            print(f"   Average Loss: ${avg_loss:.2f}")
            if avg_loss != 0:
                print(f"   Risk/Reward Ratio: {abs(avg_win / avg_loss):.2f}:1")

        print("\n📋 Trade Details:")
        for i, trade in enumerate(closed_trades[:20], 1):  # Show first 20
            status_emoji = "✅" if trade["status"] == "win" else "❌"
            print(
                f"   {i}. {status_emoji} {trade['symbol']} {trade['direction'].upper()} "
                f"Entry: ${trade['entry_price']:.6f} → "
                f"{'TP' if trade['status'] == 'win' else 'SL'}: ${trade.get('exit_price', 0):.6f} "
                f"({trade.get('pnl', 0) * 100:.2f}%)"
            )

        if len(closed_trades) > 20:
            print(f"   ... and {len(closed_trades) - 20} more trades")

        # Per-symbol statistics
        if self.stats.get("symbol_stats"):
            print("\n📊 Per-Symbol Statistics:")
            for symbol, stats in sorted(
                self.stats["symbol_stats"].items(),
                key=lambda x: x[1]["pnl"],
                reverse=True,
            ):
                pnl_emoji = (
                    "✅" if stats["pnl"] > 0 else "❌" if stats["pnl"] < 0 else "➖"
                )
                print(
                    f"   {pnl_emoji} {symbol}: {stats['trades']} trades, "
                    f"{stats['wins']}W/{stats['losses']}L ({stats['win_rate']:.1f}%), "
                    f"PnL: ${stats['pnl']:.2f}"
                )

        print("\n" + "=" * 80)


async def main():
    """Main entry point."""
    backtester = SMCBacktester()
    await backtester.run_backtest(days=7)


if __name__ == "__main__":
    asyncio.run(main())
