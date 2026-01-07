import pandas as pd
from typing import List, Optional
import asyncio
from bot.strategies.volume_profile_strategy import VolumeProfileStrategy
from bot.core.risk_manager import RiskManager
from bot.core.trailing_stop import TrailingStopManager


class Backtester:
    """Backtesting engine for the volume profile strategy."""

    def __init__(self, config: dict, logger, indicators: dict):
        self.config = config
        self.logger = logger
        self.strategy = VolumeProfileStrategy(config, logger=logger)
        self.risk_manager = RiskManager(config)
        self.trailing_stop = TrailingStopManager(
            config, logger
        )  # Add trailing stop manager
        self.indicators = indicators  # Store indicators for ATR calculation

        # Strategy timeframe (15m for volume profile)
        strategy_config = config.get("strategy", {}).get("volume_profile_strategy", {})
        self.analysis_timeframe = strategy_config.get("analysis_timeframe", "15m")
        self.execution_timeframe = strategy_config.get("execution_timeframe", "15m")

        self.backtest_config = config.get("backtesting", {})
        self.initial_balance = self.backtest_config.get("initial_balance", 10000)
        # For backtesting, we work in USDT directly (prices are in USDT, so balance should be too)
        # If balance is provided in INR, we'll convert it using the rate
        # But ideally, backtesting balance should be specified in USDT
        self.backtest_currency = self.backtest_config.get(
            "currency", "USDT"
        )  # Default to USDT for backtesting

        # Trading costs (for realistic backtesting)
        self.trading_fee = self.backtest_config.get(
            "trading_fee", 0.0005
        )  # 0.05% per trade (maker/taker average)
        self.slippage = self.backtest_config.get(
            "slippage", 0.0002
        )  # 0.02% slippage per trade

        # Log the values being used (for debugging)
        leverage = config.get("market", {}).get("leverage", 10)
        risk_per_trade = config.get("trading", {}).get("risk_per_trade", 0.01)
        max_balance_per_trade = config.get("trading", {}).get(
            "max_balance_per_trade", 0.20
        )

        # Warn if risk settings are unrealistic for backtesting
        if risk_per_trade > 0.1 or max_balance_per_trade > 0.5:
            self.logger.warning(
                f"⚠️  WARNING: Unrealistic risk settings detected! "
                f"risk_per_trade={risk_per_trade * 100:.1f}%, max_balance_per_trade={max_balance_per_trade * 100:.1f}%. "
                f"Using >10% risk or >50% balance per trade will cause unrealistic compounding in backtests. "
                f"For realistic backtesting, use 1-5% risk per trade."
            )

        # Get range market trading setting
        trading_config = config.get("trading", {})
        trade_in_range_market = trading_config.get("trade_in_range_market", False)

        self.logger.info(
            f"📊 Backtest Configuration: "
            f"Balance=${self.initial_balance:,.2f}, "
            f"Leverage={leverage}x, "
            f"Risk per trade={risk_per_trade * 100:.1f}%, "
            f"Max balance per trade={max_balance_per_trade * 100:.1f}%, "
            f"Trading Fee={self.trading_fee * 100:.3f}%, "
            f"Slippage={self.slippage * 100:.3f}%, "
            f"Range Market Trading={'ENABLED' if trade_in_range_market else 'DISABLED'}"
        )
        self.logger.info(
            f"📌 Position sizing uses fixed base balance (${self.initial_balance:,.2f}) to prevent unrealistic compounding"
        )

        # Dynamic leverage increase settings (from trailing_stop config)
        trailing_config = config.get("trailing_stop", {})
        self.leverage_increase_enabled = trailing_config.get(
            "leverage_increase_enabled", False
        )
        self.leverage_increase_profit_pct = trailing_config.get(
            "leverage_increase_profit_pct", 0.005
        )  # Default 0.5% (break-even threshold)
        self.leverage_increase_multiplier = trailing_config.get(
            "leverage_increase_multiplier", 1.5
        )  # Default 1.5x (50% increase)
        self.max_leverage = trailing_config.get("max_leverage", 20)  # Safety limit

        # Log leverage increase settings if enabled
        if self.leverage_increase_enabled:
            self.logger.info(
                f"📈 Dynamic leverage increase: ENABLED (increase by {self.leverage_increase_multiplier}x after {self.leverage_increase_profit_pct * 100:.2f}% profit, max {self.max_leverage}x)"
            )

        # Results tracking
        self.trades: List[dict] = []
        self.equity_curve: List[dict] = []

        # Level tracking: prevent multiple entries at the same VAL/VAH
        # Format: {symbol: {("VAL"|"VAH", level_price): True}}
        self.tested_levels: dict = {}

    def run(
        self,
        symbol: str,
        df: pd.DataFrame,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        shared_balance=None,  # Optional shared balance manager for multi-symbol backtesting
        entry_df: Optional[
            pd.DataFrame
        ] = None,  # Optional entry timeframe data for candle pattern detection
    ) -> dict:
        """
        Run backtest on historical data.

        Args:
            symbol: Trading symbol
            df: Historical OHLCV data
            start_date: Start date (ISO format)
            end_date: End date (ISO format)

        Returns:
            Backtest results dictionary
        """
        self.logger.info(f"Starting backtest for {symbol}")

        # Initialize tracking variables BEFORE early return checks
        # Use shared balance if provided (for multi-symbol), otherwise use individual balance
        self.shared_balance = (
            shared_balance  # Store as instance variable for access in _generate_results
        )
        if shared_balance is not None:
            # For shared balance, track the starting balance for this symbol's run
            self.symbol_start_balance = shared_balance.get_total_balance()
            self.use_shared_balance = True
            # Use initial balance for position sizing to prevent unrealistic compounding
            self.base_balance_for_sizing = self.symbol_start_balance
            balance = shared_balance.get_available_balance()
        else:
            self.symbol_start_balance = self.initial_balance
            self.use_shared_balance = False
            # Use initial balance for position sizing to prevent unrealistic compounding
            self.base_balance_for_sizing = self.initial_balance
            balance = self.initial_balance

        # Filter by date range if provided
        original_len = len(df)
        original_start = df.index[0] if original_len > 0 else None
        original_end = df.index[-1] if original_len > 0 else None

        if start_date:
            start_dt = pd.to_datetime(start_date)
            df = df[df.index >= start_dt].copy()  # pyright: ignore[reportAssignmentType]
            self.logger.debug(
                f"After start_date filter ({start_date}): {len(df)} candles (was {original_len})"
            )
        if end_date:
            end_dt = pd.to_datetime(end_date)
            df = df[df.index <= end_dt].copy()  # pyright: ignore[reportAssignmentType]
            self.logger.debug(f"After end_date filter ({end_date}): {len(df)} candles")

        if len(df) < 100:
            if original_len > 0:
                self.logger.warning(
                    f"Insufficient data for backtest: {len(df)} candles after date filtering "
                    f"(original: {original_len} candles)"
                )
                if start_date or end_date:
                    self.logger.warning(
                        f"⚠️  Date range mismatch: Requested {start_date or 'start'} to {end_date or 'end'}, "
                        f"but available data is from {original_start} to {original_end}. "
                        f"Please adjust dates in config or fetch more days of history."
                    )
            else:
                self.logger.warning(
                    f"Insufficient data for backtest: {len(df)} candles"
                )
            return self._generate_results()
        position = None
        self.trades = []
        self.equity_curve = [{"timestamp": df.index[0], "balance": balance}]

        # Track statistics
        signals_generated = 0
        signals_passed_check = 0
        positions_created = 0
        positions_closed = 0

        # Pre-calculate ATR for trailing stop (if available)
        df_working = df.copy()
        if "atr" in self.indicators:
            atr_indicator = self.indicators["atr"]
            import numpy as np

            # Calculate ATR for all rows
            high_low = df_working["high"] - df_working["low"]
            high_close = np.abs(df_working["high"] - df_working["close"].shift())
            low_close = np.abs(df_working["low"] - df_working["close"].shift())
            ranges = pd.concat([high_low, high_close, low_close], axis=1)
            true_range = np.max(ranges, axis=1)
            atr = true_range.rolling(window=atr_indicator.period).mean()
            df_working["atr"] = atr
            df = df_working

        # Run through historical data - OPTIMIZED: no DataFrame copying
        for i in range(50, len(df)):  # Start after enough data for indicators
            # OPTIMIZED: Direct access instead of copying DataFrame
            current_price = float(df["close"].iloc[i])
            candle_open = float(df["open"].iloc[i])
            candle_high = float(df["high"].iloc[i])
            candle_low = float(df["low"].iloc[i])
            # Convert index value to Timestamp (handle both DatetimeIndex and regular index)
            index_val = df.index[i]
            timestamp = (
                pd.Timestamp(index_val)  # pyright: ignore[reportArgumentType]
                if not isinstance(index_val, pd.Timestamp)
                else index_val
            )

            # OPTIMIZED: Use view instead of copy (much faster)
            current_df = df.iloc[: i + 1]  # View, not copy

            # Check if we have an open position
            if position:
                # Update trailing stop loss and take profit (if enabled)
                # Get ATR for dynamic trailing distance (use pre-calculated if available)
                atr_value = None
                if "atr" in current_df.columns:
                    # Use pre-calculated ATR value
                    atr_value = (
                        float(current_df["atr"].iloc[-1])
                        if not pd.isna(current_df["atr"].iloc[-1])
                        else None
                    )
                elif "atr" in self.indicators:
                    # Fallback: calculate on the fly if not pre-calculated
                    atr_value = self.indicators["atr"].calculate(current_df)

                # Update highest/lowest price for trailing stop tracking
                if position["side"] == "long":
                    position["highest_price"] = max(
                        position.get("highest_price", position["entry_price"]),
                        current_price,
                    )
                else:  # short
                    position["lowest_price"] = min(
                        position.get("lowest_price", position["entry_price"]),
                        current_price,
                    )

                # Update trailing SL and TP
                new_stop_loss, new_take_profit = (
                    self.trailing_stop.update_stop_loss_and_take_profit(
                        position, current_price, atr_value
                    )
                )

                # Update position with new SL/TP if changed
                if new_stop_loss:
                    position["stop_loss"] = new_stop_loss
                    position["stop_loss_updated"] = (
                        timestamp.isoformat()
                        if hasattr(timestamp, "isoformat")
                        else str(timestamp)
                    )
                    self.logger.debug(
                        f"📈 Trailing SL updated: {position['symbol']} {position['side'].upper()} "
                        f"SL={new_stop_loss:.4f}"
                    )

                if new_take_profit:
                    position["take_profit"] = new_take_profit
                    position["take_profit_updated"] = (
                        timestamp.isoformat()
                        if hasattr(timestamp, "isoformat")
                        else str(timestamp)
                    )
                    self.logger.debug(
                        f"📈 Trailing TP updated: {position['symbol']} {position['side'].upper()} "
                        f"TP={new_take_profit:.4f}"
                    )

                # Check for leverage increase (after break-even is crossed, before partial profit)
                if self.leverage_increase_enabled and not position.get(
                    "leverage_increased", False
                ):
                    entry_price = position.get("entry_price", 0)
                    side = position.get("side", "long")
                    # Get current leverage from position, fallback to config if not set
                    current_leverage = position.get("leverage")
                    if current_leverage is None:
                        current_leverage = self.config.get("market", {}).get(
                            "leverage", 10
                        )

                    # Calculate current profit percentage
                    if entry_price > 0:
                        if side == "long":
                            profit_pct = (current_price - entry_price) / entry_price
                        else:  # short
                            profit_pct = (entry_price - current_price) / entry_price

                        # Check if profit has crossed the break-even threshold
                        if profit_pct >= self.leverage_increase_profit_pct:
                            # Calculate new leverage (multiply by configured factor, but cap at max)
                            new_leverage = min(
                                int(
                                    current_leverage * self.leverage_increase_multiplier
                                ),
                                self.max_leverage,
                            )

                            # Only increase if new leverage is higher
                            if new_leverage > current_leverage:
                                # Recalculate margin with new leverage for CURRENT position
                                # Higher leverage = less margin needed for same notional value
                                old_margin = position.get("margin_used", 0)
                                current_size = position.get("size", 0)
                                notional_value = position.get("notional_value", 0)
                                if notional_value == 0:
                                    notional_value = entry_price * current_size

                                # Calculate new margin needed for current position size
                                new_margin_for_current = notional_value / new_leverage
                                margin_released = old_margin - new_margin_for_current

                                # PYRAMIDING: Use released margin to ADD more contracts to the position
                                # This amplifies profits by increasing position size
                                # Calculate how many additional contracts we can buy with released margin
                                additional_notional = margin_released * new_leverage
                                additional_size = additional_notional / current_price

                                # Round additional size to reasonable precision (at least 4 decimals)
                                additional_size = round(additional_size, 4)

                                # Ensure we have a meaningful size increase (at least 1% of current size)
                                min_additional_size = (
                                    current_size * 0.01
                                )  # At least 1% increase
                                if additional_size < min_additional_size:
                                    # Too small to be meaningful, just update leverage without pyramiding
                                    position["leverage"] = new_leverage
                                    position["margin_used"] = new_margin_for_current
                                    position["leverage_increased"] = True
                                    position["leverage_increase_time"] = (
                                        timestamp.isoformat()
                                        if hasattr(timestamp, "isoformat")
                                        else str(timestamp)
                                    )

                                    # Release excess margin
                                    if (
                                        self.use_shared_balance
                                        and self.shared_balance is not None
                                    ):
                                        self.shared_balance.release_margin(
                                            symbol, margin_released, 0, is_partial=True
                                        )
                                        balance = (
                                            self.shared_balance.get_available_balance()
                                        )
                                    else:
                                        balance += margin_released

                                    leverage_time_str = timestamp.strftime(
                                        "%Y-%m-%d %H:%M:%S"
                                    )
                                    self.logger.info(
                                        f"📈 LEVERAGE INCREASED: {symbol} {side.upper()} - "
                                        f"{current_leverage}x → {new_leverage}x at {current_price:.4f} @ {leverage_time_str}, "
                                        f"Profit: {profit_pct * 100:.2f}%, "
                                        f"Additional size too small ({additional_size:.4f} < {min_additional_size:.4f}), margin released: ${margin_released:.2f}"
                                    )
                                elif additional_size > 0:
                                    # Calculate additional margin needed for new contracts
                                    # Note: additional_margin = margin_released (because additional_notional = margin_released * new_leverage)
                                    additional_margin = margin_released

                                    # The released margin is already available, so we can use it directly
                                    # No need to check balance - we're just reallocating the released margin
                                    if (
                                        self.use_shared_balance
                                        and self.shared_balance is not None
                                    ):
                                        # Lock the margin back (we're using the released margin for new contracts)
                                        self.shared_balance.lock_margin(
                                            symbol, additional_margin
                                        )
                                        balance = (
                                            self.shared_balance.get_available_balance()
                                        )
                                    else:
                                        # Individual balance - use the released margin
                                        balance -= additional_margin

                                    if additional_size > 0:
                                        # Update position: increase size and recalculate totals
                                        new_size = current_size + additional_size
                                        new_notional = (
                                            notional_value + additional_notional
                                        )
                                        new_total_margin = (
                                            new_margin_for_current + additional_margin
                                        )

                                        # Recalculate average entry price (weighted average)
                                        # Old position: current_size @ entry_price
                                        # New position: additional_size @ current_price
                                        total_cost_old = entry_price * current_size
                                        total_cost_new = current_price * additional_size
                                        new_entry_price = (
                                            total_cost_old + total_cost_new
                                        ) / new_size

                                        # Update position
                                        position["size"] = new_size
                                        position["entry_price"] = (
                                            new_entry_price  # Weighted average entry
                                        )
                                        position["notional_value"] = new_notional
                                        position["margin_used"] = new_total_margin
                                        position["leverage"] = new_leverage
                                        position["leverage_increased"] = True
                                        position["leverage_increase_time"] = (
                                            timestamp.isoformat()
                                            if hasattr(timestamp, "isoformat")
                                            else str(timestamp)
                                        )

                                        # Log leverage increase with pyramiding
                                        leverage_time_str = timestamp.strftime(
                                            "%Y-%m-%d %H:%M:%S"
                                        )
                                        self.logger.info(
                                            f"📈 LEVERAGE INCREASED + PYRAMIDED: {symbol} {side.upper()} - "
                                            f"{current_leverage}x → {new_leverage}x at {current_price:.4f} @ {leverage_time_str}, "
                                            f"Profit: {profit_pct * 100:.2f}%, "
                                            f"Added {additional_size:.4f} contracts (size: {current_size:.4f} → {new_size:.4f}), "
                                            f"Entry price: {entry_price:.4f} → {new_entry_price:.4f} (weighted avg), "
                                            f"Margin: ${old_margin:.2f} → ${new_total_margin:.2f}"
                                        )
                                    else:
                                        # Couldn't add more contracts, just update leverage
                                        position["leverage"] = new_leverage
                                        position["margin_used"] = new_margin_for_current
                                        position["leverage_increased"] = True
                                        position["leverage_increase_time"] = (
                                            timestamp.isoformat()
                                            if hasattr(timestamp, "isoformat")
                                            else str(timestamp)
                                        )

                                        # Release excess margin
                                        if (
                                            self.use_shared_balance
                                            and self.shared_balance is not None
                                        ):
                                            self.shared_balance.release_margin(
                                                symbol,
                                                margin_released,
                                                0,
                                                is_partial=True,
                                            )
                                            balance = self.shared_balance.get_available_balance()
                                        else:
                                            balance += margin_released

                                        leverage_time_str = timestamp.strftime(
                                            "%Y-%m-%d %H:%M:%S"
                                        )
                                        self.logger.info(
                                            f"📈 LEVERAGE INCREASED: {symbol} {side.upper()} - "
                                            f"{current_leverage}x → {new_leverage}x at {current_price:.4f} @ {leverage_time_str}, "
                                            f"Profit: {profit_pct * 100:.2f}%, "
                                            f"Insufficient balance to pyramid, margin released: ${margin_released:.2f}"
                                        )
                                else:
                                    # No margin released (shouldn't happen, but handle it)
                                    position["leverage"] = new_leverage
                                    position["leverage_increased"] = True
                                    position["leverage_increase_time"] = (
                                        timestamp.isoformat()
                                        if hasattr(timestamp, "isoformat")
                                        else str(timestamp)
                                    )

                # Check for partial profit taking (before checking exit conditions)
                should_take_partial, profit_pct = (
                    self.trailing_stop.should_take_partial_profit(
                        position, current_price
                    )
                )
                if should_take_partial and profit_pct is not None:
                    # Calculate partial close size
                    partial_size = (
                        position["size"] * self.trailing_stop.partial_profit_size
                    )
                    entry_price = position["entry_price"]
                    side = position["side"]

                    # Calculate P&L from partial close
                    if side == "long":
                        partial_pnl = (current_price - entry_price) * partial_size
                    else:  # short
                        partial_pnl = (entry_price - current_price) * partial_size

                    # Apply trading costs for partial close (entry + exit fees, slippage)
                    partial_notional = current_price * partial_size
                    partial_fees = (
                        self.trading_fee * 2
                    ) * partial_notional  # Entry + exit fees
                    partial_slippage = (
                        self.slippage * 2
                    ) * partial_notional  # Entry + exit slippage
                    partial_costs = partial_fees + partial_slippage
                    partial_net_pnl = partial_pnl - partial_costs

                    # Calculate partial margin to release (proportional to size closed)
                    partial_margin = (
                        position["margin_used"] * self.trailing_stop.partial_profit_size
                    )

                    # Update balance (release partial margin + add partial P&L)
                    if self.use_shared_balance and self.shared_balance is not None:
                        # Release partial margin and add partial P&L to shared balance
                        # Use is_partial=True to only release partial margin, not all
                        self.shared_balance.release_margin(
                            symbol, partial_margin, partial_net_pnl, is_partial=True
                        )
                        balance = (
                            self.shared_balance.get_available_balance()
                        )  # Update local balance for tracking
                    else:
                        # Individual balance
                        balance += partial_margin + partial_net_pnl

                    # Reduce position size, margin, and notional value proportionally
                    position["size"] = position["size"] - partial_size
                    position["margin_used"] = position["margin_used"] - partial_margin
                    position["notional_value"] = (
                        position["notional_value"] - partial_notional
                    )
                    position["partial_profit_taken"] = True

                    # Log partial profit taking
                    partial_time_str = timestamp.strftime("%Y-%m-%d %H:%M:%S")
                    self.logger.info(
                        f"💰 PARTIAL PROFIT: {symbol} {side.upper()} - Closed {self.trailing_stop.partial_profit_size * 100:.0f}% "
                        f"({partial_size:.4f}) at {current_price:.4f} @ {partial_time_str}, "
                        f"Profit: {profit_pct * 100:.2f}%, Gross P&L={partial_pnl:.2f} USDT, "
                        f"Costs={partial_costs:.2f} USDT, Net P&L={partial_net_pnl:.2f} USDT, "
                        f"Remaining size: {position['size']:.4f}"
                    )

                    # Get current leverage from position
                    current_leverage = position.get("leverage")
                    if current_leverage is None:
                        current_leverage = self.config.get("market", {}).get(
                            "leverage", 10
                        )

                    # Record partial profit trade
                    partial_trade = {
                        "symbol": symbol,
                        "side": side,
                        "entry_price": entry_price,
                        "exit_price": current_price,
                        "entry_time": position["entry_time"],
                        "exit_time": timestamp.isoformat()
                        if hasattr(timestamp, "isoformat")
                        else str(timestamp),
                        "size": partial_size,
                        "pnl": partial_net_pnl,
                        "pnl_gross": partial_pnl,
                        "fees": partial_fees,
                        "slippage": partial_slippage,
                        "total_costs": partial_costs,
                        "pnl_percent": profit_pct * 100,
                        "exit_reason": "partial_profit",
                        "notional_value": partial_notional,
                        "is_partial": True,  # Mark as partial trade
                        "leverage": current_leverage,  # Track leverage at time of partial profit
                        "confidence": position.get("confidence"),
                        "indicators": position.get("indicators"),
                        "reasons": position.get("reasons"),
                    }
                    self.trades.append(partial_trade)

                # Check exit conditions (using updated SL/TP)
                side = position["side"]
                stop_loss = position["stop_loss"]
                take_profit = position["take_profit"]

                exit_reason = None
                exit_price = None

                # Wick-aware exit check: use candle high/low to detect intrabar hits.
                # If both SL and TP are touched in the same candle, decide by which level
                # is closer to the candle open (heuristic for first-touch ordering).
                if side == "long":
                    hit_sl = candle_low <= stop_loss
                    hit_tp = candle_high >= take_profit

                    if hit_sl and hit_tp:
                        dist_sl = abs(candle_open - stop_loss)
                        dist_tp = abs(take_profit - candle_open)
                        if dist_sl <= dist_tp:
                            exit_reason, exit_price = "stop_loss", stop_loss
                        else:
                            exit_reason, exit_price = "take_profit", take_profit
                    elif hit_sl:
                        exit_reason, exit_price = "stop_loss", stop_loss
                    elif hit_tp:
                        exit_reason, exit_price = "take_profit", take_profit

                else:  # short
                    hit_sl = candle_high >= stop_loss
                    hit_tp = candle_low <= take_profit

                    if hit_sl and hit_tp:
                        dist_sl = abs(stop_loss - candle_open)
                        dist_tp = abs(candle_open - take_profit)
                        if dist_sl <= dist_tp:
                            exit_reason, exit_price = "stop_loss", stop_loss
                        else:
                            exit_reason, exit_price = "take_profit", take_profit
                    elif hit_sl:
                        exit_reason, exit_price = "stop_loss", stop_loss
                    elif hit_tp:
                        exit_reason, exit_price = "take_profit", take_profit

                if exit_reason and exit_price is not None:
                    # Close position
                    entry_price = position[
                        "entry_price"
                    ]  # May be weighted average if pyramided
                    size = position["size"]  # May be increased if pyramided
                    margin_used = position.get("margin_used", 0)
                    # Use stored notional_value if available (more accurate after pyramiding)
                    # Otherwise calculate from current entry_price and size
                    notional_value = position.get("notional_value")
                    if notional_value is None or notional_value == 0:
                        notional_value = entry_price * size

                    if side == "long":
                        pnl = (exit_price - entry_price) * size
                        pnl_pct = ((exit_price - entry_price) / entry_price) * 100
                    else:
                        pnl = (entry_price - exit_price) * size
                        pnl_pct = ((entry_price - exit_price) / entry_price) * 100

                    # Apply trading costs (fees + slippage)
                    total_fees = (self.trading_fee * 2) * notional_value
                    total_slippage = (self.slippage * 2) * notional_value
                    total_costs = total_fees + total_slippage
                    net_pnl = pnl - total_costs

                    # Return margin + Net P&L
                    if self.use_shared_balance and self.shared_balance is not None:
                        # Release margin and add P&L to shared balance
                        self.shared_balance.release_margin(symbol, margin_used, net_pnl)
                        balance = (
                            self.shared_balance.get_available_balance()
                        )  # Update local balance for tracking
                    else:
                        # Individual balance
                        balance += margin_used + net_pnl
                    positions_closed += 1

                    # Get final leverage from position (or default from config)
                    final_leverage = position.get("leverage")
                    if final_leverage is None:
                        final_leverage = self.config.get("market", {}).get(
                            "leverage", 10
                        )

                    trade = {
                        "symbol": symbol,
                        "side": side,
                        "entry_price": entry_price,
                        "exit_price": exit_price,
                        "entry_time": position["entry_time"],
                        "exit_time": timestamp.isoformat()
                        if hasattr(timestamp, "isoformat")
                        else str(timestamp),
                        "size": size,
                        "pnl": net_pnl,
                        "pnl_gross": pnl,
                        "fees": total_fees,
                        "slippage": total_slippage,
                        "total_costs": total_costs,
                        "pnl_percent": pnl_pct,
                        "exit_reason": exit_reason,
                        "notional_value": notional_value,  # Add notional value for analysis
                        "final_leverage": final_leverage,  # Track final leverage used
                        "leverage_increased": position.get(
                            "leverage_increased", False
                        ),  # Track if leverage was increased
                        "confidence": position.get("confidence"),
                        "indicators": position.get("indicators"),
                        "reasons": position.get("reasons"),
                    }

                    self.trades.append(trade)
                    # Format timestamp for display
                    exit_time_str = timestamp.strftime("%Y-%m-%d %H:%M:%S")
                    entry_time_str = pd.Timestamp(position["entry_time"]).strftime(  # pyright: ignore[reportAttributeAccessIssue]
                        "%Y-%m-%d %H:%M:%S"
                    )
                    self.logger.info(
                        f"🔴 CLOSED {side.upper()} position: Entry={entry_price:.4f} @ {entry_time_str}, "
                        f"Exit={exit_price:.4f} @ {exit_time_str}, Reason={exit_reason}, "
                        f"Gross P&L={pnl:.2f} USDT, Costs={total_costs:.2f} USDT, "
                        f"Net P&L={net_pnl:.2f} USDT ({pnl_pct:+.2f}%)"
                    )
                    # Clear tested level when position closes (before setting position to None)
                    if symbol in self.tested_levels:
                        # Find the level that was used for this position
                        volume_profile = position.get("indicators", {})
                        if isinstance(volume_profile, dict):
                            touch_level = volume_profile.get("touch_level")
                            touch_price = volume_profile.get("touch_price")
                            if touch_level and touch_price is not None:
                                level_key = (touch_level, float(touch_price))
                                if level_key in self.tested_levels[symbol]:
                                    del self.tested_levels[symbol][level_key]
                                    self.logger.debug(
                                        f"[{symbol}] 🧹 Cleared tested level: {touch_level} @ {touch_price:.6f}"
                                    )
                    position = None

            # Look for new entry signals - OPTIMIZED: only analyze when no position
            if not position:
                # Generate signal using volume profile strategy
                # The strategy expects df_analysis and df_execution (both same for 15m)
                signal_dict = None
                try:
                    # Run async generate_signal in sync context
                    # Check if there's a running event loop
                    try:
                        # This will raise RuntimeError if no loop is running
                        running_loop = asyncio.get_running_loop()
                        # Loop is running - run in a separate thread with new event loop
                        import concurrent.futures
                        import threading

                        future = concurrent.futures.Future()

                        def run_in_thread():
                            """Run the coroutine in a new event loop in a separate thread."""
                            new_loop = asyncio.new_event_loop()
                            asyncio.set_event_loop(new_loop)
                            try:
                                result = new_loop.run_until_complete(
                                    self.strategy.generate_signal(
                                        symbol, current_df, current_df, current_df
                                    )
                                )
                                future.set_result(result)
                            except Exception as e:
                                future.set_exception(e)
                            finally:
                                new_loop.close()

                        thread = threading.Thread(target=run_in_thread, daemon=True)
                        thread.start()
                        thread.join(timeout=30)  # 30 second timeout

                        if future.done():
                            signal_dict = future.result()
                        else:
                            self.logger.warning("Signal generation timed out")
                    except RuntimeError:
                        # No running loop - we can safely create and run a new one
                        new_loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(new_loop)
                        try:
                            signal_dict = new_loop.run_until_complete(
                                self.strategy.generate_signal(
                                    symbol, current_df, current_df, current_df
                                )
                            )
                        finally:
                            new_loop.close()
                            asyncio.set_event_loop(None)
                except Exception as e:
                    self.logger.debug(f"Error generating signal: {e}")

                # Enter trade if we have a confirmed signal
                if signal_dict:
                    signals_generated += 1
                    signals_passed_check += 1

                    # Extract signal data from dict
                    entry_price_raw = signal_dict.get("entry_price")
                    stop_loss_raw = signal_dict.get("stop_loss")
                    take_profit_raw = signal_dict.get("take_profit")
                    side_raw = signal_dict.get("side")

                    # Type check and validation
                    if (
                        entry_price_raw is None
                        or stop_loss_raw is None
                        or take_profit_raw is None
                        or side_raw is None
                    ):
                        self.logger.warning(f"❌ Incomplete signal data for {symbol}")
                        continue

                    # Ensure types are correct (now we know they're not None)
                    assert entry_price_raw is not None
                    assert stop_loss_raw is not None
                    assert take_profit_raw is not None
                    assert side_raw is not None
                    entry_price: float = float(entry_price_raw)
                    stop_loss: float = float(stop_loss_raw)
                    take_profit: float = float(take_profit_raw)
                    side: str = str(side_raw)

                    # Check if this level has already been tested (prevent multiple entries at same VAL/VAH)
                    volume_profile = signal_dict.get("volume_profile", {})
                    touch_level = volume_profile.get("touch_level")  # "VAL" or "VAH"
                    touch_price = volume_profile.get("touch_price")

                    if touch_level and touch_price is not None:
                        # Initialize symbol dict if needed
                        if symbol not in self.tested_levels:
                            self.tested_levels[symbol] = {}

                        level_key = (touch_level, float(touch_price))

                        # Check if this level was already tested
                        if level_key in self.tested_levels[symbol]:
                            self.logger.info(
                                f"[{symbol}] ❌ Skipping entry: {touch_level} @ {touch_price:.6f} "
                                f"was already tested. Waiting for trade to close before re-entering at this level."
                            )
                            continue  # Skip this signal

                        # Mark level as tested
                        self.tested_levels[symbol][level_key] = True
                        self.logger.debug(
                            f"[{symbol}] ✅ Marked level as tested: {touch_level} @ {touch_price:.6f}"
                        )

                    # Calculate position size
                    # For backtesting: Use USDT directly since prices are in USDT
                    # This avoids currency conversion issues - percentages work the same regardless
                    # IMPORTANT: Use base_balance_for_sizing instead of current balance to prevent
                    # unrealistic compounding. This ensures position sizes are based on initial balance,
                    # making backtest results more realistic and comparable.
                    position_data = self.risk_manager.calculate_position_size(
                        self.base_balance_for_sizing,  # Use fixed base balance for sizing
                        entry_price,
                        stop_loss,
                        side,
                        currency=self.backtest_currency,  # Use configured currency (default USDT for backtesting)
                    )

                    # Validate position size is valid
                    if position_data["size"] <= 0:
                        self.logger.warning(
                            f"❌ Invalid position size: {position_data['size']}"
                        )
                        continue

                    # Validate risk parameters (SL, TP, RRR) before entering trade
                    is_valid, error_msg = self.risk_manager.validate_risk_parameters(
                        entry_price,
                        stop_loss,
                        take_profit,
                        side,
                    )
                    if not is_valid:
                        self.logger.warning(
                            f"❌ Risk validation failed for {symbol}: {error_msg}. Skipping trade entry."
                        )
                        continue

                    # For futures trading, margin is much less than notional value
                    # Calculate required margin (typically 1-5% of notional for futures)
                    initial_leverage = self.config.get("market", {}).get(
                        "leverage", 10
                    )  # Default 10x leverage (initial leverage)
                    notional_value = entry_price * position_data["size"]
                    required_margin = (
                        notional_value / initial_leverage
                    )  # Margin = Notional / Leverage

                    # Check if margin is available (using shared balance if provided)
                    if self.use_shared_balance and self.shared_balance is not None:
                        # Use shared balance manager to lock margin
                        if self.shared_balance.lock_margin(symbol, required_margin):
                            balance = (
                                self.shared_balance.get_available_balance()
                            )  # Update local balance for tracking
                            position = {
                                "symbol": symbol,
                                "side": side,
                                "entry_price": entry_price,
                                "entry_time": timestamp.isoformat(),
                                "size": position_data["size"],
                                "stop_loss": stop_loss,
                                "take_profit": take_profit,
                                "margin_used": required_margin,
                                "notional_value": notional_value,
                                "leverage": initial_leverage,  # Track current leverage
                                "leverage_increased": False,  # Track if leverage was increased
                                "highest_price": entry_price,  # Track highest price for trailing SL (long)
                                "lowest_price": entry_price,  # Track lowest price for trailing SL (short)
                                "indicators": signal_dict.get("volume_profile", {}),
                                "confidence": signal_dict.get("confidence", 0.5),
                                "reasons": [
                                    f"Volume Profile: {signal_dict.get('signal_type', 'unknown')}"
                                ],
                            }
                            positions_created += 1
                            # Format timestamp for display
                            entry_time_str = timestamp.strftime("%Y-%m-%d %H:%M:%S")
                            self.logger.info(
                                f"✅ ENTERED {side.upper()} position at {entry_price:.4f} @ {entry_time_str} (size: {position_data['size']:.4f}, margin: ${required_margin:.2f}, leverage: {initial_leverage}x, SL: {stop_loss:.4f}, TP: {take_profit:.4f})"
                            )
                        else:
                            # Insufficient balance in shared pool
                            available = self.shared_balance.get_available_balance()
                            self.logger.warning(
                                f"❌ Insufficient shared balance for {symbol}: need ${required_margin:.2f}, have ${available:.2f}"
                            )
                    else:
                        # Individual balance (single symbol backtesting)
                        if required_margin <= balance:
                            # Lock up margin (deduct from available balance)
                            balance -= required_margin

                            position = {
                                "symbol": symbol,
                                "side": side,
                                "entry_price": entry_price,
                                "entry_time": timestamp.isoformat(),
                                "size": position_data["size"],
                                "stop_loss": stop_loss,
                                "take_profit": take_profit,
                                "margin_used": required_margin,
                                "notional_value": notional_value,
                                "leverage": initial_leverage,  # Track current leverage
                                "leverage_increased": False,  # Track if leverage was increased
                                "highest_price": entry_price,  # Track highest price for trailing SL (long)
                                "lowest_price": entry_price,  # Track lowest price for trailing SL (short)
                                "indicators": signal_dict.get("volume_profile", {}),
                                "confidence": signal_dict.get("confidence", 0.5),
                                "reasons": [
                                    f"Volume Profile: {signal_dict.get('signal_type', 'unknown')}"
                                ],
                            }
                            positions_created += 1
                            # Format timestamp for display
                            entry_time_str = timestamp.strftime("%Y-%m-%d %H:%M:%S")
                            self.logger.info(
                                f"✅ ENTERED {side.upper()} position at {entry_price:.4f} @ {entry_time_str} (size: {position_data['size']:.4f}, margin: ${required_margin:.2f}, leverage: {initial_leverage}x, SL: {stop_loss:.4f}, TP: {take_profit:.4f})"
                            )
                        else:
                            self.logger.warning(
                                f"❌ Insufficient balance: need ${required_margin:.2f}, have ${balance:.2f}"
                            )

            # Update equity curve (use total balance from shared balance if available)
            if self.use_shared_balance and self.shared_balance is not None:
                current_equity = self.shared_balance.get_total_balance()
            else:
                current_equity = balance

            # Add unrealized P&L from open position (applies to both shared and non-shared modes)
            if position:
                # Calculate unrealized P&L
                entry_price = position["entry_price"]
                size = position["size"]
                side = position["side"]

                if side == "long":
                    unrealized_pnl = (current_price - entry_price) * size
                else:
                    unrealized_pnl = (entry_price - current_price) * size

                current_equity += unrealized_pnl

            self.equity_curve.append(
                {"timestamp": timestamp, "balance": current_equity}
            )

        # Close any open position at end
        if position:
            final_price = float(df["close"].iloc[-1])
            entry_price = position["entry_price"]
            size = position["size"]
            side = position["side"]
            margin_used = position.get("margin_used", 0)
            notional_value = position.get("notional_value", entry_price * size)

            if side == "long":
                pnl = (final_price - entry_price) * size
                pnl_pct = ((final_price - entry_price) / entry_price) * 100
            else:
                pnl = (entry_price - final_price) * size
                pnl_pct = ((entry_price - final_price) / entry_price) * 100

            # Apply trading costs
            total_fees = (self.trading_fee * 2) * notional_value
            total_slippage = (self.slippage * 2) * notional_value
            total_costs = total_fees + total_slippage
            net_pnl = pnl - total_costs

            # Return margin + Net P&L
            if self.use_shared_balance and self.shared_balance is not None:
                # Release margin and add P&L to shared balance
                self.shared_balance.release_margin(symbol, margin_used, net_pnl)
                balance = (
                    self.shared_balance.get_available_balance()
                )  # Update local balance for tracking
            else:
                # Individual balance
                balance += margin_used + net_pnl
            positions_closed += 1

            # Convert final timestamp for display and storage
            final_index_val = df.index[-1]
            final_timestamp = (
                pd.Timestamp(final_index_val)  # pyright: ignore[reportArgumentType]
                if not isinstance(final_index_val, pd.Timestamp)
                else final_index_val
            )

            trade = {
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "exit_price": final_price,
                "entry_time": position["entry_time"],
                "exit_time": final_timestamp.isoformat()
                if hasattr(final_timestamp, "isoformat")
                else str(final_timestamp),
                "size": size,
                "pnl": net_pnl,  # Net P&L after fees
                "pnl_gross": pnl,  # Gross P&L before fees
                "fees": total_fees,
                "slippage": total_slippage,
                "total_costs": total_costs,
                "pnl_percent": pnl_pct,
                "exit_reason": "end_of_data",
                "notional_value": notional_value,  # Add notional value for analysis
            }

            self.trades.append(trade)
            # Format timestamps for display
            entry_time_str = pd.Timestamp(position["entry_time"]).strftime(  # pyright: ignore[reportAttributeAccessIssue]
                "%Y-%m-%d %H:%M:%S"
            )
            exit_time_str = final_timestamp.strftime("%Y-%m-%d %H:%M:%S")
            self.logger.info(
                f"🔴 CLOSED {side.upper()} position at end: Entry={entry_price:.4f} @ {entry_time_str}, Exit={final_price:.4f} @ {exit_time_str}, Gross P&L={pnl:.2f} USDT, Costs={total_costs:.2f} USDT, Net P&L={net_pnl:.2f} USDT ({pnl_pct:+.2f}%)"
            )

            # Clear tested level when position closes at end
            if symbol in self.tested_levels:
                volume_profile = position.get("indicators", {})
                if isinstance(volume_profile, dict):
                    touch_level = volume_profile.get("touch_level")
                    touch_price = volume_profile.get("touch_price")
                    if touch_level and touch_price is not None:
                        level_key = (touch_level, float(touch_price))
                        if level_key in self.tested_levels[symbol]:
                            del self.tested_levels[symbol][level_key]
                            self.logger.debug(
                                f"[{symbol}] 🧹 Cleared tested level at end: {touch_level} @ {touch_price:.6f}"
                            )

        # Store final balance for results calculation
        if self.use_shared_balance and self.shared_balance is not None:
            self.final_balance = self.shared_balance.get_total_balance()
        else:
            self.final_balance = balance

        # Log statistics
        self.logger.info("\n📊 Backtest Statistics:")
        self.logger.info(f"   Signals generated: {signals_generated}")
        self.logger.info(f"   Signals passed check: {signals_passed_check}")
        self.logger.info(f"   Positions created: {positions_created}")
        self.logger.info(f"   Positions closed: {positions_closed}")
        self.logger.info(f"   Total trades: {len(self.trades)}")
        self.logger.info(f"   Final balance: ${self.final_balance:,.2f}")

        return self._generate_results()

    def _generate_results(self) -> dict:
        """Generate backtest results summary."""
        if not self.trades:
            # Determine initial balance for reporting
            if self.use_shared_balance and self.shared_balance is not None:
                reported_initial_balance = self.symbol_start_balance
            else:
                reported_initial_balance = self.initial_balance

            return {
                "total_trades": 0,
                "winning_trades": 0,
                "losing_trades": 0,
                "win_rate": 0,
                "total_pnl": 0,
                "initial_balance": reported_initial_balance,  # Add initial balance for reporting
                "final_balance": reported_initial_balance,  # No trades, so final = initial
                "return_percent": 0,
                "max_drawdown": 0,
                "avg_win": 0,
                "avg_loss": 0,
                "profit_factor": 0,
            }

        winning_trades = [t for t in self.trades if t["pnl"] > 0]
        losing_trades = [t for t in self.trades if t["pnl"] < 0]

        total_pnl = sum(t["pnl"] for t in self.trades)
        # Use the actual tracked final balance (set at end of run method)
        # This is more accurate than recalculating from initial + total_pnl because:
        # 1. It accounts for margin locking/unlocking correctly
        # 2. It handles partial profit taking correctly
        # 3. It matches the actual balance tracking throughout the backtest
        if hasattr(self, "final_balance"):
            final_balance = self.final_balance
        else:
            # Fallback: calculate from initial + P&L (shouldn't happen, but safe fallback)
            if self.use_shared_balance and self.shared_balance is not None:
                final_balance = self.shared_balance.get_total_balance()
            else:
                final_balance = self.initial_balance + total_pnl

        # Use the balance at the start of this symbol's run for return calculation
        if self.use_shared_balance and self.shared_balance is not None:
            initial_for_return = self.symbol_start_balance
        else:
            initial_for_return = self.initial_balance

        # Debug: Verify balance calculation matches
        # For correct calculation: initial balance + sum of all trade P&Ls should equal final balance
        # (margin is already accounted for in the balance tracking)
        calculated_balance = initial_for_return + total_pnl
        difference = abs(final_balance - calculated_balance)
        if difference > 0.01:  # Allow small floating point differences
            self.logger.error(
                f"❌ CRITICAL: Balance mismatch detected! "
                f"Tracked final balance=${final_balance:,.2f} vs "
                f"Calculated (initial + total_pnl)=${calculated_balance:,.2f}. "
                f"Difference: ${difference:,.2f}. "
                f"This indicates a bug in balance tracking. "
                f"Using calculated balance (initial + total_pnl) for accuracy."
            )
            # Use calculated balance instead of tracked balance if there's a mismatch
            final_balance = calculated_balance
        else:
            self.logger.debug(
                f"✅ Balance verification: Tracked=${final_balance:,.2f}, "
                f"Calculated=${calculated_balance:,.2f}, Difference=${difference:.2f}"
            )
        return_pct = (
            ((final_balance - initial_for_return) / initial_for_return) * 100
            if initial_for_return > 0
            else 0
        )

        win_rate = (len(winning_trades) / len(self.trades)) * 100 if self.trades else 0

        avg_win = (
            sum(t["pnl"] for t in winning_trades) / len(winning_trades)
            if winning_trades
            else 0
        )
        avg_loss = (
            abs(sum(t["pnl"] for t in losing_trades) / len(losing_trades))
            if losing_trades
            else 0
        )

        profit_factor = (
            (
                sum(t["pnl"] for t in winning_trades)
                / abs(sum(t["pnl"] for t in losing_trades))
            )
            if losing_trades and sum(t["pnl"] for t in losing_trades) != 0
            else 0
        )

        # Calculate max drawdown
        max_equity = self.initial_balance
        max_drawdown = 0
        for point in self.equity_curve:
            if point["balance"] > max_equity:
                max_equity = point["balance"]
            drawdown = (max_equity - point["balance"]) / max_equity * 100
            if drawdown > max_drawdown:
                max_drawdown = drawdown

        # Determine initial balance for reporting
        # For shared balance mode, use the balance at the start of this symbol's run
        # For individual mode, use the configured initial balance
        if self.use_shared_balance and self.shared_balance is not None:
            reported_initial_balance = self.symbol_start_balance
        else:
            reported_initial_balance = self.initial_balance

        return {
            "total_trades": len(self.trades),
            "winning_trades": len(winning_trades),
            "losing_trades": len(losing_trades),
            "win_rate": win_rate,
            "total_pnl": total_pnl,
            "initial_balance": reported_initial_balance,  # Add initial balance for reporting
            "final_balance": final_balance,
            "return_percent": return_pct,
            "max_drawdown": max_drawdown,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "profit_factor": profit_factor,
            "trades": self.trades,
        }
