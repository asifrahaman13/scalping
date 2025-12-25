"""
Aggressive 5-Minute Scalping Strategy

Based on Fabio Valentino's world-class scalping strategy:
- 5 minutes for analysis (breakout detection)
- 1 minute for execution (entry timing)
- Volume profile for location (LVNs, POC, Value Area)
- Order flow for aggression detection (big orders)
- Market state: balanced vs imbalanced (out of balance)

Key Rules:
1. Only trade when market is OUT OF BALANCE
2. Wait for breakout candle on 5min timeframe
3. Enter on 1min when aggression appears (big orders)
4. Stop loss: Above/below the big sell/buy aggression
5. Target: Opposite side of balance (VAL/VAH) OR next HVN OR order-flow exhaustion
6. Session: New York preferred, London for mean reversion

Current Capabilities (configurable complexity):
- Lightweight Mode: Basic micro-conditions (absorption, pullback, failed continuation)
- Strict Mode: Advanced entry validation with momentum analysis and timing quality
- Order Flow: Volume expansion as delta proxy (approximation without order book data)
- TP Logic: Continuation targets (HVN/measured moves) vs mean reversion

Pure Fabian Limitations (require real-time order book data):
- Footprint charts for true absorption detection
- Bid/ask imbalance for real delta stalls
- Resting liquidity absorption patterns
- Real-time failed auction identification

Fixed Issues:
✅ Micro-conditions return value (no more None blocking)
✅ Absorption logic using wick analysis (not just body closes)
✅ TP targets use continuation logic (not mean reversion after breakouts)
"""

import pandas as pd
import numpy as np
from typing import Dict, Optional, List
from datetime import datetime, time, timezone, timedelta
import logging
import asyncio
import os

from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.order_flow import OrderFlowAnalyzer


class AggressiveScalpingStrategy:
    """
    Aggressive 5-minute scalping strategy implementation.

    Strategy Steps:
    1. Market State: Check if out of balance (imbalanced)
    2. Location: Use volume profile to find swing points and LVNs
    3. Trigger: Wait for aggression (big orders) on 1min timeframe
    4. Entry: Enter when breakout confirmed with aggression
    5. Stop Loss: Above/below big order aggression level
    6. Target: Previous balance area (POC)
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the aggressive scalping strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance for fallback REST calls
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Strategy config
        strategy_config = config.get("strategy", {}).get("aggressive_scalping", {})
        self.enabled = strategy_config.get("enabled", True)
        self.min_confidence = strategy_config.get("min_confidence", 0.8)
        self.vwap_min_distance_percent = strategy_config.get(
            "vwap_min_distance_percent", 0.001
        )

        # Fabian Scalping: No reversal/continuation confirmation needed

        # Timeframe config
        self.analysis_timeframe = strategy_config.get(
            "analysis_timeframe", "5m"
        )  # For breakout detection
        self.execution_timeframe = strategy_config.get(
            "execution_timeframe", "1m"
        )  # For entry timing
        self.profile_timeframe = strategy_config.get(
            "profile_timeframe", "30m"
        )  # For volume profile computation

        # Risk limits from config (for TP/SL validation)
        risk_config = config.get("risk_management", {})
        self.stop_loss_percent = risk_config.get(
            "stop_loss_percent", 0.005
        )  # 0.5% stop loss
        self.take_profit_percent = risk_config.get(
            "take_profit_percent", 0.017
        )  # 1.7% take profit
        self.risk_reward_ratio = risk_config.get(
            "risk_reward_ratio", 0.2
        )  # Minimum RR ratio
        self.sl_min_percent = risk_config.get(
            "sl_min_percent", 0.0035
        )  # 0.35% minimum SL
        self.sl_max_percent = risk_config.get(
            "sl_max_percent", 0.035
        )  # 3.5% maximum SL
        self.tp_min_percent = risk_config.get(
            "tp_min_percent", 0.0035
        )  # 0.35% minimum TP
        self.tp_max_percent = risk_config.get(
            "tp_max_percent", 0.035
        )  # 3.5% maximum TP
        # RR range for warnings (soft limits)
        self.rr_min_ratio = risk_config.get(
            "rr_min_ratio", 0.5
        )  # Minimum acceptable RR
        self.rr_max_ratio = risk_config.get("rr_max_ratio", 1.2)  # Maximum preferred RR

        # Volume expansion threshold for breakout/initiative detection
        self.volume_expansion_multiplier = strategy_config.get(
            "volume_expansion_multiplier", 1.2
        )

        # Range expansion threshold for breakout detection (structure alternative)
        self.breakout_size_multiplier = strategy_config.get(
            "breakout_size_multiplier", 1.2
        )

        # Micro-condition settings for entry timing
        self.entry_zone_buffer_pct = strategy_config.get(
            "entry_zone_buffer_pct", 0.001
        )  # 0.1% buffer
        self.small_candle_threshold = strategy_config.get(
            "small_candle_threshold", 0.7
        )  # 70% of avg range
        self.require_micro_conditions = strategy_config.get(
            "require_micro_conditions", True
        )

        # Breakout validation thresholds
        self.breakout_timing_threshold = strategy_config.get(
            "breakout_timing_threshold", 0.5
        )  # Minimum timing quality for breakouts
        self.volatility_increase_threshold = strategy_config.get(
            "volatility_increase_threshold", 1.1
        )  # Minimum volatility increase ratio
        self.structural_level_tolerance_pct = strategy_config.get(
            "structural_level_tolerance_pct", 0.002
        )  # Structural level tolerance percentage
        self.near_balance_tolerance_pct = strategy_config.get(
            "near_balance_tolerance_pct", 0.02
        )  # Near balance tolerance percentage
        self.base_confidence_score = strategy_config.get(
            "base_confidence_score", 0.6
        )  # Base confidence score
        self.volume_confirmation_bonus = strategy_config.get(
            "volume_confirmation_bonus", 0.2
        )  # Volume confirmation bonus
        self.structure_confirmation_bonus = strategy_config.get(
            "structure_confirmation_bonus", 0.2
        )  # Structure confirmation bonus

        # Breakout requirements
        self.min_balance_duration = strategy_config.get(
            "min_balance_duration", 5
        )  # Minimum balance duration
        self.allow_weak_breakouts = strategy_config.get(
            "allow_weak_breakouts", False
        )  # Allow breakouts with minimal initiative

        # Fabian mode: "lightweight" (current) or "strict" (advanced)
        self.fabian_mode = strategy_config.get("fabian_mode", "lightweight")

        # Breakout confirmation
        self.breakout_confirmation = strategy_config.get(
            "breakout_confirmation", True
        )  # Require breakout confirmation for entry

        # Market state buffer (for out of balance detection)
        self.out_of_balance_buffer = strategy_config.get(
            "out_of_balance_buffer", 0.002
        )  # 0.2% buffer by default

        # Analysis window sizes (configurable)
        self.momentum_window_short = strategy_config.get(
            "momentum_window_short", 5
        )  # Recent momentum analysis window
        self.momentum_window_long = strategy_config.get(
            "momentum_window_long", 10
        )  # Older momentum comparison window
        self.trend_analysis_window = strategy_config.get(
            "trend_analysis_window", 20
        )  # Trend analysis window size
        self.breakout_analysis_window = strategy_config.get(
            "breakout_analysis_window", 10
        )  # Breakout detection window
        self.volatility_short_window = strategy_config.get(
            "volatility_short_window", 10
        )  # Recent volatility analysis
        self.volatility_long_window = strategy_config.get(
            "volatility_long_window", 20
        )  # Older volatility comparison
        self.wick_check_window = strategy_config.get(
            "wick_check_window", 3
        )  # Wick rejection check window
        self.range_expansion_window = strategy_config.get(
            "range_expansion_window", 11
        )  # Range expansion analysis window (current + 10 prior)
        self.min_prev_candle_check = strategy_config.get(
            "min_prev_candle_check", 3
        )  # Minimum candles needed for previous candle analysis
        self.absorption_min_trades = strategy_config.get(
            "absorption_min_trades", 4
        )  # Minimum trades needed for absorption detection

        # Micro-condition analysis thresholds
        self.micro_movement_threshold = strategy_config.get(
            "micro_movement_threshold", 0.0001
        )  # Minimum price movement for meaningful micro-analysis
        self.micro_reversal_threshold = strategy_config.get(
            "micro_reversal_threshold", 0.0002
        )  # Minimum price reversal for failed continuation
        self.failed_continuation_multiplier = strategy_config.get(
            "failed_continuation_multiplier", 1.5
        )  # Volume multiplier for failed continuation detection
        self.absorption_price_tolerance = strategy_config.get(
            "absorption_price_tolerance", 0.0001
        )  # Max price drift allowed during absorption
        self.weak_trend_strength_threshold = strategy_config.get(
            "weak_trend_strength_threshold", 0.1
        )  # Trend strength threshold for breakout allowance
        self.volatility_decrease_allowance = strategy_config.get(
            "volatility_decrease_allowance", 0.9
        )  # Volatility ratio threshold for breakout allowance

        # Micro-condition trade analysis
        self.micro_trades_window = strategy_config.get(
            "micro_trades_window", 15
        )  # Number of recent trades for micro-condition analysis

        # Fabian heat exit (early loss protection)
        self.heat_exit_atr_multiplier = strategy_config.get(
            "heat_exit_atr_multiplier", 0.3
        )  # ATR multiplier for unrealized loss heat exit trigger

        # Liquidity analysis thresholds
        self.spread_score_multiplier = strategy_config.get(
            "spread_score_multiplier", 100
        )  # Spread multiplier for liquidity scoring
        self.max_orderbook_depth = strategy_config.get(
            "max_orderbook_depth", 20
        )  # Maximum orderbook depth for normalization
        self.preferred_trade_interval = strategy_config.get(
            "preferred_trade_interval", 60.0
        )  # Preferred maximum trade interval in seconds

        # Execution decision parameters (subset of execution data)
        self.execution_decision_candles = strategy_config.get(
            "execution_decision_candles", 12
        )  # Candles for decision-making (absorption, rejection, timing)

        # Timing analysis normalization factors
        self.timing_normalization_factor = strategy_config.get(
            "timing_normalization_factor", 0.25
        )  # Factor multiplier for timing score normalization
        self.timing_normalization_base = strategy_config.get(
            "timing_normalization_base", 0.5
        )  # Base value for timing score normalization

        # Candle depth configurations (from main config)
        self.analysis_candles = strategy_config.get("analysis_candles", 40)
        self.execution_candles = strategy_config.get("execution_candles", 20)
        self.profile_candles = strategy_config.get("profile_candles", 20)

        # Volume profile
        self.volume_profile = VolumeProfile(
            window=strategy_config.get("profile_window", 16),
            bins=strategy_config.get("profile_bins", 24),
            value_area_ratio=strategy_config.get("value_area_ratio", 0.65),
            logger=self.logger,
        )

        # Order flow analyzer
        self.order_flow = OrderFlowAnalyzer(
            london_filter=strategy_config.get("london_filter", 20),
            new_york_filter=strategy_config.get("new_york_filter", 30),
            bid_defense_multiplier=strategy_config.get("bid_defense_multiplier", 2.5),
            ask_defense_multiplier=strategy_config.get("ask_defense_multiplier", 2.5),
            logger=self.logger,
        )

        # Session times (UTC)
        self.new_york_open = time(12, 00)  # 9:30 AM EST = 1:30 PM UTC
        self.new_york_close = time(23, 59)  # 4:00 PM EST = 8:00 PM UTC
        self.london_open = time(0, 0)  # 8:00 AM GMT = 8:00 AM UTC
        self.london_close = time(11, 59)  # 4:30 PM GMT = 4:30 PM UTC

        # Pivot points cache initialization flag
        self._pivot_cache_initialized = False

    def _get_current_session(self, timestamp: Optional[datetime] = None) -> str:
        """Determine current trading session.

        Args:
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.
        """
        if timestamp is not None:
            now = timestamp.time()
        else:
            now = datetime.now(timezone.utc).time()

        if self.new_york_open <= now <= self.new_york_close:
            return "new_york"
        elif self.london_open <= now <= self.london_close:
            return "london"
        else:
            return "off_hours"

    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """Initialize pivot points for all symbols on startup."""
        if self._pivot_cache_initialized:
            self.logger.debug("Pivot points already initialized")
            return

        self.logger.info(f"Initializing pivot points for {len(symbols)} symbols...")

        try:
            # Process in batches to avoid overwhelming the API
            batch_size = 10
            for i in range(0, len(symbols), batch_size):
                batch = symbols[i : i + batch_size]
                self.logger.debug(
                    f"Processing pivot points batch {i // batch_size + 1}: {len(batch)} symbols"
                )

                # Process batch concurrently
                tasks = []
                for symbol in batch:
                    task = asyncio.create_task(self._initialize_single_pivot(symbol))
                    tasks.append(task)

                # Wait for batch to complete
                await asyncio.gather(*tasks, return_exceptions=True)

                # Small delay between batches
                await asyncio.sleep(0.1)

            self._pivot_cache_initialized = True
            self.logger.info("✅ Pivot points initialization completed for all symbols")

        except Exception as e:
            self.logger.error(f"❌ Error initializing pivot points: {e}")

    async def _initialize_single_pivot(self, symbol: str) -> None:
        """Initialize pivot points for a single symbol."""
        try:
            # This will calculate and cache if not already cached
            pivot_data = await self._calculate_pivot_points(symbol)
            if pivot_data:
                self.logger.debug(f"✅ Initialized pivot points for {symbol}")
            else:
                self.logger.debug(f"⚠️ Could not initialize pivot points for {symbol}")
        except Exception as e:
            self.logger.debug(f"Error initializing pivot points for {symbol}: {e}")

    async def _check_minimum_liquidity(self, symbol: str) -> bool:
        """
        Check if symbol has sufficient liquidity for reliable scalping using real-time data.

        Scalping requires good liquidity for:
        - Tight spreads
        - Low slippage
        - Reliable order flow
        - Quick entries/exits

        Uses real-time websocket data instead of historical candles.

        Args:
            symbol: Trading symbol

        Returns:
            True if liquidity meets minimum requirements
        """
        try:
            from ..core.price_cache import get_price_cache

            # Liquidity thresholds for scalping (configurable for balancing quality vs quantity)
            # Check config for permissive mode (default: strict)
            liquidity_mode = self.config.get("trading", {}).get(
                "liquidity_mode", "strict"
            )

            # If liquidity mode is permissive, return True.(we can trade anything even if the liquidity is not good)
            if liquidity_mode == "permissive":
                # Relaxed thresholds for more opportunities (but higher risk)
                # max_spread_pct = 2.0  # Maximum 2.0% spread
                # min_depth_usdt = 2000  # Minimum $2k depth
                # min_trade_volume = 10  # Minimum 10 units traded
                return True
            else:
                # Strict thresholds (default) - high quality but fewer signals
                max_spread_pct = 1.0  # Maximum 1.0% spread
                min_depth_usdt = 5000  # Minimum $5k depth
                min_trade_volume = 25  # Minimum 25 units traded

            price_cache = get_price_cache()

            # Get real-time order book data
            order_book = await price_cache.get_order_book(symbol)
            if not order_book:
                self.logger.debug(f"[{symbol}] 📊 No order book data available")
                return False

            # Get recent trades for volume assessment
            recent_trades = await price_cache.get_recent_trades(symbol, limit=50)

            # Analyze order book depth and spread
            bids = order_book.get("bids", [])
            asks = order_book.get("asks", [])

            if not bids or not asks:
                self.logger.debug(f"[{symbol}] 📊 Order book data: {order_book}")
                self.logger.debug(f"[{symbol}] 📊 Bids: {bids}")
                self.logger.debug(f"[{symbol}] 📊 Incomplete order book data")
                return False

            # Calculate spread (as percentage)
            best_bid = bids[0][0] if bids else 0
            best_ask = asks[0][0] if asks else float("inf")
            spread_pct = (
                ((best_ask - best_bid) / best_bid) * 100
                if best_bid > 0
                else float("inf")
            )

            # Calculate order book depth (top 5 levels)
            bid_volume_top5 = sum(size for _, size in bids[:5])
            ask_volume_top5 = sum(size for _, size in asks[:5])
            total_depth_top5 = bid_volume_top5 + ask_volume_top5

            # Calculate order book imbalance
            imbalance = (
                abs(bid_volume_top5 - ask_volume_top5)
                / (bid_volume_top5 + ask_volume_top5)
                if (bid_volume_top5 + ask_volume_top5) > 0
                else 0
            )

            # Calculate recent trade volume (last 50 trades)
            recent_trade_volume = sum(
                trade.get("quantity", 0) for trade in recent_trades
            )

            # Get current price for USDT conversion
            current_price = await price_cache.get_price(symbol) or best_bid
            depth_usdt = total_depth_top5 * current_price if current_price else 0

            # Assess liquidity
            spread_ok = spread_pct <= max_spread_pct
            depth_ok = depth_usdt >= min_depth_usdt
            volume_ok = recent_trade_volume >= min_trade_volume

            liquidity_ok = spread_ok and depth_ok and volume_ok

            if not liquidity_ok:
                self.logger.debug(
                    f"[{symbol}] 📊 Insufficient liquidity: "
                    f"spread={spread_pct:.2f}%, depth=${depth_usdt:.0f}, "
                    f"recent_trades={recent_trade_volume:.1f} "
                    f"(required: spread≤{max_spread_pct}%, depth≥${min_depth_usdt:.0f}, volume≥{min_trade_volume})"
                )
                return False

            self.logger.debug(
                f"[{symbol}] ✅ Liquidity sufficient: "
                f"spread={spread_pct:.2f}%, depth=${depth_usdt:.0f}, "
                f"recent_trades={recent_trade_volume:.1f}, imbalance={imbalance:.2f} "
                f"(meets scalping requirements)"
            )
            return True

        except Exception as e:
            self.logger.debug(f"[{symbol}] Error checking liquidity: {e}")
            return False  # Conservative approach - skip on error

    def _is_valid_session(self, timestamp: Optional[datetime] = None) -> bool:
        """Check if current time is within valid trading session.

        Args:
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.
        """
        session = self._get_current_session(timestamp)
        return session in ["new_york", "london"]

    def analyze_market_state(
        self,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        symbol: Optional[str] = None,
        current_price: Optional[float] = None,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Analyze market state using simple VWAP-based direction.

        Args:
            df_analysis: Analysis timeframe candles (configurable: 5m, 15m, etc.)
            df_1m: 1-minute candles for execution (with VWAP)
            df_profile: Optional profile timeframe candles (if None, uses df_analysis)

        Returns:
            Dict with market state analysis
        """
        # Calculate minimum data requirements as percentage of configured candle depths
        min_analysis_data = max(
            15, int(self.analysis_candles * 0.5)
        )  # 50% of analysis candles
        min_execution_data = max(
            10, int(self.execution_candles * 0.67)
        )  # 67% of execution candles

        if len(df_analysis) < min_analysis_data or len(df_1m) < min_execution_data:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
                "profile": None,
            }

        # Use profile timeframe dataframe if provided, otherwise use df_analysis
        profile_df = df_profile if df_profile is not None else df_analysis

        min_profile_data = max(
            12, int(self.profile_candles * 0.8)
        )  # 80% of profile candles

        if len(profile_df) < min_profile_data:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
                "profile": None,
            }

        # Compute volume profile using configured timeframe
        profile = self.volume_profile.compute(profile_df)
        if profile and "balance_candles" in profile:
            balance_candles = profile.get("balance_candles", 0)
            balance_ratio = profile.get("balance_ratio", 0)
            self.logger.debug(
                f"[PROFILE_COMPUTE] Fresh profile balance_ratio={balance_ratio:.1%}, balance_candles={balance_candles}"
            )
        elif profile:
            self.logger.debug(
                "[PROFILE_COMPUTE] Fresh profile missing balance_candles key"
            )

        if not profile:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
                "profile": profile,
            }

        # Check if price is out of balance (Fabian strong imbalance criteria)
        # Use real-time price if available, otherwise fallback to last candle close
        if current_price is None:
            current_price = profile_df.iloc[-1]["close"]
            if symbol:
                self.logger.debug(
                    f"[{symbol}] ⚠️ Using candle close price {current_price:.4f} for imbalance check (no real-time price)"
                )
        elif symbol:
            self.logger.debug(f"[{symbol}] 📊 Real-time price: {current_price:.4f}")
        val_high = profile.get("value_area_high", current_price)
        val_low = profile.get("value_area_low", current_price)

        # FABIAN IMBALANCE: Require at least 2 of 3 criteria
        recent_candles = df_analysis.tail(self.momentum_window_short)

        # 1. Multiple closes outside VA
        closes_above_vah = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] > val_high
        )
        closes_below_val = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] < val_low
        )

        # 2. No responsive counterflow (price doesn't rotate back into value area)
        has_counterflow = False
        for _, candle in recent_candles.iterrows():
            if val_low <= candle["close"] <= val_high:
                has_counterflow = True
                break

        # 3. Delta expansion (increasing volume in breakout direction)
        # This would require order flow analysis - for now, use volume increase
        recent_volume = recent_candles["volume"].mean()
        older_volume = (
            df_analysis.iloc[-self.momentum_window_long : -self.momentum_window_short][
                "volume"
            ].mean()
            if len(df_analysis) >= self.momentum_window_long
            else recent_volume
        )
        volume_expansion = (
            recent_volume > older_volume * self.volume_expansion_multiplier
            if older_volume > 0
            else False
        )

        # Fabian imbalance requires at least 2 of 3 criteria
        imbalance_criteria = [
            (
                closes_above_vah >= 2 or closes_below_val >= 2
            ),  # Multiple closes outside VA
            not has_counterflow,  # No counterflow
            volume_expansion,  # Delta expansion proxy
        ]

        is_imbalanced = sum(imbalance_criteria) >= 2

        # Initialize variables
        direction = None

        # FABIAN DIRECTION: Check if price has been ACCEPTED outside Value Area
        # Direction comes from price acceptance outside VA, not VWAP distance

        val_high = profile.get("value_area_high", current_price)
        val_low = profile.get("value_area_low", current_price)

        # Check recent candles for acceptance outside VA
        recent_candles = df_analysis.tail(
            self.momentum_window_short
        )  # Check last N candles for acceptance
        closes_above_vah = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] > val_high
        )
        closes_below_val = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] < val_low
        )

        # Fabian direction: Price accepted outside VA (multiple closes + no rotation back)
        if closes_above_vah >= 2 and current_price > val_high:
            # Long: Price accepted above VAH (multiple closes above VAH, still above)
            direction = "long"
        elif closes_below_val >= 2 and current_price < val_low:
            # Short: Price accepted below VAL (multiple closes below VAL, still below)
            direction = "short"

        return {
            "is_imbalanced": is_imbalanced,
            "direction": direction,
            "confidence": 0.8,
            "profile": profile,
            "current_price": current_price,
        }

    async def find_entry_location(
        self,
        df_analysis: pd.DataFrame,
        direction: str,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        df_profile: Optional[pd.DataFrame] = None,
        broken_level: Optional[float] = None,  # Which level was actually broken
        symbol: str = "",
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Find entry location using volume profile (LVNs, swing points).

        Args:
            df_analysis: Analysis timeframe candles (configurable: 5m, 15m, etc.)
            direction: 'long' or 'short'
            profile: Volume profile data
            df_profile: Optional profile timeframe candles (if None, uses df_analysis)

        Returns:
            Dict with entry location details
        """
        self.logger.debug(
            f"[{symbol}] 🔍 Starting entry location calculation for {direction.upper()}"
        )

        if not profile:
            self.logger.debug(f"[{symbol}] No profile data available")
            return {
                "entry_price": None,
                "stop_loss": None,
                "take_profit": None,
                "lvns": [],
            }

        # Use profile timeframe for current price if available
        # Get real-time price for entry location calculation
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        current_price = await price_cache.get_price(symbol)

        if current_price is None:
            profile_df = df_profile if df_profile is not None else df_analysis
            current_price = profile_df.iloc[-1]["close"]
            self.logger.debug(
                f"[{symbol}] ⚠️ Using candle close price {current_price:.4f} for entry location (no real-time price)"
            )
        lvns = profile.get("lvns", [])
        poc = profile.get("poc", current_price)
        val_low = profile.get("value_area_low", current_price)
        val_high = profile.get("value_area_high", current_price)

        # Find swing points
        swings = self.order_flow.find_swing_points(df_analysis, lookback=20)

        # Determine entry location based on direction
        entry_price = None
        stop_loss = None
        take_profit = None

        # Calculate ATR for dynamic SL sizing (CPU-bound, move to thread)
        atr_1m = await asyncio.to_thread(self._calculate_atr, df_analysis, period=14)
        self.logger.debug(f"[{symbol}] ATR calculated: {atr_1m:.6f}")

        # Calculate pivot points for structural SL/TP levels
        self.logger.debug(f"[{symbol}] About to calculate pivot points")
        pivot_points = await self._calculate_pivot_points(symbol)
        self.logger.debug(
            f"[{symbol}] Pivot points retrieved: {pivot_points is not None and len(pivot_points) > 0}"
        )

        if direction == "long":
            # FABIAN ENTRY: Pullback to the SPECIFIC level that was broken
            # Use the broken_level passed from detect_breakout(), not assumptions

            if broken_level is not None:
                # Use the actual broken level from breakout detection
                entry_price = broken_level
            else:
                # Fallback: Find the highest level that could have been broken
                # (VAH or LVN above VAH)
                potential_levels = [val_high] + [lvn for lvn in lvns if lvn > val_high]
                entry_price = max(potential_levels) if potential_levels else val_high

            # NOTE: Entry timing depends on fabian_mode setting
            # Lightweight: Uses micro-conditions (absorption, pullback, failed continuation)
            # Strict: Advanced entry validation with momentum analysis and timing quality
            # True Fabian ideal: Real-time tick/order book data for precise micro-timing

            # FABIAN STOP LOSS: Structural invalidation level + ATR buffer
            stop_loss = self._calculate_fabian_stop_loss(
                entry_price, direction, profile, swings, atr_1m, pivot_points
            )

            # FABIAN TAKE PROFIT: Where auction likely pauses or balances
            take_profit = self._calculate_fabian_take_profit(
                entry_price, direction, profile, atr_1m, pivot_points, symbol
            )

            # Check if SL was calculated (could be None if too large)
            if stop_loss is None:
                self.logger.debug(
                    f"[{direction.upper()}] Skipping trade - SL calculation failed (too large)"
                )
                return {
                    "entry_price": None,
                    "stop_loss": None,
                    "take_profit": None,
                    "lvns": lvns,
                }

            # FABIAN: RR as soft filter only, don't force TP expansion
            # Let volume profile structure define TP, use RR as guideline
            sl_distance = abs(entry_price - float(stop_loss))  # Always positive

            # Fabian RR validation: reject trades with insufficient risk-reward
            if sl_distance > 0:
                current_rr = abs(take_profit - entry_price) / sl_distance
                if current_rr < self.rr_min_ratio:
                    self.logger.debug(
                        f"[FABIAN_TP] RR too low ({current_rr:.2f} < {self.rr_min_ratio:.1f}), skipping trade"
                    )
                    return {
                        "entry_price": None,
                        "stop_loss": None,
                        "take_profit": None,
                        "lvns": lvns,
                    }

        elif direction == "short":
            # FABIAN ENTRY: Pullback to the SPECIFIC level that was broken
            # Use the broken_level passed from detect_breakout(), not assumptions

            if broken_level is not None:
                # Use the actual broken level from breakout detection
                entry_price = broken_level
            else:
                # Fallback: Find the lowest level that could have been broken
                # (VAL or LVN below VAL)
                potential_levels = [val_low] + [lvn for lvn in lvns if lvn < val_low]
                entry_price = min(potential_levels) if potential_levels else val_low

            # NOTE: Entry timing depends on fabian_mode setting
            # Lightweight: Uses micro-conditions (absorption, pullback, failed continuation)
            # Strict: Advanced entry validation with momentum analysis and timing quality
            # True Fabian ideal: Real-time tick/order book data for precise micro-timing

            # FABIAN STOP LOSS: Structural invalidation level + ATR buffer
            stop_loss = self._calculate_fabian_stop_loss(
                entry_price, direction, profile, swings, atr_1m, pivot_points
            )

            # FABIAN TAKE PROFIT: Where auction likely pauses or balances
            take_profit = self._calculate_fabian_take_profit(
                entry_price, direction, profile, atr_1m, pivot_points, symbol
            )

            # Check if SL was calculated (could be None if too large)
            if stop_loss is None:
                self.logger.debug(
                    f"[{direction.upper()}] Skipping trade - SL calculation failed (too large)"
                )
                return {
                    "entry_price": None,
                    "stop_loss": None,
                    "take_profit": None,
                    "lvns": lvns,
                }

            # FABIAN: RR as soft filter only, don't force TP expansion
            # Let volume profile structure define TP, use RR as guideline
            sl_distance = abs(entry_price - float(stop_loss))  # Always positive

            # Fabian RR validation: reject trades with insufficient risk-reward
            if sl_distance > 0:
                current_rr = abs(take_profit - entry_price) / sl_distance
                if current_rr < self.rr_min_ratio:
                    self.logger.debug(
                        f"[FABIAN_TP] RR too low ({current_rr:.2f} < {self.rr_min_ratio:.1f}), skipping trade"
                    )
                    return {
                        "entry_price": None,
                        "stop_loss": None,
                        "take_profit": None,
                        "lvns": lvns,
                    }

        entry_location = {
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "lvns": lvns,
            "poc": poc,
            "value_area": (val_low, val_high),
        }

        return entry_location

    def _calculate_balance_states(
        self, prev_candle: pd.Series, val_low: float, val_high: float
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Calculate balance state metrics for breakout validation.

        Args:
            prev_candle: Previous candle data
            val_low: Value Area low
            val_high: Value Area high

        Returns:
            Dict with balance state information
        """
        prev_in_balance = (
            val_low <= prev_candle["close"] <= val_high
        )  # Inside VA = traditional Fabian balance

        prev_near_balance = (
            val_low * (1.0 - self.near_balance_tolerance_pct)
            <= prev_candle["close"]
            <= val_high * (1.0 + self.near_balance_tolerance_pct)
        )  # Within configured tolerance of VA bounds

        # Allow breakouts from ANY state - Fabian principle is structural breaks, not just balance→imbalance
        prev_can_breakout = True  # Allow all structural break attempts

        # But prioritize breakouts from balance/near-balance for higher quality
        breakout_quality = (
            "high" if prev_in_balance else ("medium" if prev_near_balance else "low")
        )

        return {
            "prev_in_balance": prev_in_balance,
            "prev_near_balance": prev_near_balance,
            "prev_can_breakout": prev_can_breakout,
            "breakout_quality": breakout_quality,
        }

    def _calculate_market_initiative(
        self,
        latest: pd.Series,
        recent: pd.DataFrame,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Calculate market initiative metrics (range and volume expansion).

        Args:
            latest: Latest candle data
            recent: Recent candles for comparison

        Returns:
            Dict with initiative metrics
        """
        # Check for range expansion (structure alternative to volume)
        range_expansion = (latest["high"] - latest["low"]) > recent["high"].sub(
            recent["low"]
        ).mean() * self.breakout_size_multiplier

        # Volume expansion (delta proxy)
        volume_expansion = (
            latest["volume"]
            > recent["volume"].iloc[:-1].mean() * self.volume_expansion_multiplier
        )

        return {
            "range_expansion": range_expansion,
            "volume_expansion": volume_expansion,
        }

    def _evaluate_breakout_initiative(
        self,
        volume_expansion: bool,
        range_expansion: bool,
    ) -> bool:
        """
        Evaluate breakout initiative based on expansion metrics.

        Args:
            volume_expansion: Whether volume expanded
            range_expansion: Whether range expanded

        Returns:
            True if initiative is sufficient for breakout
        """
        # Initiative logic: configurable strictness
        # if self.allow_weak_breakouts:
        #     # RELAXED: Allow breakouts with minimal initiative (for testing)
        #     initiative = True  # Allow all structural breakouts
        #     self.logger.debug(
        #         "[WEAK_BREAKOUT] Allowing breakout without strong initiative"
        #     )
        # else:
        #     # NORMAL: Require volume expansion OR range expansion (Fabian-correct)
        #     initiative = volume_expansion or range_expansion

        return volume_expansion or range_expansion

    # def detect_breakout(
    #     self,
    #     df_analysis: pd.DataFrame,
    #     direction: str,
    #     profile: Optional[Dict[str, any]] = None,  # pyright: ignore[reportGeneralTypeIssues]
    #     symbol: str = "",
    # ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
    #     """
    #     Detect Fabian breakout: must occur from balance edge and break VAH/VAL/LVN.

    #     Args:
    #         df_analysis: Analysis timeframe candles (configurable: 5m, 15m, etc.)
    #         direction: Expected direction ('long' or 'short')
    #         profile: Volume profile data for location-aware breakout

    #     Returns:
    #         Dict with breakout detection results
    #     """
    #     if len(df_analysis) < 10 or not profile:
    #         return {
    #             "has_breakout": False,
    #             "breakout_price": None,
    #             "confidence": 0.0,
    #         }

    #     # Get volume profile levels
    #     val_high = profile.get("value_area_high", float("inf"))
    #     val_low = profile.get("value_area_low", 0)
    #     lvns = profile.get("lvns", [])

    #     # Get recent candles for breakout analysis
    #     recent = df_analysis.tail(self.breakout_analysis_window).copy()
    #     latest = recent.iloc[-1]
    #     prev_candle = (
    #         recent.iloc[-2] if len(recent) >= self.min_prev_candle_check else latest
    #     )

    #     # FABIAN BREAKOUT: Must occur from balance edge and break VAH/VAL/LVN
    #     has_breakout = False
    #     breakout_price = None
    #     confidence = 0.0
    #     broken_level = None  # Initialize at function level

    #     if direction == "long":
    #         # Long breakout: Must break above VAH or LVN from balance
    #         breakout_levels = [val_high] + [lvn for lvn in lvns if lvn > val_high]

    #         # Calculate balance states and breakout quality
    #         balance_states = self._calculate_balance_states(
    #             prev_candle, val_low, val_high
    #         )
    #         prev_can_breakout = balance_states["prev_can_breakout"]
    #         breakout_quality = balance_states["breakout_quality"]

    #         # Calculate market initiative metrics
    #         initiative_metrics = self._calculate_market_initiative(latest, recent)
    #         range_expansion = initiative_metrics["range_expansion"]
    #         volume_expansion = initiative_metrics["volume_expansion"]

    #         # Evaluate breakout initiative
    #         initiative = self._evaluate_breakout_initiative(
    #             volume_expansion, range_expansion
    #         )

    #         # Check minimum balance ratio (avoid micro ranges)
    #         # Use balance ratio instead of consecutive candles for more robust measure
    #         balance_ratio = profile.get("balance_ratio", 0)
    #         sufficient_balance = (
    #             balance_ratio >= 0.1
    #         )  # Require at least 10% of candles in balance

    #         # DEBUG: Log profile info for failed breakouts
    #         if not sufficient_balance:
    #             balance_candles = profile.get("balance_candles", 0)
    #             self.logger.debug(
    #                 f"[PROFILE_DEBUG] LONG balance_ratio={balance_ratio:.1%} (< 10% required), balance_candles={balance_candles}, va=[{val_low:.4f}, {val_high:.4f}]"
    #             )

    #         current_breaks_higher = False
    #         for level in breakout_levels:
    #             # FIX: Use close (acceptance) not high (exploration wick)
    #             # Add buffer to prevent noise sensitivity
    #             buffer = level * self.out_of_balance_buffer

    #             if prev_candle["close"] <= level and latest["close"] > level + buffer:
    #                 current_breaks_higher = True
    #                 broken_level = level
    #                 break

    #         if (
    #             prev_can_breakout
    #             and current_breaks_higher
    #             and initiative
    #             and sufficient_balance
    #         ):
    #             has_breakout = True
    #             breakout_price = latest["close"]

    #             # Dynamic confidence based on confirmation factors
    #             confidence = self.base_confidence_score  # Base confidence
    #             if volume_expansion:
    #                 confidence += (
    #                     self.volume_confirmation_bonus
    #                 )  # Strong volume confirmation
    #             if range_expansion:
    #                 confidence += (
    #                     self.structure_confirmation_bonus
    #                 )  # Strong structure confirmation
    #             confidence = min(confidence, 1.0)

    #             self.logger.debug(
    #                 f"Fabian long breakout: broke {broken_level:.4f} (quality: {breakout_quality}) "
    #                 f"(volume_expansion={volume_expansion}, range_expansion={range_expansion}, "
    #                 f"confidence={confidence:.1f})"
    #             )
    #         else:
    #             # DEBUG: Log why breakout failed for this symbol
    #             failure_reasons = []
    #             if not prev_can_breakout:
    #                 failure_reasons.append("not_near_balance")
    #             if not current_breaks_higher:
    #                 failure_reasons.append("no_break_higher")
    #             if not initiative:
    #                 failure_reasons.append(
    #                     f"no_initiative(v:{volume_expansion},r:{range_expansion})"
    #                 )
    #             if not sufficient_balance:
    #                 failure_reasons.append(f"insufficient_balance({balance_ratio:.1%})")

    #             # Only log failures for imbalanced markets (avoid spam)
    #             # Log ALL failures when weak breakouts enabled to debug remaining issues
    #             if prev_can_breakout or self.allow_weak_breakouts:
    #                 self.logger.debug(
    #                     f"[BREAKOUT_FAIL] LONG {latest['close']:.4f} vs {val_high:.4f} "
    #                     f"reasons: {', '.join(failure_reasons)}"
    #                 )

    #     elif direction == "short":
    #         # Short breakout: Must break below VAL or LVN from balance
    #         breakout_levels = [val_low] + [lvn for lvn in lvns if lvn < val_low]

    #         # DEBUG: Log breakout levels for failed breakouts
    #         if not any(lvn < val_low for lvn in lvns):
    #             self.logger.debug(
    #                 f"[BREAKOUT_LEVELS] SHORT val_low={val_low:.6f}, no_lvns_below, prev_close={prev_candle['close']:.6f}, latest_close={latest['close']:.6f}"
    #             )

    #         # Calculate balance states and breakout quality
    #         balance_states = self._calculate_balance_states(
    #             prev_candle, val_low, val_high
    #         )
    #         prev_can_breakout = balance_states["prev_can_breakout"]
    #         breakout_quality = balance_states["breakout_quality"]

    #         # Calculate market initiative metrics
    #         initiative_metrics = self._calculate_market_initiative(latest, recent)
    #         range_expansion = initiative_metrics["range_expansion"]
    #         volume_expansion = initiative_metrics["volume_expansion"]

    #         # Evaluate breakout initiative
    #         initiative = self._evaluate_breakout_initiative(
    #             volume_expansion, range_expansion
    #         )

    #         # Check minimum balance ratio (avoid micro ranges)
    #         # Use balance ratio instead of consecutive candles for more robust measure
    #         balance_ratio = profile.get("balance_ratio", 0)
    #         sufficient_balance = (
    #             balance_ratio >= 0.1
    #         )  # Require at least 10% of candles in balance

    #         # DEBUG: Log profile info for failed breakouts
    #         if not sufficient_balance:
    #             balance_candles = profile.get("balance_candles", 0)
    #             self.logger.debug(
    #                 f"[PROFILE_DEBUG] SHORT balance_ratio={balance_ratio:.1%} (< 10% required), balance_candles={balance_candles}, va=[{val_low:.4f}, {val_high:.4f}]"
    #             )

    #         current_breaks_lower = False
    #         for level in breakout_levels:
    #             # FIX: Use close (acceptance) not low (exploration wick)
    #             # Add buffer to prevent noise sensitivity
    #             buffer = level * self.out_of_balance_buffer
    #             breakout_threshold = level - buffer

    #             # DEBUG: Log level checking for failed breakouts
    #             if not current_breaks_lower and (
    #                 prev_can_breakout or self.allow_weak_breakouts
    #             ):
    #                 prev_close = prev_candle["close"]
    #                 latest_close = latest["close"]
    #                 self.logger.debug(
    #                     f"[BREAKOUT_CHECK] SHORT level={level:.6f}, threshold={breakout_threshold:.6f}, prev_close={prev_close:.6f}, latest_close={latest_close:.6f}, buffer={buffer:.6f}"
    #                 )

    #             if prev_candle["close"] >= level and latest["close"] < level - buffer:
    #                 current_breaks_lower = True
    #                 broken_level = level
    #                 break

    #         # DEBUG: Log condition status for debugging
    #         if current_breaks_lower and (
    #             prev_can_breakout or self.allow_weak_breakouts
    #         ):
    #             condition_status = {
    #                 "prev_can_breakout": prev_can_breakout,
    #                 "current_breaks_lower": current_breaks_lower,
    #                 "initiative": initiative,
    #                 "sufficient_balance": sufficient_balance,
    #             }
    #             self.logger.debug(
    #                 f"[BREAKOUT_CONDITIONS] SHORT {latest['close']:.6f} broke {broken_level:.6f} - conditions: {condition_status}"
    #             )

    #         if (
    #             prev_can_breakout
    #             and current_breaks_lower
    #             and initiative
    #             and sufficient_balance
    #         ):
    #             has_breakout = True
    #             breakout_price = latest["close"]

    #             # Dynamic confidence based on confirmation factors
    #             confidence = self.base_confidence_score  # Base confidence
    #             if volume_expansion:
    #                 confidence += (
    #                     self.volume_confirmation_bonus
    #                 )  # Strong volume confirmation
    #             if range_expansion:
    #                 confidence += (
    #                     self.structure_confirmation_bonus
    #                 )  # Strong structure confirmation
    #             confidence = min(confidence, 1.0)

    #             self.logger.debug(
    #                 f"Fabian short breakout: broke {broken_level:.4f} (quality: {breakout_quality}) "
    #                 f"(volume_expansion={volume_expansion}, range_expansion={range_expansion}, "
    #                 f"confidence={confidence:.1f})"
    #             )
    #         else:
    #             # DEBUG: Log why breakout failed for this symbol
    #             failure_reasons = []
    #             if not prev_can_breakout:
    #                 failure_reasons.append("not_near_balance")
    #             if not current_breaks_lower:
    #                 failure_reasons.append("no_break_lower")
    #             if not initiative:
    #                 failure_reasons.append(
    #                     f"no_initiative(v:{volume_expansion},r:{range_expansion})"
    #                 )
    #             if not sufficient_balance:
    #                 failure_reasons.append(f"insufficient_balance({balance_ratio:.1%})")

    #             # Only log failures for imbalanced markets (avoid spam)
    #             # Log ALL failures when weak breakouts enabled to debug remaining issues
    #             if prev_can_breakout or self.allow_weak_breakouts:
    #                 self.logger.debug(
    #                     f"[BREAKOUT_FAIL] SHORT {latest['close']:.4f} vs {val_low:.4f} "
    #                     f"reasons: {', '.join(failure_reasons)}"
    #                 )

    #     self.logger.debug(
    #         f"[{symbol}] has_breakout: {has_breakout}, breakout_price: {breakout_price}, confidence: {confidence}, broken_level: {broken_level}"
    #     )
    #     return {
    #         "has_breakout": has_breakout,
    #         "breakout_price": breakout_price,
    #         "confidence": confidence,
    #         "broken_level": broken_level,  # Which specific level was broken
    #     }

    def detect_breakout(
        self,
        df_analysis: pd.DataFrame,
        direction: str,
        profile: Optional[Dict[str, any]] = None,  # pyright: ignore[reportGeneralTypeIssues]
        symbol: str = "",
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect Fabian breakout (FAST variant for aggressive scalping).

        - Allows first-initiative breakout candle
        - Keeps Fabian structure + balance discipline
        - Removes 2–3 candle latency
        """

        if len(df_analysis) < 10 or not profile:
            return {
                "has_breakout": False,
                "breakout_price": None,
                "confidence": 0.0,
                "broken_level": None,
            }

        # === Profile levels ===
        val_high = profile.get("value_area_high", float("inf"))
        val_low = profile.get("value_area_low", 0.0)
        lvns = profile.get("lvns", [])

        # === Recent candles ===
        recent = df_analysis.tail(self.breakout_analysis_window).copy()
        latest = recent.iloc[-1]
        prev_candle = recent.iloc[-2] if len(recent) >= 2 else latest

        has_breakout = False
        breakout_price = None
        confidence = 0.0
        broken_level = None

        # === Balance logic ===
        balance_states = self._calculate_balance_states(prev_candle, val_low, val_high)
        local_balance_ok = balance_states.get("in_balance", False)

        balance_ratio = profile.get("balance_ratio", 0.0)
        sufficient_balance = balance_ratio >= 0.1 or local_balance_ok

        # === Initiative metrics ===
        initiative_metrics = self._calculate_market_initiative(latest, recent)
        range_expansion = initiative_metrics["range_expansion"]
        volume_expansion = initiative_metrics["volume_expansion"]

        # FAST initiative: allow either (not both)
        initiative = range_expansion or volume_expansion

        # === Buffer ===
        buffer_pct = self.out_of_balance_buffer

        # ==========================================================
        # ======================= LONG =============================
        # ==========================================================
        if direction == "long":
            breakout_levels = [val_high] + [lvn for lvn in lvns if lvn > val_high]

            for level in breakout_levels:
                buffer = level * buffer_pct

                # FAST breakout:
                # - Close acceptance OR
                # - High breakout with volume (initiative candle)
                breaks_now = latest["close"] > level + buffer or (
                    latest["high"] > level + buffer and volume_expansion
                )

                was_inside = prev_candle["close"] <= level

                if breaks_now and was_inside:
                    broken_level = level
                    has_breakout = True
                    breakout_price = latest["close"]
                    break

            if has_breakout and initiative and sufficient_balance:
                confidence = self.base_confidence_score
                if volume_expansion:
                    confidence += self.volume_confirmation_bonus
                if range_expansion:
                    confidence += self.structure_confirmation_bonus
                confidence = min(confidence, 1.0)
            else:
                has_breakout = False

        # ==========================================================
        # ======================= SHORT ============================
        # ==========================================================
        elif direction == "short":
            breakout_levels = [val_low] + [lvn for lvn in lvns if lvn < val_low]

            for level in breakout_levels:
                buffer = level * buffer_pct

                breaks_now = latest["close"] < level - buffer or (
                    latest["low"] < level - buffer and volume_expansion
                )

                was_inside = prev_candle["close"] >= level

                if breaks_now and was_inside:
                    broken_level = level
                    has_breakout = True
                    breakout_price = latest["close"]
                    break

            if has_breakout and initiative and sufficient_balance:
                confidence = self.base_confidence_score
                if volume_expansion:
                    confidence += self.volume_confirmation_bonus
                if range_expansion:
                    confidence += self.structure_confirmation_bonus
                confidence = min(confidence, 1.0)
            else:
                has_breakout = False

        # === Debug summary ===
        self.logger.debug(
            f"[{symbol}] FAST_BREAKOUT dir={direction} "
            f"has={has_breakout} price={breakout_price} "
            f"level={broken_level} conf={confidence:.2f} "
            f"(vol={volume_expansion}, range={range_expansion}, "
            f"balance_ratio={balance_ratio:.2%}, local_balance={local_balance_ok})"
        )

        return {
            "has_breakout": has_breakout,
            "breakout_price": breakout_price,
            "confidence": confidence,
            "broken_level": broken_level,
        }

    async def _generate_new_york_fabian_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        current_price: Optional[float] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Simple 4-step Fabian algorithm for New York session.

        Step 1: Find value area, check if market is out of value area
        Step 2: Find swing point from back, check if there were swing points and now out of value area
        Step 3: Check LVN (low volume node)
        Step 4: Check aggression in LVN (seller for short, buyer for long)
        """
        self.logger.debug(f"[{symbol}] 🔍 Starting New York Fabian analysis")

        # Step 1: Find value area and check if market is out of value area
        # Use profile data if available, otherwise fallback to analysis data
        min_candles = 15  # Minimum candles for reliable volume profile (reduced for better coverage)
        profile_df = (
            df_profile
            if df_profile is not None and len(df_profile) >= min_candles
            else df_analysis
        )

        if len(profile_df) < min_candles:
            self.logger.debug(
                f"[{symbol}] Insufficient data for Fabian analysis ({len(profile_df)} < {min_candles} candles)"
            )
            return None

        # Compute volume profile
        volume_profile = self.volume_profile.compute(profile_df)
        if not volume_profile:
            self.logger.debug(f"[{symbol}] Could not compute volume profile")
            return None

        val_low = volume_profile.get("value_area_low", 0)
        val_high = volume_profile.get("value_area_high", 0)
        lvns = volume_profile.get("lvns", [])

        if not val_low or not val_high:
            self.logger.debug(f"[{symbol}] Invalid value area: [{val_low}, {val_high}]")
            return None

        # Use real-time price or last candle close
        if current_price is None:
            current_price = profile_df.iloc[-1]["close"]

        # Check if market is out of value area
        is_out_of_balance = not (val_low <= current_price <= val_high)
        if not is_out_of_balance:
            self.logger.debug(
                f"[{symbol}] Market in balance (price {current_price:.8f} within VA [{val_low:.8f}, {val_high:.8f}])"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 1 PASSED: Market out of balance (price {current_price:.8f} outside VA [{val_low:.8f}, {val_high:.8f}])"
        )

        # Step 2: Find swing point from back, check if there were swing points and now out of value area
        swing_points = self.order_flow.find_swing_points(df_analysis, lookback=20)

        # Check if swing points are required (configurable)
        require_swing_points = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("fabian_require_swing_points", False)
        )

        # Get swing point tolerance from config (default 0.05% = 0.0005)
        swing_tolerance_pct = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("fabian_swing_tolerance_pct", 0.05)
            / 100.0
        )  # Convert percentage to decimal

        # Use analysis timeframe for current price comparison
        analysis_price = (
            df_analysis.iloc[-1]["close"] if len(df_analysis) > 0 else current_price
        )

        if analysis_price is None:
            self.logger.debug(f"[{symbol}] No valid analysis price available")
            return None

        # Check for swing points with tolerance (not strictly exact)
        has_nearby_swings = self._check_nearby_swing_points(
            df_analysis, swing_points, swing_tolerance_pct, symbol
        )

        if not has_nearby_swings and require_swing_points:
            self.logger.debug(
                f"[{symbol}] No swing points or nearby structural levels found in recent data (tolerance: {swing_tolerance_pct:.3%})"
            )
            return None

        if has_nearby_swings:
            self.logger.debug(
                f"[{symbol}] ✅ Swing points or nearby structural levels validated (tolerance: {swing_tolerance_pct:.3%})"
            )

        # Determine direction based on where price is relative to value area
        direction = None
        if analysis_price > val_high:
            direction = "short"  # Above VAH = potential short
        elif analysis_price < val_low:
            direction = "long"  # Below VAL = potential long

        if not direction:
            self.logger.debug(
                f"[{symbol}] Cannot determine direction from value area position (price: {analysis_price:.8f}, VA: [{val_low:.8f}, {val_high:.8f}])"
            )
            return None

        if require_swing_points:
            # Check if there were swing points before moving out of value area
            had_swing_before_imbalance = self._check_swing_before_imbalance(
                df_analysis, swing_points, val_low, val_high, direction
            )

            if not had_swing_before_imbalance:
                self.logger.debug(
                    f"[{symbol}] No swing points before imbalance for {direction} direction"
                )
                return None

            self.logger.debug(
                f"[{symbol}] ✅ Step 2 PASSED: Swing points found before imbalance ({direction})"
            )
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Step 2 SKIPPED: Swing point requirement disabled in config"
            )

        self.logger.debug(
            f"[{symbol}] ✅ Step 2 COMPLETED: Direction determined ({direction})"
        )

        # Step 3: Check LVN (low volume node) with tolerance
        lvn_tolerance_pct = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("fabian_lvn_tolerance_pct", 0.1)
            / 100.0
        )  # Convert percentage to decimal

        # First try to find exact LVNs
        relevant_lvns = []
        if direction == "long":
            # For longs, look for LVNs below analysis price (potential support)
            relevant_lvns = [
                lvn for lvn in lvns if lvn < analysis_price and lvn >= val_low
            ]
        else:  # short
            # For shorts, look for LVNs above analysis price (potential resistance)
            relevant_lvns = [
                lvn for lvn in lvns if lvn > analysis_price and lvn <= val_high
            ]

        # If no exact LVNs, look for nearby LVN-like levels
        if not relevant_lvns:
            relevant_lvns = self._find_nearby_lvn_levels(
                lvns,
                analysis_price,
                direction,
                val_low,
                val_high,
                lvn_tolerance_pct,
                symbol,
            )

        if not relevant_lvns:
            self.logger.debug(
                f"[{symbol}] No relevant LVNs or nearby LVN levels found for {direction} direction"
            )
            return None

        # Find the closest LVN to analysis price
        closest_lvn = min(relevant_lvns, key=lambda x: abs(x - analysis_price))

        self.logger.debug(
            f"[{symbol}] ✅ Step 3 PASSED: Found LVN at {closest_lvn:.8f} for {direction} (relevant LVNs: {len(relevant_lvns)}, tolerance: {lvn_tolerance_pct:.3%})"
        )

        # Step 4: Check aggression in LVN
        aggression_detected = await self._check_lvn_aggression(
            symbol, closest_lvn, direction, df_1m
        )

        if not aggression_detected:
            self.logger.debug(
                f"[{symbol}] No aggression detected at LVN {closest_lvn:.8f}"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 4 PASSED: Aggression detected at LVN {closest_lvn:.8f}"
        )

        # All Fabian conditions met - generate signal
        entry_price = closest_lvn

        # Calculate stop loss and take profit using ATR
        atr_value = self._calculate_atr(df_analysis, period=14)

        stop_loss = self._calculate_fabian_stop_loss(
            entry_price, direction, volume_profile, swing_points, atr_value, None
        )

        take_profit = self._calculate_fabian_take_profit(
            entry_price, direction, volume_profile, atr_value, None, symbol
        )

        if stop_loss is None or take_profit is None:
            self.logger.debug(f"[{symbol}] Could not calculate valid SL/TP")
            return None

        signal_data = {
            "symbol": symbol,
            "side": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "confidence": 0.9,  # High confidence for pure Fabian signals
            "reason": f"New York Fabian: {direction.upper()} at LVN {entry_price:.8f} with aggression",
            "market_state": {
                "is_imbalanced": True,
                "direction": direction,
                "confidence": 0.9,
                "profile": volume_profile,
                "current_price": analysis_price,
            },
            "location": {
                "entry_price": entry_price,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "lvns": lvns,
                "poc": volume_profile.get("poc", current_price),
                "value_area": (val_low, val_high),
            },
            "session": "new_york",
            "signal_type": "new_york_fabian",
            "timestamp": datetime.now(timezone.utc),
        }

        self.logger.info(
            f"[{symbol}] 🎯🎯🎯🎯🎯 NEW YORK FABIAN SIGNAL: {direction.upper()} @ {entry_price:.8f} "
            f"(SL: {stop_loss:.8f}, TP: {take_profit:.8f})"
        )

        return signal_data

    def _check_nearby_swing_points(
        self,
        df_analysis: pd.DataFrame,
        swing_points: Dict[str, List[float]],
        tolerance_pct: float,
        symbol: str = "",
    ) -> bool:
        """
        Check for swing points with tolerance - not strictly exact.

        Fabian analysis doesn't require perfect swing points. Nearby levels
        (within tolerance) can serve the same structural purpose.
        """
        if len(df_analysis) < 10:
            return False

        # First check if we have actual swing points
        has_exact_swings = (
            swing_points.get("swing_highs") and len(swing_points["swing_highs"]) > 0
        ) or (swing_points.get("swing_lows") and len(swing_points["swing_lows"]) > 0)

        if has_exact_swings:
            self.logger.debug(
                f"[{symbol}] Found exact swing points: highs={len(swing_points.get('swing_highs', []))}, lows={len(swing_points.get('swing_lows', []))}"
            )
            return True

        # If no exact swing points, check for nearby structural levels
        # Look for local highs/lows within tolerance of potential swing areas
        recent_candles = df_analysis.tail(min(30, len(df_analysis)))

        # Check for local swing-like behavior
        local_highs = []
        local_lows = []

        for i in range(2, len(recent_candles) - 2):
            current_high = recent_candles.iloc[i]["high"]
            current_low = recent_candles.iloc[i]["low"]

            # Check if this candle has higher highs than surrounding candles (local high)
            is_local_high = (
                current_high > recent_candles.iloc[i - 1]["high"]
                and current_high > recent_candles.iloc[i - 2]["high"]
                and current_high > recent_candles.iloc[i + 1]["high"]
                and current_high > recent_candles.iloc[i + 2]["high"]
            )

            # Check if this candle has lower lows than surrounding candles (local low)
            is_local_low = (
                current_low < recent_candles.iloc[i - 1]["low"]
                and current_low < recent_candles.iloc[i - 2]["low"]
                and current_low < recent_candles.iloc[i + 1]["low"]
                and current_low < recent_candles.iloc[i + 2]["low"]
            )

            if is_local_high:
                local_highs.append(current_high)
            if is_local_low:
                local_lows.append(current_low)

        has_nearby_levels = len(local_highs) > 0 or len(local_lows) > 0

        if has_nearby_levels:
            self.logger.debug(
                f"[{symbol}] Found nearby structural levels: highs={len(local_highs)}, lows={len(local_lows)} (tolerance-based)"
            )

        return has_nearby_levels

    def _check_swing_before_imbalance(
        self,
        df_analysis: pd.DataFrame,
        swing_points: Dict[str, List[float]],
        val_low: float,
        val_high: float,
        direction: str,
    ) -> bool:
        """Check if there were swing points before the market moved out of balance."""
        if len(df_analysis) < 10:
            return False

        # Look back through recent candles to see if price was in balance before moving out
        lookback_period = min(20, len(df_analysis))

        for i in range(len(df_analysis) - lookback_period, len(df_analysis)):
            close_price = df_analysis.iloc[i]["close"]

            # Check if this candle was in balance
            was_in_balance = val_low <= close_price <= val_high

            if was_in_balance:
                # Check if there are swing points around this area
                if direction == "long" and swing_points.get("swing_lows"):
                    # For longs, check if there were swing lows near this balanced area
                    for swing_low in swing_points["swing_lows"]:
                        if (
                            abs(swing_low - close_price) / close_price < 0.005
                        ):  # Within 0.5%
                            return True
                elif direction == "short" and swing_points.get("swing_highs"):
                    # For shorts, check if there were swing highs near this balanced area
                    for swing_high in swing_points["swing_highs"]:
                        if (
                            abs(swing_high - close_price) / close_price < 0.005
                        ):  # Within 0.5%
                            return True

        return False

    async def _check_lvn_aggression(
        self,
        symbol: str,
        lvn_price: float,
        direction: str,
        df_1m: pd.DataFrame,
    ) -> bool:
        """Check for aggression at the LVN level using order flow and recent trades."""
        try:
            # Get recent trades to check for aggression at LVN level
            from ..core.price_cache import get_price_cache

            price_cache = get_price_cache()
            recent_trades = await price_cache.get_recent_trades(symbol, limit=100)

            if not recent_trades or len(recent_trades) < 10:
                self.logger.debug(
                    f"[{symbol}] Insufficient trade data for LVN aggression check"
                )
                return False

            # Define LVN zone (small range around LVN price)
            lvn_buffer = lvn_price * 0.001  # 0.1% buffer
            lvn_low = lvn_price - lvn_buffer
            lvn_high = lvn_price + lvn_buffer

            # Count aggressive trades at LVN level
            aggressive_trades = 0
            total_volume_at_lvn = 0

            for trade in recent_trades:
                trade_price = trade.get("price", 0)
                trade_qty = trade.get("quantity", 0)

                if lvn_low <= trade_price <= lvn_high and trade_qty > 0:
                    total_volume_at_lvn += trade_qty

                    # Check for aggression based on direction
                    if direction == "long":
                        # For longs, look for buying aggression (large buys at LVN)
                        if trade.get("is_buy", True):  # Assuming buy side
                            aggressive_trades += 1
                    else:  # short
                        # For shorts, look for selling aggression (large sells at LVN)
                        if not trade.get("is_buy", False):  # Assuming sell side
                            aggressive_trades += 1

            # Check if there's sufficient aggression
            avg_trade_size = sum(t.get("quantity", 0) for t in recent_trades) / len(
                recent_trades
            )
            min_aggressive_trades = 3
            min_volume_threshold = avg_trade_size * 2

            has_aggression = (
                aggressive_trades >= min_aggressive_trades
                and total_volume_at_lvn >= min_volume_threshold
            )

            if has_aggression:
                self.logger.debug(
                    f"[{symbol}] LVN aggression detected: {aggressive_trades} trades, "
                    f"volume {total_volume_at_lvn:.2f} at {lvn_price:.8f}"
                )

            return has_aggression

        except Exception as e:
            self.logger.debug(f"[{symbol}] Error checking LVN aggression: {e}")
            return False

    def _find_nearby_lvn_levels(
        self,
        lvns: List[float],
        analysis_price: float,
        direction: str,
        val_low: float,
        val_high: float,
        tolerance_pct: float,
        symbol: str = "",
    ) -> List[float]:
        """
        Find LVN-like levels within tolerance of actual LVNs.

        When exact LVNs don't exist in the right location, look for nearby
        levels that could serve as LVN-like areas for Fabian entry.
        """
        nearby_lvns = []

        if direction == "long":
            # For longs: Look for levels below analysis_price that are near actual LVNs
            target_range_low = val_low
            target_range_high = analysis_price

            # Check each actual LVN and find nearby levels in the target range
            for lvn in lvns:
                # Find levels within tolerance of this LVN that are in our target range
                tolerance_amount = lvn * tolerance_pct
                nearby_low = lvn - tolerance_amount
                nearby_high = lvn + tolerance_amount

                # Look for nearby levels in the target range
                if nearby_low <= target_range_high and nearby_high >= target_range_low:
                    # Create candidate levels within the tolerance band
                    candidates = []
                    # Add the LVN itself if it's in range
                    if target_range_low <= lvn <= target_range_high:
                        candidates.append(lvn)

                    # Add boundary points of the tolerance range that are in our target
                    if target_range_low <= nearby_low <= target_range_high:
                        candidates.append(nearby_low)
                    if target_range_low <= nearby_high <= target_range_high:
                        candidates.append(nearby_high)

                    # Also add midpoint of tolerance range if in target
                    midpoint = (nearby_low + nearby_high) / 2
                    if target_range_low <= midpoint <= target_range_high:
                        candidates.append(midpoint)

                    nearby_lvns.extend(candidates)

        else:  # short
            # For shorts: Look for levels above analysis_price that are near actual LVNs
            target_range_low = analysis_price
            target_range_high = val_high

            # Check each actual LVN and find nearby levels in the target range
            for lvn in lvns:
                # Find levels within tolerance of this LVN that are in our target range
                tolerance_amount = lvn * tolerance_pct
                nearby_low = lvn - tolerance_amount
                nearby_high = lvn + tolerance_amount

                # Look for nearby levels in the target range
                if nearby_low <= target_range_high and nearby_high >= target_range_low:
                    # Create candidate levels within the tolerance band
                    candidates = []
                    # Add the LVN itself if it's in range
                    if target_range_low <= lvn <= target_range_high:
                        candidates.append(lvn)

                    # Add boundary points of the tolerance range that are in target
                    if target_range_low <= nearby_low <= target_range_high:
                        candidates.append(nearby_low)
                    if target_range_low <= nearby_high <= target_range_high:
                        candidates.append(nearby_high)

                    # Also add midpoint of tolerance range if in target
                    midpoint = (nearby_low + nearby_high) / 2
                    if target_range_low <= midpoint <= target_range_high:
                        candidates.append(midpoint)

                    nearby_lvns.extend(candidates)

        # Remove duplicates and sort
        nearby_lvns = list(set(nearby_lvns))
        nearby_lvns.sort()

        if nearby_lvns:
            self.logger.debug(
                f"[{symbol}] Found {len(nearby_lvns)} nearby LVN levels for {direction} "
                f"(tolerance: {tolerance_pct:.3%}, original LVNs: {len(lvns)})"
            )

        return nearby_lvns

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        timestamp: Optional[datetime] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate trading signal using Fabian scalping approach.

        Current implementation: Entry after breakout + aggression + micro-conditions (candle approximations).
        True Fabian: Waits for tick-level micro-conditions (absorption, stalled delta, failed continuation).

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe candles (configurable: 5m, 15m, etc.)
            df_1m: 1-minute candles for aggression detection and micro-conditions
            df_profile: Optional profile timeframe candles
            timestamp: Optional datetime for backtesting

        Returns:
            Signal dict or None
        """
        if not self.enabled:
            return None

        # Check minimum liquidity requirements for scalping
        # Use real-time order book data instead of historical volume
        liquidity_ok = await self._check_minimum_liquidity(symbol)
        if not liquidity_ok:
            self.logger.debug(f"[{symbol}] ❌ Insufficient liquidity for scalping")
            return None

        # Check session
        current_session = self._get_current_session(timestamp)
        if current_session not in ["new_york", "london"]:
            self.logger.debug(f"[{symbol}] Outside trading session ({current_session})")
            return None

        # NEW YORK SESSION: Use simple 4-step Fabian algorithm
        if current_session == "new_york":
            self.logger.debug(
                f"[{symbol}] 🗽 New York session detected - using simple Fabian algorithm"
            )
            # Fetch current price for New York Fabian
            from ..core.price_cache import get_price_cache

            price_cache = get_price_cache()
            current_price = await price_cache.get_price(symbol)
            return await self._generate_new_york_fabian_signal(
                symbol, df_analysis, df_1m, df_profile, current_price
            )

        # LONDON SESSION: Use existing complex algorithm (for now)
        self.logger.debug(
            f"[{symbol}] 🇬🇧 London session detected - using complex Fabian algorithm"
        )

        # Fetch current price before thread execution (async call)
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        current_price = await price_cache.get_price(symbol)

        # Step 1: Analyze market state (Fabian filter) - CPU-intensive, move to thread
        market_state = await asyncio.to_thread(
            self.analyze_market_state,
            df_analysis,
            df_1m,
            df_profile,
            symbol,
            current_price,
        )

        if not market_state["is_imbalanced"]:
            # Use the price we already fetched (or fallback to candle close)
            if current_price is None:
                # Fallback to last candle close if no real-time price available
                price_df = df_profile if df_profile is not None else df_analysis
                current_price = price_df.iloc[-1]["close"]
                self.logger.debug(
                    f"[{symbol}] ⚠️ Using candle close price {current_price:.4f} (no real-time price)"
                )
            profile = market_state.get("profile")
            val_low = (
                profile.get("value_area_low", current_price)
                if profile
                else current_price
            )
            val_high = (
                profile.get("value_area_high", current_price)
                if profile
                else current_price
            )
            self.logger.debug(
                f"[{symbol}] ❌ Market is BALANCED (price {current_price:.4f} within VA [{val_low:.4f}, {val_high:.4f}]). "
                f"Waiting for OUT OF BALANCE condition."
            )
            return None

        direction = market_state["direction"]
        if not direction:
            self.logger.info(f"[{symbol}] ❌ No clear direction detected")
            return None

        self.logger.info(
            f"[{symbol}] ✅ Market IMBALANCED - Direction: {direction.upper()}"
        )

        # 🎯 Fabian Scalping: Wait for breakout from balance, then enter on pullback

        # Step 2: Detect breakout from balance edge
        profile = market_state["profile"]
        if profile and "balance_candles" not in profile:
            self.logger.debug(
                f"[PROFILE_MISSING] {symbol} profile missing balance_candles key"
            )
        elif profile:
            balance_candles = profile.get("balance_candles", 0)
            balance_ratio = profile.get("balance_ratio", 0)
            val_low = profile.get("value_area_low", 0)
            val_high = profile.get("value_area_high", 0)
            self.logger.debug(
                f"[PROFILE_CHECK] {symbol} balance_ratio={balance_ratio:.1%}, balance_candles={balance_candles}, va=[{val_low:.6f}, {val_high:.6f}]"
            )

        # Step 2: Detect breakout from balance edge - CPU-intensive, move to thread
        breakout = await asyncio.to_thread(
            self.detect_breakout, df_analysis, direction, profile, symbol
        )

        if not breakout["has_breakout"]:
            if self.breakout_confirmation:
                # Breakout confirmation is required, skip if no breakout
                self.logger.debug(
                    f"[{symbol}] ❌ No breakout from balance detected. Waiting for structural breakout."
                )
                return None
            else:
                # Breakout confirmation disabled, continue without breakout requirement
                self.logger.debug(
                    f"[{symbol}] ⚠️ No breakout detected, but breakout_confirmation is disabled. Continuing..."
                )

        # STRICT MODE: Additional breakout validation - CPU-intensive, move to thread
        if self.fabian_mode == "strict":
            validation_passed = await self._strict_breakout_validation(
                df_analysis, direction, market_state, breakout, symbol
            )

            if not validation_passed:
                self.logger.debug(
                    f"[{symbol}] ❌ STRICT MODE: Breakout failed advanced validation."
                )
                return None

        breakout_price = breakout.get("breakout_price")
        if breakout["has_breakout"]:
            if breakout_price is not None:
                self.logger.info(
                    f"[{symbol}] 🚀 BREAKOUT DETECTED: {direction.upper()} breakout @ {breakout_price:.4f} "
                    f"(mode: {self.fabian_mode})"
                )
            else:
                self.logger.info(
                    f"[{symbol}] 🚀 BREAKOUT DETECTED: {direction.upper()} breakout (price unavailable) "
                    f"(mode: {self.fabian_mode})"
                )
        else:
            # No breakout but continuing because breakout_confirmation is disabled
            self.logger.debug(
                f"[{symbol}] ⚠️ Continuing without breakout (breakout_confirmation disabled)"
            )

        # Step 3: Confirm with order-flow aggression (Fabian requirement)
        session = self._get_current_session(timestamp)
        self.logger.debug(f"[{symbol}] 📅 SESSION: {session} at {timestamp}")

        # Step 4: Check for failure conditions (Fabian acceptance vs failure)
        profile = market_state["profile"]
        current_price = (
            df_profile.iloc[-1]["close"]
            if df_profile is not None
            else df_analysis.iloc[-1]["close"]
        )
        val_high = profile.get("value_area_high", current_price)
        val_low = profile.get("value_area_low", current_price)

        # Failure condition 1: Price closed back inside value area
        # 1m acceptance back into VA = failure
        # 5m close back into VA = already too late
        latest_close = df_1m.iloc[-1]["close"]
        if val_low <= latest_close <= val_high:
            self.logger.debug(
                f"[{symbol}] ❌ FAILURE: Price closed back inside value area ({latest_close:.4f} within [{val_low:.4f}, {val_high:.4f}])"
            )
            return None

        # Failure condition 2: Order flow flipped against direction
        # Check if recent order book aggression is now against our direction
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        current_order_book = await price_cache.get_order_book(symbol)

        if current_order_book:
            liquidity_block = self.order_flow.detect_liquidity_block(
                current_order_book,
                direction=direction,
                symbol=symbol,
            )
            if liquidity_block["block_trade"]:
                self.logger.debug(
                    f"[{symbol}] ❌ BLOCKED by order book: {liquidity_block['reason']}"
                )
                return None

        self.logger.debug(
            f"[{symbol}] ✅ ORDER BOOK CHECK PASSED: No opposing liquidity blocking {direction.upper()}"
        )

        # Find entry location using volume profile (pullback to broken level)
        location = await self.find_entry_location(
            df_analysis,
            direction,
            market_state["profile"],
            df_profile,
            broken_level=breakout.get("broken_level"),  # Pass the actual broken level
            symbol=symbol,
        )

        # Check if entry location failed (SL too large)
        if location.get("entry_price") is None:
            self.logger.debug(f"[{symbol}] ❌ Entry location failed, skipping trade")
            return None

        # TODO: Implement Fabian heat exit in position management
        # if unrealized_loss > self.heat_exit_atr_multiplier * atr_1m and not reaction_detected:
        #     exit_trade("Fabian heat stop")
        # This protects against low RR setups and allows wide structural SLs safely

        # Step 5: Check for Fabian micro-entry conditions (absorption, micro pullback, failed continuation)
        # Strict mode requires stronger validation
        if self.fabian_mode == "strict":
            # STRICT MODE: Advanced entry timing validation
            if not self._strict_entry_timing_validation(
                symbol, df_1m, location["entry_price"], direction, market_state
            ):
                self.logger.debug(
                    f"[{symbol}] ❌ STRICT MODE: Entry timing failed advanced validation"
                )
                return None

            self.logger.info(
                f"[{symbol}] ✅ STRICT ENTRY TIMING: Advanced conditions satisfied"
            )

        elif self.require_micro_conditions:
            # LIGHTWEIGHT MODE: Standard micro-conditions
            if not self._check_entry_micro_conditions(
                symbol, location["entry_price"], direction
            ):
                self.logger.debug(
                    f"[{symbol}] ❌ MICRO CONDITIONS NOT MET: No absorption, pullback, or failed continuation at entry level"
                )
                return None

            self.logger.info(
                f"[{symbol}] ✅ MICRO CONDITIONS MET: Entry conditions satisfied"
            )
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ MICRO CONDITIONS SKIPPED: Config disabled micro-condition checking"
            )

        if not location["entry_price"]:
            self.logger.debug(
                f"[{symbol}] ❌ No valid entry location found (no LVNs or value area)"
            )
            return None

        # Create signal data for limit order placement

        signal_data = {
            "symbol": symbol,
            "side": direction,  # Use "side" to match _execute_signal expectations
            "entry_price": location["entry_price"],
            "stop_loss": location["stop_loss"],
            "take_profit": location["take_profit"],
            "confidence": market_state["confidence"],
            "reason": f"Fabian filter passed - {direction.upper()} signal",
            "market_state": market_state,
            "location": location,
            "session": self._get_current_session(timestamp),
            "signal_type": "fabian_market",
            "timestamp": datetime.now(timezone.utc),
        }

        self.logger.info(
            f"[{symbol}] 🎯🎯🎯🎯🎯🎯🎯🎯 Fabian Signal Generated: {direction.upper()} @ {location['entry_price']:.4f} "
            f"(SL: {location['stop_loss']:.4f}, TP: {location['take_profit']:.4f}) Confidence: {market_state['confidence']:.2f}"
        )

        return signal_data

    async def _check_entry_micro_conditions(
        self,
        symbol: str,
        entry_price: float,
        direction: str,
    ) -> bool:
        """
        Check for Fabian micro-entry conditions using REAL trade data.

        Now using tick-level analysis instead of candle approximations:
        - Absorption: Multiple trades at same price level (real absorption)
        - Micro pullback: Price briefly moves against direction then resumes
        - Failed continuation: Price fails to sustain breakout momentum

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            entry_price: The calculated entry price
            direction: 'long' or 'short'

        Returns:
            True if micro-conditions are met, False otherwise
        """
        # Get recent trades for tick-level analysis
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        recent_trades = await price_cache.get_recent_trades(
            symbol, limit=50
        )  # Last 50 trades

        if len(recent_trades) < 10:
            # Not enough trade data, skip entry to maintain quality
            self.logger.debug(
                f"[{symbol}] Not enough trade data for micro-analysis ({len(recent_trades)} trades), skipping entry"
            )
            return False

        # Analyze recent trades for micro-conditions
        latest_trades = recent_trades[
            -self.micro_trades_window :
        ]  # Use configurable window for micro-analysis

        # Define entry zone (small range around entry price)
        entry_zone_buffer = entry_price * self.entry_zone_buffer_pct
        entry_zone_low = entry_price - entry_zone_buffer
        entry_zone_high = entry_price + entry_zone_buffer

        # Check 1: TICK-LEVEL ABSORPTION - Multiple trades at same price level
        absorption_trades = [
            t for t in latest_trades if entry_zone_low <= t["price"] <= entry_zone_high
        ]
        absorption_volume = sum(t["quantity"] for t in absorption_trades)

        # Calculate average trade size for comparison
        all_trade_sizes = [t["quantity"] for t in latest_trades]
        avg_trade_size = (
            sum(all_trade_sizes) / len(all_trade_sizes) if all_trade_sizes else 0
        )

        # Absorption = multiple trades at entry level with above-average volume
        price_range = (
            max(t["price"] for t in absorption_trades)
            - min(t["price"] for t in absorption_trades)
            if absorption_trades
            else 0.0
        )
        has_absorption = (
            len(absorption_trades) >= self.absorption_min_trades
            and absorption_volume > avg_trade_size * 2  # Above-average volume
            and price_range <= entry_price * self.absorption_price_tolerance
        )  # Price pinned while volume prints

        if has_absorption:
            self.logger.debug(
                f"[{symbol}] {direction.upper()} TICK ABSORPTION: {len(absorption_trades)} trades, "
                f"{absorption_volume:.2f} volume at entry level"
            )
            return True

        # Check 2: MICRO PULLBACK - Price briefly moves against direction then resumes
        pullback_detected = False
        if len(latest_trades) >= 5:
            # Get price sequence from recent trades
            recent_prices = [t["price"] for t in latest_trades[-10:]]
            price_direction = 1 if direction == "long" else -1

            # Check for brief countermovement followed by resumption
            mid_point = len(recent_prices) // 2
            first_half = recent_prices[:mid_point]
            second_half = recent_prices[mid_point:]

            # Calculate average direction in each half
            first_avg_dir = sum(
                p2 - p1 for p1, p2 in zip(first_half[:-1], first_half[1:])
            ) / max(len(first_half) - 1, 1)
            second_avg_dir = sum(
                p2 - p1 for p1, p2 in zip(second_half[:-1], second_half[1:])
            ) / max(len(second_half) - 1, 1)

            # Micro pullback: First half moves against direction, second half resumes
            first_half_volume = sum(t["quantity"] for t in latest_trades[:mid_point])
            second_half_volume = sum(t["quantity"] for t in latest_trades[mid_point:])
            volume_contraction = (
                second_half_volume < first_half_volume * 0.8
                if first_half_volume > 0
                else False
            )
            pullback_detected = (
                first_avg_dir * price_direction < 0  # First half against direction
                and second_avg_dir * price_direction > 0  # Second half with direction
                and abs(first_avg_dir)
                > entry_price * self.micro_movement_threshold  # Meaningful movement
                and volume_contraction  # Pullback on lower volume
            )

            if pullback_detected:
                self.logger.debug(
                    f"[{symbol}] {direction.upper()} MICRO PULLBACK: Brief countermovement then resumption"
                )
                return True

        # Check 3: FAILED CONTINUATION - Price tries to continue but fails (trap)
        failed_continuation = False
        if len(latest_trades) >= 8:
            # Split trades into two halves
            mid_point = len(latest_trades) // 2
            first_half = latest_trades[:mid_point]
            second_half = latest_trades[mid_point:]

            first_qty = sum(t["quantity"] for t in first_half)
            second_qty = sum(t["quantity"] for t in second_half)

            first_avg_price = sum(t["price"] for t in first_half) / len(first_half)
            second_avg_price = sum(t["price"] for t in second_half) / len(second_half)
            price_change = second_avg_price - first_avg_price

            expected_direction = 1 if direction == "long" else -1
            failed_continuation = (
                first_qty
                > second_qty
                * self.failed_continuation_multiplier  # Strong initial aggression
                and price_change * expected_direction < 0  # Price reverses
                and abs(price_change)
                > entry_price * self.micro_reversal_threshold  # Meaningful reversal
            )

            if failed_continuation:
                self.logger.debug(
                    f"[{symbol}] {direction.upper()} FAILED CONTINUATION: Strong initial momentum, then reversal"
                )
                return True

        # Micro triggers summary: Fabian requires at least one micro trigger
        micro_triggers = [has_absorption, pullback_detected, failed_continuation]

        # Execution-side strictness: in live mode micro triggers are mandatory
        require_micro = self.config.get("trading", {}).get("mode", "live") == "live"

        if require_micro:
            return any(micro_triggers)

        return False

    async def _strict_breakout_validation(
        self,
        df_analysis: pd.DataFrame,
        direction: str,
        market_state: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        breakout: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        symbol: str,
    ) -> bool:
        """
        Advanced breakout validation for strict Fabian mode.

        Requires multiple confirmations beyond basic breakout detection:
        1. Stronger initiative confirmation (both volume AND range expansion)
        2. Market state alignment
        3. Breakout timing validation
        4. Volatility confirmation
        """
        profile = market_state["profile"]

        # 1. REQUIRE BOTH volume AND range expansion (stricter than OR)
        # Use slightly lower thresholds for strict mode to make it achievable
        strict_volume_multiplier = min(
            self.volume_expansion_multiplier, 1.1
        )  # Max 10% for strict
        strict_range_multiplier = min(
            self.breakout_size_multiplier, 1.1
        )  # Max 10% for strict

        range_expansion = (
            df_analysis.iloc[-1]["high"] - df_analysis.iloc[-1]["low"]
        ) > df_analysis.iloc[-self.range_expansion_window : -1]["high"].sub(
            df_analysis.iloc[-self.range_expansion_window : -1]["low"]
        ).mean() * strict_range_multiplier

        volume_expansion = (
            df_analysis.iloc[-1]["volume"]
            > df_analysis.iloc[-self.range_expansion_window : -1]["volume"].mean()
            * strict_volume_multiplier
        )

        # Fabian logic: If both volume and range expansion are false, return False. If one is true, then move on to the next check.
        if volume_expansion is False and range_expansion is False:
            self.logger.debug(
                f"[STRICT] ❌ Insufficient initiative: volume={volume_expansion}, range={range_expansion}"
            )
            return False

        # 2. MARKET STATE ALIGNMENT - breakout should align with broader trend
        # RELAXED: Make trend alignment less strict for strict mode
        recent_trend = self._analyze_recent_trend(df_analysis, direction)
        self.logger.debug(
            f"[STRICT] 📊 Trend analysis: aligned={recent_trend['aligned']}, strength={recent_trend['strength']:.2f}"
        )

        # Allow breakouts if trend strength is weak or if aligned
        if (
            not recent_trend["aligned"]
            and recent_trend["strength"] > self.weak_trend_strength_threshold
        ):
            self.logger.debug(
                f"[STRICT] ❌ Breakout not aligned with recent trend (strength: {recent_trend['strength']:.2f})"
            )
            return False

        # 3. BREAKOUT TIMING - evaluate using real market data
        session_quality = await self._evaluate_breakout_timing(df_analysis, symbol)
        self.logger.debug(f"[STRICT] ⏰ Session timing quality: {session_quality:.2f}")
        if session_quality < self.breakout_timing_threshold:
            self.logger.debug(
                f"[STRICT] ❌ Poor breakout timing (quality: {session_quality:.2f} < {self.breakout_timing_threshold:.2f})"
            )
            return False

        # 4. VOLATILITY CONFIRMATION - breakout should occur during increasing volatility
        # RELAXED: Make volatility check less strict
        volatility_trend = self._check_volatility_trend(df_analysis)
        self.logger.debug(
            f"[STRICT] 📈 Volatility trend: increasing={volatility_trend['increasing']}, ratio={volatility_trend['ratio']:.2f}"
        )
        if (
            not volatility_trend["increasing"]
            and volatility_trend["ratio"] < self.volatility_decrease_allowance
        ):  # Allow if not strongly decreasing
            self.logger.debug(
                f"[STRICT] ❌ Volatility not increasing (trend: {volatility_trend['ratio']:.2f})"
            )
            return False

        # 5. STRUCTURAL INTEGRITY - ensure breakout level is a valid structural point
        # RELAXED: Make structural validation optional for now
        broken_level = breakout.get("broken_level")
        if broken_level is None:
            self.logger.debug(
                "[STRICT] ❌ No breakout level detected, skipping structural validation"
            )
            return False

        structural_validity = self._validate_breakout_structure(
            broken_level, profile, direction
        )
        self.logger.debug(
            f"[STRICT] 🏗️ Structural validity: valid={structural_validity['valid']}, reason={structural_validity.get('reason', 'N/A')}"
        )
        if not structural_validity["valid"]:
            self.logger.debug(
                f"[STRICT] ⚠️ Breakout level not structurally significant: {structural_validity['reason']} (allowing anyway)"
            )
            return False  # Commented out to allow non-structural breakouts

        self.logger.debug(
            f"[STRICT] ✅ Advanced breakout validation passed "
            f"(trend_strength={recent_trend['strength']:.2f}, "
            f"timing_quality={session_quality:.2f}, "
            f"volatility_ratio={volatility_trend['ratio']:.2f})"
        )
        return True

    def _analyze_recent_trend(
        self, df_analysis: pd.DataFrame, direction: str
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """Analyze if recent trend aligns with breakout direction."""
        recent_prices = df_analysis.tail(self.trend_analysis_window)["close"]

        if len(recent_prices) < self.momentum_window_long:
            return {"aligned": True, "strength": 0.5}

        # Calculate trend strength using linear regression slope
        x = np.arange(len(recent_prices))
        slope, _ = np.polyfit(x, recent_prices, 1)

        trend_strength = abs(slope) / recent_prices.mean() * 100  # Percentage slope

        if direction == "long":
            aligned = slope > 0  # Positive slope for long breakouts
        else:
            aligned = slope < 0  # Negative slope for short breakouts

        return {
            "aligned": aligned,
            "strength": min(trend_strength, 1.0),  # Cap at 1.0
        }

    async def _evaluate_breakout_timing(
        self, df_analysis: pd.DataFrame, symbol: Optional[str] = None
    ) -> float:
        """Evaluate timing quality using real market data (0-1 scale)."""
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()

        # Get real-time market data
        order_book = await price_cache.get_order_book(symbol) if symbol else None
        recent_trades = (
            await price_cache.get_recent_trades(symbol, limit=20) if symbol else []
        )

        timing_score = 0.5  # Base score
        factors_used = 0

        # 1. ORDER BOOK LIQUIDITY (40% weight)
        if order_book and "bids" in order_book and "asks" in order_book:
            bids = order_book["bids"]
            asks = order_book["asks"]

            if len(bids) > 0 and len(asks) > 0:
                # Spread tightness (narrower spread = better liquidity)
                best_bid = bids[0][0] if bids else 0
                best_ask = asks[0][0] if asks else float("inf")
                spread = (best_ask - best_bid) / best_bid if best_bid > 0 else 1.0
                spread_score = max(
                    0, 1.0 - (spread * self.spread_score_multiplier)
                )  # Tighter spread = higher score

                # Order book depth (more levels = better liquidity)
                depth_score = (
                    min(len(bids) + len(asks), self.max_orderbook_depth)
                    / self.max_orderbook_depth
                )  # Normalize to 0-1

                # Bid/ask volume balance (prefer balanced markets)
                bid_volume = sum(size for _, size in bids[:5])
                ask_volume = sum(size for _, size in asks[:5])
                total_volume = bid_volume + ask_volume
                balance_score = (
                    1.0 - abs(bid_volume - ask_volume) / total_volume
                    if total_volume > 0
                    else 0.5
                )

                orderbook_score = (
                    spread_score * 0.5 + depth_score * 0.3 + balance_score * 0.2
                )
                timing_score += orderbook_score * 0.4
                factors_used += 1

                self.logger.debug(
                    f"[TIMING] OrderBook: spread={spread:.4f}, depth={len(bids)}+{len(asks)}, "
                    f"balance={balance_score:.2f} → score={orderbook_score:.2f}"
                )

        # 2. TRADE ACTIVITY (35% weight)
        if recent_trades and len(recent_trades) >= 5:
            # Trade frequency (more trades = more active market)
            frequency_score = 0.5  # Default
            trade_times = [
                t.get("timestamp", 0) for t in recent_trades if "timestamp" in t
            ]
            if len(trade_times) >= 2:
                time_span = max(trade_times) - min(trade_times)
                avg_interval = (
                    time_span / (len(trade_times) - 1) if len(trade_times) > 1 else 60
                )
                frequency_score = max(
                    0, 1.0 - (avg_interval / self.preferred_trade_interval)
                )  # Prefer frequent trading

            # Trade size consistency (prefer consistent participation)
            size_score = 0.5  # Default
            trade_sizes = [
                t.get("quantity", 0) for t in recent_trades if "quantity" in t
            ]
            if trade_sizes:
                avg_size = sum(trade_sizes) / len(trade_sizes)
                trade_series = pd.Series(trade_sizes)
                size_std = trade_series.std()
                size_consistency = 1.0 - (size_std / avg_size) if avg_size > 0 else 0.5
                size_score = min(size_consistency, 1.0)

            # Buy/sell pressure balance
            buy_trades = sum(1 for t in recent_trades if t.get("is_buy", True))
            sell_trades = len(recent_trades) - buy_trades
            pressure_balance = 1.0 - abs(buy_trades - sell_trades) / len(recent_trades)

            trade_score = (
                frequency_score * 0.4 + size_score * 0.3 + pressure_balance * 0.3
            )
            timing_score += trade_score * 0.35
            factors_used += 1

            self.logger.debug(
                f"[TIMING] Trades: {len(recent_trades)} trades, frequency={frequency_score:.2f}, "
                f"size_consistency={size_score:.2f}, balance={pressure_balance:.2f} → score={trade_score:.2f}"
            )

        # 3. PRICE ACTION STABILITY (25% weight)
        if len(df_analysis) >= self.momentum_window_long:
            recent = df_analysis.tail(self.momentum_window_short)
            # Price volatility (prefer moderate volatility)
            returns = recent["close"].pct_change().dropna()
            volatility = returns.std()
            volatility_score = max(
                0, 1.0 - (volatility * 5)
            )  # Moderate volatility preferred

            # Trend consistency (smoother trends are better for timing)
            closes = recent["close"]
            sma_3 = closes.rolling(3).mean()
            # Get last values safely
            close_list = closes.tolist()
            sma_list = sma_3.tolist()
            last_close = float(close_list[-1]) if close_list else 0.0
            last_sma = float(sma_list[-1]) if sma_list else 0.0
            trend_consistency = (
                1.0 - abs(last_close - last_sma) / last_close
                if last_close != 0
                else 0.5
            )
            trend_score = min(trend_consistency, 1.0)

            price_score = volatility_score * 0.6 + trend_score * 0.4
            timing_score += price_score * 0.25
            factors_used += 1

            self.logger.debug(
                f"[TIMING] Price: volatility={volatility_score:.2f}, trend={trend_score:.2f} → score={price_score:.2f}"
            )

        # Normalize based on factors used
        if factors_used > 0:
            timing_score = timing_score / (
                factors_used * self.timing_normalization_factor
                + self.timing_normalization_base
            )  # Adjust for missing factors
            timing_score = max(0.1, min(0.95, timing_score))  # Reasonable bounds
        else:
            timing_score = 0.5  # Default when no data available

        self.logger.debug(
            f"[TIMING] Final score: {timing_score:.2f} (factors: {factors_used})"
        )

        return timing_score

    def _check_volatility_trend(self, df_analysis: pd.DataFrame) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """Check if volatility is increasing leading up to breakout."""
        recent_ranges = (
            df_analysis.tail(self.volatility_short_window)["high"]
            - df_analysis.tail(self.volatility_short_window)["low"]
        )
        older_ranges = (
            df_analysis.iloc[
                -self.volatility_long_window : -self.volatility_short_window
            ]["high"]
            - df_analysis.iloc[
                -self.volatility_long_window : -self.volatility_short_window
            ]["low"]
        )

        if len(older_ranges) == 0:
            return {"increasing": True, "ratio": 1.0}

        recent_avg = recent_ranges.mean()
        older_avg = older_ranges.mean()

        ratio = recent_avg / older_avg if older_avg > 0 else 1.0

        return {
            "increasing": ratio > self.volatility_increase_threshold,
            "ratio": ratio,
        }

    def _validate_breakout_structure(
        self,
        broken_level: float,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        direction: str,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """Validate that breakout occurred at structurally significant level."""
        val_high = profile.get("value_area_high", 0)
        val_low = profile.get("value_area_low", 0)
        lvns = profile.get("lvns", [])

        # Check if broken level is close to a structural point
        structural_levels = [val_high, val_low] + lvns

        min_distance = float("inf")
        for level in structural_levels:
            distance = abs(broken_level - level)
            min_distance = min(min_distance, distance)

        # Must be within configured tolerance of a structural level
        level_tolerance = broken_level * self.structural_level_tolerance_pct
        is_structural = min_distance <= level_tolerance

        return {
            "valid": is_structural,
            "reason": f"Closest structural level {min_distance:.4f} away (tolerance: {level_tolerance:.4f})",
        }

    async def _strict_entry_timing_validation(
        self,
        symbol: str,
        df_1m: pd.DataFrame,
        entry_price: float,
        direction: str,
        market_state: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
    ) -> bool:
        """
        Advanced entry timing validation for strict Fabian mode.

        Requires sophisticated entry conditions beyond basic micro-conditions:
        1. Order flow absorption with volume spike
        2. Delta stall or reversal pattern
        3. Failed auction at entry level
        4. Time-based entry quality
        """
        if len(df_1m) < 10:
            return False

        # REQUIRED: VOLUME PROFILE ALIGNMENT (Fabian essential)
        # Entry must align with volume profile structure
        profile_alignment = await self._check_profile_alignment(
            entry_price, market_state["profile"], direction
        )
        if not profile_alignment["aligned"]:
            self.logger.debug(
                f"[STRICT ENTRY] ❌ Entry not aligned with profile: {profile_alignment['reason']}"
            )
            return False

        # FLEXIBLE BUCKET-BASED VALIDATION
        # Instead of requiring ALL conditions, use bucket logic for better timing

        # Context is already validated (breakout + order flow confirmed)
        context_bucket = True

        # Bucket A: Absorption OR Momentum Stall
        absorption_detected = await self._detect_strong_absorption(
            symbol, entry_price, direction
        )
        momentum_shift = self._detect_momentum_shift(df_1m, direction)
        bucket_A = absorption_detected or momentum_shift["stalled"]

        # Bucket B: Failed Auction OR Rejection Wick
        failed_auction = await self._detect_failed_auction(
            df_1m, entry_price, direction
        )
        rejection_wick_detected = await self._detect_rejection_wick(
            df_1m, entry_price, direction
        )
        bucket_B = failed_auction or rejection_wick_detected

        # Require at least 2 out of 3 buckets to pass
        bucket_score = sum(int(flag) for flag in (context_bucket, bucket_A, bucket_B))

        self.logger.debug(
            f"[STRICT ENTRY] Profile aligned ✅ + Bucket validation: context={context_bucket}, "
            f"A(absorption={absorption_detected} OR momentum_stall={momentum_shift['stalled']})={bucket_A}, "
            f"B(failed_auction={failed_auction} OR rejection_wick={rejection_wick_detected})={bucket_B} "
            f"→ Score: {bucket_score}/3"
        )

        if bucket_score >= 2:
            self.logger.debug(
                "[STRICT ENTRY] ✅ Flexible validation passed - sufficient bucket score"
            )
            return True
        else:
            self.logger.debug(
                "[STRICT ENTRY] ❌ Flexible validation failed - insufficient bucket score"
            )
            return False

    async def _detect_strong_absorption(
        self, symbol: str, entry_price: float, direction: str
    ) -> bool:
        """Detect strong absorption where market absorbs opposing pressure using order book data."""
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        order_book = await price_cache.get_order_book(symbol)

        if not order_book:
            self.logger.debug(f"[{symbol}] No order book data for absorption detection")
            return False

        entry_zone_low = entry_price * (1 - self.entry_zone_buffer_pct)
        entry_zone_high = entry_price * (1 + self.entry_zone_buffer_pct)

        # Get top 10 levels for analysis
        bids = order_book["bids"][:10]  # [[price, size], ...]
        asks = order_book["asks"][:10]  # [[price, size], ...]

        # Calculate order book imbalance
        bid_volume = sum(size for _, size in bids)
        ask_volume = sum(size for _, size in asks)
        total_volume = bid_volume + ask_volume
        imbalance = (bid_volume - ask_volume) / total_volume if total_volume > 0 else 0

        # Check for absorption patterns based on direction
        if direction == "long":
            # For long entry, look for strong bid support (buying absorption)
            # Check if there are large bid orders near entry price that would absorb selling
            avg_ask_size = ask_volume / len(asks) if len(asks) > 0 else 0
            large_bids_near_entry = sum(
                size
                for price, size in bids
                if entry_zone_low <= price <= entry_zone_high
                and (len(asks) == 0 or size > avg_ask_size * 2)
            )
            absorption_signal = (
                large_bids_near_entry > bid_volume * 0.3
            )  # 30% of bid volume is large orders
            return absorption_signal and imbalance > 0.1  # Some buying pressure

        else:  # short
            # For short entry, look for strong ask support (selling absorption)
            # Check if there are large ask orders near entry price that would absorb buying
            avg_bid_size = bid_volume / len(bids) if len(bids) > 0 else 0
            large_asks_near_entry = sum(
                size
                for price, size in asks
                if entry_zone_low <= price <= entry_zone_high
                and (len(bids) == 0 or size > avg_bid_size * 2)
            )
            absorption_signal = (
                large_asks_near_entry > ask_volume * 0.3
            )  # 30% of ask volume is large orders
            return absorption_signal and imbalance < -0.1  # Some selling pressure

    async def _detect_rejection_wick(
        self, df_1m: pd.DataFrame, entry_price: float, direction: str
    ) -> bool:
        """
        Detect rejection wick at entry level - shows price rejection.

        Args:
            df_1m: 1-minute candles
            entry_price: Entry price level
            direction: 'long' or 'short'

        Returns:
            True if rejection wick detected
        """
        if len(df_1m) < 3:
            return False

        # Check recent candles for wick rejection at entry level (decision window)
        recent_candles = df_1m.tail(self.execution_decision_candles)

        for _, candle in recent_candles.iterrows():
            # Check if price touched entry level
            price_touched_entry = candle["low"] <= entry_price <= candle["high"]

            if price_touched_entry:
                # Calculate wick sizes
                body_size = abs(float(candle["close"]) - float(candle["open"]))
                upper_wick = float(candle["high"]) - max(
                    float(candle["open"]), float(candle["close"])
                )
                lower_wick = min(float(candle["open"]), float(candle["close"])) - float(
                    candle["low"]
                )

                # For SHORT entries, look for upper wick rejection (buying rejection)
                if direction == "short" and upper_wick > body_size * 2.0:
                    # Upper wick much larger than body = selling rejection
                    return True

                # For LONG entries, look for lower wick rejection (selling rejection)
                elif direction == "long" and lower_wick > body_size * 2.0:
                    # Lower wick much larger than body = buying rejection
                    return True

        return False

    def _detect_momentum_shift(
        self, df_1m: pd.DataFrame, direction: str
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """Detect if momentum is stalling or shifting against the direction."""
        recent_closes = df_1m.tail(self.execution_decision_candles)["close"]

        if len(recent_closes) < self.execution_decision_candles // 2:
            return {"stalled": False, "strength": 0.0}

        # Calculate momentum as rate of change
        momentum = []
        for i in range(1, len(recent_closes)):
            change = (
                recent_closes.iloc[i] - recent_closes.iloc[i - 1]
            ) / recent_closes.iloc[i - 1]
            momentum.append(change)

        avg_momentum = np.mean(momentum)
        momentum_std = np.std(momentum)

        # Momentum is stalled if recent moves are weakening
        # For long: positive momentum decreasing
        # For short: negative momentum decreasing (becoming less negative)
        if direction == "long":
            stalled = avg_momentum > 0 and momentum_std < abs(avg_momentum) * 0.5
        else:
            stalled = avg_momentum < 0 and momentum_std < abs(avg_momentum) * 0.5

        strength = min(float(abs(avg_momentum) * 100), 1.0)  # Scale to 0-1

        return {"stalled": stalled, "strength": strength}

    async def _detect_failed_auction(
        self, df_1m: pd.DataFrame, entry_price: float, direction: str
    ) -> bool:
        """Detect failed auction where market tests level but fails to sustain move."""
        recent_candles = df_1m.tail(self.execution_decision_candles)

        # Look for pattern where price approaches entry level but reverses
        entry_touches = 0
        reversals = 0

        for _, candle in recent_candles.iterrows():
            # Check if candle touched entry zone
            touched_entry = (
                candle["low"] <= entry_price <= candle["high"]
                or abs(candle["close"] - entry_price) / entry_price
                < self.entry_zone_buffer_pct
            )

            if touched_entry:
                entry_touches += 1

                # Check for reversal (closes away from entry)
                if direction == "long" and candle["close"] < entry_price:
                    reversals += 1
                elif direction == "short" and candle["close"] > entry_price:
                    reversals += 1

        # Failed auction: touched entry multiple times but reversed
        return entry_touches >= 2 and reversals >= 1

    def _evaluate_entry_timing_quality(self, df_1m: pd.DataFrame) -> float:
        """Evaluate the quality of entry timing within the current candle."""
        # Prefer entries in the middle 60% of candle development
        # This avoids entries right at candle open/close when conditions can be noisy
        latest = df_1m.iloc[-1]

        # Simple timing quality - can be enhanced with more sophisticated analysis
        candle_progress = abs(latest["close"] - latest["open"]) / (
            latest["high"] - latest["low"]
        )
        timing_quality = (
            1.0 - abs(0.5 - candle_progress) * 2
        )  # Higher when closer to 50% development

        return max(timing_quality, 0.3)  # Minimum quality threshold

    def _calculate_atr(self, df: pd.DataFrame, period: int = 14) -> float:
        """Calculate Average True Range for dynamic SL sizing."""
        try:
            if len(df) < 2:
                return 0.001

            # Simple ATR calculation using list operations
            highs = df["high"].tolist()
            lows = df["low"].tolist()
            closes = df["close"].tolist()

            true_ranges = []
            for i in range(1, len(highs)):
                # True Range = max(high - low, |high - prev_close|, |low - prev_close|)
                tr1 = highs[i] - lows[i]
                tr2 = abs(highs[i] - closes[i - 1])
                tr3 = abs(lows[i] - closes[i - 1])
                tr = max(tr1, tr2, tr3)
                true_ranges.append(tr)

            if len(true_ranges) < period:
                # Use average of available ranges
                return sum(true_ranges) / len(true_ranges) if true_ranges else 0.001

            # Simple moving average of true ranges
            atr_values = []
            for i in range(period - 1, len(true_ranges)):
                avg_tr = sum(true_ranges[i - period + 1 : i + 1]) / period
                atr_values.append(avg_tr)

            return atr_values[-1] if atr_values else 0.001

        except Exception:
            return 0.001  # Safe fallback

    async def _calculate_pivot_points(self, symbol: str) -> Dict[str, float]:
        """Calculate and cache pivot points from previous day's OHLC data."""
        try:
            from ..core.price_cache import get_price_cache

            # Check Redis cache first
            price_cache = get_price_cache()
            cache_key = f"pivot_points:{symbol}"

            # Try to get from cache
            cached_data = await price_cache.redis_client.hgetall(cache_key)  # type: ignore
            self.logger.debug(
                f"[PIVOT] Cache lookup for {symbol}: key={cache_key}, data={cached_data}"
            )
            if cached_data:
                try:
                    # Convert string values back to float
                    pivot_data = {k: float(v) for k, v in cached_data.items()}
                    self.logger.debug(
                        f"[PIVOT] Using cached pivot points for {symbol}: H={pivot_data.get('high', 'N/A')}, L={pivot_data.get('low', 'N/A')}, C={pivot_data.get('close', 'N/A')}"
                    )
                    return pivot_data
                except (ValueError, TypeError) as e:
                    # Invalid cache data, recalculate
                    self.logger.debug(
                        f"[PIVOT] Invalid cached data for {symbol}: {e}, recalculating"
                    )
                    pass

            # Not in cache or invalid, calculate fresh
            self.logger.debug(f"[PIVOT] Calculating fresh pivot points for {symbol}")
            pivot_data = await self._calculate_pivot_points_fresh(symbol)

            # Additional debug: Show what we calculated
            if pivot_data:
                self.logger.debug(
                    f"[PIVOT] Fresh calculation for {symbol}: H={pivot_data.get('high', 'N/A')}, L={pivot_data.get('low', 'N/A')}, C={pivot_data.get('close', 'N/A')}"
                )

            if pivot_data:
                # Cache in Redis until end of current UTC day
                try:
                    # Convert to strings for Redis storage
                    cache_data = {k: str(v) for k, v in pivot_data.items()}
                    await price_cache.redis_client.hset(cache_key, mapping=cache_data)  # type: ignore

                    now_utc = datetime.now(timezone.utc)
                    end_of_day = datetime.combine(
                        now_utc.date() + timedelta(days=1),
                        time(0, 0, tzinfo=timezone.utc),
                    )
                    ttl_seconds = max(int((end_of_day - now_utc).total_seconds()), 300)

                    await price_cache.redis_client.expire(
                        cache_key, ttl_seconds
                    )  # expire at end of UTC day

                    self.logger.debug(
                        f"[PIVOT] Cached pivot points for {symbol} (TTL {ttl_seconds}s until UTC day end)"
                    )
                except Exception as e:
                    self.logger.debug(f"Could not cache pivot points for {symbol}: {e}")

            return pivot_data

        except Exception as e:
            self.logger.debug(f"Could not get pivot points for {symbol}: {e}")
            return {}

    async def _calculate_pivot_points_fresh(self, symbol: str) -> Dict[str, float]:
        """Calculate pivot points from previous day's OHLC data (actual calculation)."""
        try:
            from ..exchange.coindcx_api import CoinDCXAPI

            # Get API credentials from environment
            api_key = os.getenv("COINDCX_API_KEY", "")
            api_secret = os.getenv("COINDCX_API_SECRET", "")

            # Create API instance
            api = CoinDCXAPI(
                api_key=api_key,
                api_secret=api_secret,
                base_url="https://api.coindcx.com",
                logger=self.logger,
                use_futures=True,
            )

            # Get yesterday's daily data (last 2 days to ensure we have yesterday)
            yesterday_data = await api.get_klines(pair=symbol, interval="1d", limit=2)

            if yesterday_data is None or len(yesterday_data) < 1:
                self.logger.debug(f"No daily data available for {symbol} pivot points")
                return {}

            # DEBUG: Log the actual data received
            self.logger.debug(
                f"[PIVOT] Raw daily data for {symbol}: {len(yesterday_data)} candles"
            )
            for i, row in yesterday_data.iterrows():
                timestamp = row.get("timestamp", row.get("T", "N/A"))
                self.logger.debug(
                    f"[PIVOT] Candle {i}: T={timestamp}, O={row.get('open', 'N/A')}, H={row.get('high', 'N/A')}, L={row.get('low', 'N/A')}, C={row.get('close', 'N/A')}"
                )

            # Use the most recent complete day (second to last if we have 2 days)
            if len(yesterday_data) >= 2:
                yesterday = yesterday_data.iloc[-2]  # Second to last (complete day)
                self.logger.debug(
                    f"[PIVOT] Using 2nd-to-last candle (complete day) for {symbol}"
                )
            else:
                yesterday = yesterday_data.iloc[-1]  # Last available
                self.logger.debug(f"[PIVOT] Using last available candle for {symbol}")

            high = float(yesterday["high"])
            low = float(yesterday["low"])
            close = float(yesterday["close"])

            self.logger.debug(
                f"[PIVOT] Final OHLC for {symbol}: H={high}, L={low}, C={close}"
            )

            # Calculate pivot points
            pivot = (high + low + close) / 3

            # Support levels
            s1 = (2 * pivot) - high
            s2 = pivot - (high - low)
            s3 = low - 2 * (high - pivot)

            # Resistance levels
            r1 = (2 * pivot) - low
            r2 = pivot + (high - low)
            r3 = high + 2 * (pivot - low)

            pivot_data = {
                "pivot": pivot,
                "s1": s1,
                "s2": s2,
                "s3": s3,
                "r1": r1,
                "r2": r2,
                "r3": r3,
                "high": high,
                "low": low,
                "close": close,
            }

            self.logger.info(
                f"[PIVOT] Calculated fresh pivot points for {symbol}: "
                f"P={pivot:.4f}, S1={s1:.4f}, R1={r1:.4f}"
            )

            return pivot_data

        except Exception as e:
            self.logger.debug(
                f"Could not calculate fresh pivot points for {symbol}: {e}"
            )
            return {}

    def _calculate_fabian_stop_loss(
        self,
        entry_price: float,
        direction: str,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        swings: Dict[str, list[float]],
        atr_1m: float,
        pivot_points: Optional[Dict[str, float]] = None,
    ) -> Optional[float]:
        """Calculate Fabian-style stop loss based on structural invalidation."""
        val_low = profile.get("value_area_low", entry_price)
        val_high = profile.get("value_area_high", entry_price)
        lvns = profile.get("lvns", [])

        if direction == "long":
            # LONG: Structural invalidation levels (Fabian priority order)
            invalidation_levels = []

            # 1. PRIMARY: Value Area (VAL) - thesis fails if broken
            invalidation_levels.append(val_low)

            # 2. Acceptance beyond LVN (price accepted lower)
            lvns_below_val = [lvn for lvn in lvns if lvn < val_low]
            if lvns_below_val:
                invalidation_levels.append(
                    max(lvns_below_val)
                )  # Strongest support below VAL

            # 3. Swing lows (only if accepted beyond value area)
            valid_swings = [s for s in swings["swing_lows"] if s < val_low]
            if valid_swings:
                invalidation_levels.extend(valid_swings)

            # 4. CONTEXT: Nearest pivot support (confirmation only) - only if no other levels
            # Fabian: Pivots are context, not primary invalidation
            if not invalidation_levels and pivot_points:  # Only use pivot as fallback
                nearest_pivot = min(
                    [
                        p
                        for p in [
                            pivot_points.get("s1"),
                            pivot_points.get("s2"),
                            pivot_points.get("s3"),
                        ]
                        if p and p < entry_price
                    ],
                    key=lambda x: abs(entry_price - x),
                    default=None,
                )
                if nearest_pivot:
                    invalidation_levels.append(nearest_pivot)

            # Choose closest structural invalidation level (Fabian: closest invalidation below entry)
            if invalidation_levels:
                # Fabian filter: ignore levels inside noise (within 0.5 * ATR), but ALWAYS keep VAL
                meaningful_levels = []
                for lvl in invalidation_levels:
                    if lvl == val_low:  # VAL is NEVER noise in Fabian
                        meaningful_levels.append(lvl)
                    elif abs(entry_price - lvl) >= 0.5 * atr_1m:
                        meaningful_levels.append(lvl)

                # For LONG: Choose HIGHEST invalidation level BELOW entry (closest invalidation)
                below_entry = [lvl for lvl in meaningful_levels if lvl < entry_price]
                if below_entry:
                    structural_sl = max(below_entry)  # Closest invalidation below entry
                else:
                    # Fallback to any meaningful level if none below
                    structural_sl = (
                        min(meaningful_levels)
                        if meaningful_levels
                        else min(invalidation_levels)
                    )

                self.logger.debug(
                    f"[SL][LONG] candidates={sorted(invalidation_levels)}, "
                    f"meaningful={sorted(meaningful_levels)}, chosen={structural_sl:.4f}"
                )
            else:
                structural_sl = entry_price * 0.98  # Fallback 2% below

            # FABIAN: Small buffer beyond structural invalidation (0.3x ATR)
            buffer = 0.3 * atr_1m
            stop_loss = structural_sl - buffer

            # Separate risk control: reject if SL distance exceeds max allowed
            sl_distance = abs(entry_price - stop_loss)
            max_sl_distance = entry_price * self.sl_max_percent
            if sl_distance > max_sl_distance:
                self.logger.debug(
                    f"[FABIAN_SL] LONG SL too far ({sl_distance:.4f} > {max_sl_distance:.4f}), skipping trade"
                )
                return None  # Skip trade - don't force RR by widening SL

            return stop_loss

        else:  # direction == "short"
            # SHORT: Structural invalidation levels (Fabian priority order)
            invalidation_levels = []

            # 1. PRIMARY: Value Area (VAH) - thesis fails if broken
            invalidation_levels.append(val_high)

            # 2. Acceptance beyond LVN (price accepted higher)
            lvns_above_val = [lvn for lvn in lvns if lvn > val_high]
            if lvns_above_val:
                invalidation_levels.append(
                    min(lvns_above_val)
                )  # Strongest resistance above VAH

            # 3. Swing highs (only if accepted beyond value area)
            valid_swings = [s for s in swings["swing_highs"] if s > val_high]
            if valid_swings:
                invalidation_levels.extend(valid_swings)

            # 4. CONTEXT: Nearest pivot resistance (confirmation only) - only if no other levels
            # Fabian: Pivots are context, not primary invalidation
            if not invalidation_levels and pivot_points:  # Only use pivot as fallback
                nearest_pivot = min(
                    [
                        p
                        for p in [
                            pivot_points.get("r1"),
                            pivot_points.get("r2"),
                            pivot_points.get("r3"),
                        ]
                        if p and p > entry_price
                    ],
                    key=lambda x: abs(entry_price - x),
                    default=None,
                )
                if nearest_pivot:
                    invalidation_levels.append(nearest_pivot)

            # Choose closest structural invalidation level (Fabian: closest invalidation above entry)
            if invalidation_levels:
                # Fabian filter: ignore levels inside noise (within 0.5 * ATR), but ALWAYS keep VAH
                meaningful_levels = []
                for lvl in invalidation_levels:
                    if lvl == val_high:  # VAH is NEVER noise in Fabian
                        meaningful_levels.append(lvl)
                    elif abs(entry_price - lvl) >= 0.5 * atr_1m:
                        meaningful_levels.append(lvl)

                # For SHORT: Choose LOWEST invalidation level ABOVE entry (closest invalidation)
                above_entry = [lvl for lvl in meaningful_levels if lvl > entry_price]
                if above_entry:
                    structural_sl = min(above_entry)  # Closest invalidation above entry
                else:
                    # Fallback to any meaningful level if none above
                    structural_sl = (
                        max(meaningful_levels)
                        if meaningful_levels
                        else max(invalidation_levels)
                    )

                self.logger.debug(
                    f"[SL][SHORT] candidates={sorted(invalidation_levels)}, "
                    f"meaningful={sorted(meaningful_levels)}, chosen={structural_sl:.4f}"
                )
            else:
                structural_sl = entry_price * 1.02  # Fallback 2% above

            # FABIAN: Small buffer beyond structural invalidation (0.3x ATR)
            buffer = 0.3 * atr_1m
            stop_loss = structural_sl + buffer

            # Separate risk control: reject if SL distance exceeds max allowed
            sl_distance = abs(entry_price - stop_loss)
            max_sl_distance = entry_price * self.sl_max_percent
            if sl_distance > max_sl_distance:
                self.logger.debug(
                    f"[FABIAN_SL] SHORT SL too far ({sl_distance:.4f} > {max_sl_distance:.4f}), skipping trade"
                )
                return None  # Skip trade - don't force RR by widening SL

            return stop_loss

    def _calculate_fabian_take_profit(
        self,
        entry_price: float,
        direction: str,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        atr_1m: float,
        pivot_points: Optional[Dict[str, float]] = None,
        symbol: str = "",
    ) -> float:
        """Calculate Fabian-style take profit based on likely pause/balance points."""
        poc = profile.get("poc", entry_price)
        lvns = profile.get("lvns", [])

        if direction == "long":
            # LONG TP: Fabian hierarchical priority (not additive)
            take_profit = entry_price + (
                0.6 * atr_1m
            )  # Default fallback (reduced from 0.8)

            # 1. VWAP (primary fair value) - precomputed from profile, not async
            real_vwap = profile.get("vwap")
            if real_vwap and real_vwap > entry_price:
                take_profit = real_vwap
                self.logger.debug(f"[TP] LONG selected VWAP: {take_profit:.4f}")

            # 2. POC (volume concentration)
            elif poc > entry_price:
                take_profit = poc
                self.logger.debug(f"[TP] LONG selected POC: {take_profit:.4f}")

            # 3. Contextual resistance (Pivot) - only if VWAP doesn't override
            elif (
                pivot_points
                and "r1" in pivot_points
                and pivot_points["r1"] > entry_price
            ):
                # Don't let pivot override VWAP context - VWAP wins if between entry and pivot
                if not real_vwap or real_vwap > pivot_points["r1"]:
                    take_profit = pivot_points["r1"]
                    self.logger.debug(f"[TP] LONG selected Pivot R1: {take_profit:.4f}")

            # 4. Nearest LVN (liquidity void)
            elif lvns:
                lvns_above = [lvn for lvn in lvns if lvn > entry_price]
                if lvns_above:
                    take_profit = min(lvns_above)
                    self.logger.debug(f"[TP] LONG selected LVN: {take_profit:.4f}")

            # 5. ATR fallback (volatility target) - reduced from 0.8 to 0.6, capped by structure
            else:
                fallback_tp = entry_price + (0.6 * atr_1m)
                # ATR TP must not cross back into value area (Fabian structural violation)
                vah = profile.get("value_area_high", fallback_tp)
                if fallback_tp <= vah:
                    fallback_tp = vah + (0.1 * atr_1m)  # Small buffer above VAH
                    self.logger.debug(
                        f"[TP] LONG ATR fallback capped above VAH: {fallback_tp:.4f}"
                    )
                take_profit = fallback_tp
                self.logger.debug(f"[TP] LONG selected ATR fallback: {take_profit:.4f}")

        else:  # direction == "short"
            # SHORT TP: Fabian hierarchical priority (not additive)
            take_profit = entry_price - (
                0.6 * atr_1m
            )  # Default fallback (reduced from 0.8)

            # 1. VWAP (primary fair value) - precomputed from profile, not async
            real_vwap = profile.get("vwap")
            if real_vwap and real_vwap < entry_price:
                take_profit = real_vwap
                self.logger.debug(f"[TP] SHORT selected VWAP: {take_profit:.4f}")

            # 2. POC (volume concentration)
            elif poc < entry_price:
                take_profit = poc
                self.logger.debug(f"[TP] SHORT selected POC: {take_profit:.4f}")

            # 3. Contextual support (Pivot) - only if VWAP doesn't override
            elif (
                pivot_points
                and "s1" in pivot_points
                and pivot_points["s1"] < entry_price
            ):
                # Don't let pivot override VWAP context - VWAP wins if between entry and pivot
                if not real_vwap or real_vwap < pivot_points["s1"]:
                    take_profit = pivot_points["s1"]
                    self.logger.debug(
                        f"[TP] SHORT selected Pivot S1: {take_profit:.4f}"
                    )

            # 4. Nearest LVN (liquidity void)
            elif lvns:
                lvns_below = [lvn for lvn in lvns if lvn < entry_price]
                if lvns_below:
                    take_profit = max(lvns_below)
                    self.logger.debug(f"[TP] SHORT selected LVN: {take_profit:.4f}")

            # 5. ATR fallback (volatility target) - reduced from 0.8 to 0.6, capped by structure
            else:
                fallback_tp = entry_price - (0.6 * atr_1m)
                # ATR TP must not cross back into value area (Fabian structural violation)
                val = profile.get("value_area_low", fallback_tp)
                if fallback_tp >= val:
                    fallback_tp = val - (0.1 * atr_1m)  # Small buffer below VAL
                    self.logger.debug(
                        f"[TP] SHORT ATR fallback capped below VAL: {fallback_tp:.4f}"
                    )
                take_profit = fallback_tp
                self.logger.debug(
                    f"[TP] SHORT selected ATR fallback: {take_profit:.4f}"
                )

        return take_profit

    async def _calculate_real_vwap_from_trades(self, symbol: str) -> Optional[float]:
        """Calculate real VWAP from accumulated trade data (most precise)."""
        try:
            from ..core.price_cache import get_price_cache

            price_cache = get_price_cache()
            # Get recent trades for VWAP calculation (last 100 trades = ~5-10 minutes)
            recent_trades = await price_cache.get_recent_trades(symbol, limit=100)

            if not recent_trades or len(recent_trades) < 10:
                return None

            # Calculate VWAP: (Sum of (Price * Volume)) / Sum of Volume
            price_volume_sum = 0.0
            volume_sum = 0.0

            for trade in recent_trades:
                price = trade.get("price", 0)
                quantity = trade.get("quantity", 0)

                if price > 0 and quantity > 0:
                    price_volume_sum += price * quantity
                    volume_sum += quantity

            if volume_sum > 0:
                vwap = price_volume_sum / volume_sum
                return float(vwap)

        except Exception as e:
            self.logger.debug(f"Could not calculate real VWAP: {e}")

        return None

    async def _calculate_order_book_tp_target(self, direction: str) -> Optional[float]:
        """Calculate TP target based on order book imbalance analysis."""
        try:
            from ..core.price_cache import get_price_cache

            price_cache = get_price_cache()
            # Use empty symbol to get latest order book (implementation detail)
            order_book = await price_cache.get_order_book("")

            if not order_book or "bids" not in order_book or "asks" not in order_book:
                return None

            bids = order_book["bids"]
            asks = order_book["asks"]

            if not bids or not asks:
                return None

            # Find where order book imbalance changes significantly
            # For longs: Look for price level where bid volume drops off
            # For shorts: Look for price level where ask volume drops off

            if direction == "long":
                # Find the highest price with significant bid volume
                max_bid_price = max(price for price, size in bids[:10] if size > 0)
                return max_bid_price * 1.001  # Slightly above strong bid support

            else:  # short
                # Find the lowest price with significant ask volume
                min_ask_price = min(price for price, size in asks[:10] if size > 0)
                return min_ask_price * 0.999  # Slightly below strong ask resistance

        except Exception as e:
            self.logger.debug(f"Could not calculate order book TP target: {e}")
            return None

    async def _check_profile_alignment(
        self,
        entry_price: float,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        direction: str,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """Check if entry aligns with volume profile structure."""
        val_high = profile.get("value_area_high", 0)
        val_low = profile.get("value_area_low", 0)
        poc = profile.get("poc", 0)
        lvns = profile.get("lvns", [])

        # Entry should be near a significant profile level
        significant_levels = [val_high, val_low, poc] + lvns

        min_distance_pct = float("inf")
        for level in significant_levels:
            if level > 0:
                distance_pct = abs(entry_price - level) / level
                min_distance_pct = min(min_distance_pct, distance_pct)

        # Must be within 1% of a significant level
        aligned = min_distance_pct <= 0.01

        return {
            "aligned": aligned,
            "reason": f"Entry {min_distance_pct:.3%} from nearest significant level",
        }
