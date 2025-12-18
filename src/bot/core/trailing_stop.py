from typing import Optional, Dict, Tuple


class TrailingStopManager:
    """Manages trailing stop loss and take profit for open positions."""

    def __init__(self, config: dict, logger):
        self.config = config
        self.logger = logger
        self.risk_config = config.get("risk_management", {})
        self.trailing_config = config.get("trailing_stop", {})

        # Trailing stop settings
        self.enabled = self.trailing_config.get("enabled", True)
        self.activation_profit_pct = self.trailing_config.get(
            "activation_profit_pct", 0.005
        )  # 0.5% profit to activate
        self.trailing_distance_pct = self.trailing_config.get(
            "trailing_distance_pct", 0.004
        )  # 0.4% trailing distance
        self.min_trailing_distance_pct = self.trailing_config.get(
            "min_trailing_distance_pct", 0.002
        )  # 0.2% minimum
        self.max_trailing_distance_pct = self.trailing_config.get(
            "max_trailing_distance_pct", 0.008
        )  # 0.8% maximum

        # Trailing take profit settings
        self.trailing_tp_enabled = self.trailing_config.get(
            "trailing_tp_enabled", True
        )  # Enable trailing TP
        self.tp_trailing_distance_pct = self.trailing_config.get(
            "tp_trailing_distance_pct", 0.006
        )  # 0.6% trailing distance for TP
        self.tp_min_distance_pct = self.trailing_config.get(
            "tp_min_distance_pct", 0.003
        )  # 0.3% minimum
        self.tp_max_distance_pct = self.trailing_config.get(
            "tp_max_distance_pct", 0.012
        )  # 1.2% maximum
        self.tp_activation_profit_pct = self.trailing_config.get(
            "tp_activation_profit_pct", 0.008
        )  # Start trailing TP at 0.8% profit

        # Break-even settings
        self.break_even_enabled = self.trailing_config.get("break_even_enabled", True)
        self.break_even_profit_pct = self.trailing_config.get(
            "break_even_profit_pct", 0.01
        )  # 1% profit to move to break-even

        # Partial profit taking
        self.partial_profit_enabled = self.trailing_config.get(
            "partial_profit_enabled", False
        )
        self.partial_profit_pct = self.trailing_config.get(
            "partial_profit_pct", 0.008
        )  # Take 50% profit at 0.8%
        self.partial_profit_size = self.trailing_config.get(
            "partial_profit_size", 0.5
        )  # 50% of position

    def _get_price_precision(self, price: float) -> int:
        """
        Determine the number of decimal places for price rounding based on price range.
        Uses same logic as CoinDCX API requirements and tp_sl_manager.

        Args:
            price: Current price to determine precision

        Returns:
            Number of decimal places (1, 2, 3, 4, or 5)
        """
        if price < 0.01:
            return 5  # Very low prices: 0.00001
        elif price < 0.1:
            return 4  # Low prices: 0.0001
        elif price < 1.0:
            return 4  # Sub-dollar prices: 0.0001 (increased from 3 to preserve precision like 0.1348)
        elif price < 10.0:
            return 2  # Single digit prices: 0.01
        elif price < 100.0:
            return 2  # Double digit prices: 0.01
        else:
            return 1  # High prices: 0.1

    def update_stop_loss_and_take_profit(
        self,
        position: Dict,
        current_price: float,
        atr_value: Optional[float] = None,
    ) -> Tuple[Optional[float], Optional[float]]:
        """
        Update both stop loss and take profit based on trailing logic.

        Args:
            position: Position dictionary with entry_price, side, stop_loss, take_profit, etc.
            current_price: Current market price
            atr_value: Optional ATR value for dynamic trailing distance

        Returns:
            (new_stop_loss, new_take_profit) - both can be None if no update needed
        """
        new_sl = None
        new_tp = None

        if not self.enabled:
            return new_sl, new_tp

        side = position["side"]
        entry_price = position["entry_price"]
        current_sl = position["stop_loss"]
        current_tp = position["take_profit"]

        # Calculate current profit
        if side == "long":
            profit_pct = (current_price - entry_price) / entry_price
            is_profitable = current_price > entry_price
        else:  # short
            profit_pct = (entry_price - current_price) / entry_price
            is_profitable = current_price < entry_price

        # ========== TRAILING STOP LOSS LOGIC ==========
        # Check if we should move to break-even
        if (
            self.break_even_enabled
            and is_profitable
            and profit_pct >= self.break_even_profit_pct
        ):
            # Move stop loss to break-even (entry price)
            if side == "long":
                new_sl = entry_price * 1.001  # Slightly above entry for safety
            else:
                new_sl = entry_price * 0.999  # Slightly below entry for safety

            # Round to appropriate precision based on price
            sl_precision = self._get_price_precision(new_sl)
            new_sl = round(new_sl, sl_precision)

            # Only update if new SL is better than current
            if (side == "long" and new_sl > current_sl) or (
                side == "short" and new_sl < current_sl
            ):
                self.logger.debug(
                    f"Moving {position['symbol']} {side.upper()} to break-even: "
                    f"SL={new_sl:.4f} (profit: {profit_pct * 100:.2f}%)"
                )
            else:
                new_sl = None  # Don't update if not better

        # Check if trailing stop should activate
        if is_profitable and profit_pct >= self.activation_profit_pct:
            # Calculate trailing distance (use ATR if available, otherwise use percentage)
            if atr_value and entry_price:
                # Use 1.5x ATR as trailing distance
                trailing_distance = (atr_value * 1.5) / entry_price
                trailing_distance = max(
                    self.min_trailing_distance_pct,
                    min(self.max_trailing_distance_pct, trailing_distance),
                )
            else:
                trailing_distance = self.trailing_distance_pct

            # Calculate new trailing stop loss
            # IMPORTANT: Trailing SL only moves in favorable direction, NEVER reverses
            # When price moves in favor → SL moves up (long) or down (short)
            # When price reverses → SL STAYS PUT (locked in profit)
            if side == "long":
                # For longs: SL trails below current price
                candidate_sl = current_price * (1 - trailing_distance)
                # Round to appropriate precision based on price
                sl_precision = self._get_price_precision(candidate_sl)
                candidate_sl = round(candidate_sl, sl_precision)
                # CRITICAL: Only move SL up, never down (protects against reversals)
                # If price reverses, candidate_sl will be < current_sl, so SL stays at highest point
                if candidate_sl > current_sl:
                    new_sl = candidate_sl
            else:  # short
                # For shorts: SL trails above current price
                candidate_sl = current_price * (1 + trailing_distance)
                # Round to appropriate precision based on price
                sl_precision = self._get_price_precision(candidate_sl)
                candidate_sl = round(candidate_sl, sl_precision)
                # CRITICAL: Only move SL down, never up (protects against reversals)
                # If price reverses, candidate_sl will be > current_sl, so SL stays at lowest point
                if candidate_sl < current_sl:
                    new_sl = candidate_sl

        # ========== TRAILING TAKE PROFIT LOGIC ==========
        if (
            self.trailing_tp_enabled
            and is_profitable
            and profit_pct >= self.tp_activation_profit_pct
        ):
            # Calculate trailing distance for TP (use ATR if available)
            if atr_value and entry_price:
                # Use 2x ATR as trailing distance for TP (wider than SL)
                tp_trailing_distance = (atr_value * 2.0) / entry_price
                tp_trailing_distance = max(
                    self.tp_min_distance_pct,
                    min(self.tp_max_distance_pct, tp_trailing_distance),
                )
            else:
                tp_trailing_distance = self.tp_trailing_distance_pct

            # Calculate new trailing take profit
            # IMPORTANT: Trailing TP only moves in favorable direction, NEVER reverses
            # When price moves in favor → TP moves up (long) or down (short)
            # When price reverses → TP STAYS PUT (allows profits to run)
            if side == "long":
                # For longs: TP trails above current price (moves up with price)
                candidate_tp = current_price * (1 + tp_trailing_distance)
                # Round to appropriate precision based on price
                tp_precision = self._get_price_precision(candidate_tp)
                candidate_tp = round(candidate_tp, tp_precision)
                # CRITICAL: Only move TP up, never down (protects against reversals)
                # If price reverses, candidate_tp will be < current_tp, so TP stays at highest point
                if candidate_tp > current_tp:
                    new_tp = candidate_tp
                    self.logger.debug(
                        f"Trailing TP updated for {position['symbol']} LONG: "
                        f"{current_tp:.4f} → {new_tp:.4f} (profit: {profit_pct * 100:.2f}%)"
                    )
            else:  # short
                # For shorts: TP trails below current price (moves down with price)
                candidate_tp = current_price * (1 - tp_trailing_distance)
                # Round to appropriate precision based on price
                tp_precision = self._get_price_precision(candidate_tp)
                candidate_tp = round(candidate_tp, tp_precision)
                # CRITICAL: Only move TP down, never up (protects against reversals)
                # If price reverses, candidate_tp will be > current_tp, so TP stays at lowest point
                if candidate_tp < current_tp:
                    new_tp = candidate_tp
                    self.logger.debug(
                        f"Trailing TP updated for {position['symbol']} SHORT: "
                        f"{current_tp:.4f} → {new_tp:.4f} (profit: {profit_pct * 100:.2f}%)"
                    )

        # Log SL update if changed
        if new_sl and new_sl != current_sl:
            self.logger.debug(
                f"Trailing stop updated for {position['symbol']} {side.upper()}: "
                f"SL={current_sl:.4f} → {new_sl:.4f} (profit: {profit_pct * 100:.2f}%)"
            )

        return new_sl, new_tp

    def update_stop_loss(
        self,
        position: Dict,
        current_price: float,
        atr_value: Optional[float] = None,
    ) -> Optional[float]:
        """
        Update stop loss based on trailing stop logic (legacy method for compatibility).

        Args:
            position: Position dictionary with entry_price, side, stop_loss, etc.
            current_price: Current market price
            atr_value: Optional ATR value for dynamic trailing distance

        Returns:
            New stop loss price if updated, None otherwise
        """
        new_sl, _ = self.update_stop_loss_and_take_profit(
            position, current_price, atr_value
        )
        return new_sl

    def should_take_partial_profit(
        self,
        position: Dict,
        current_price: float,
    ) -> tuple[bool, Optional[float]]:
        """
        Check if we should take partial profit.

        Returns:
            (should_take, profit_percentage)
        """
        if not self.partial_profit_enabled:
            return False, None

        side = position["side"]
        entry_price = position["entry_price"]

        # Check if already took partial profit
        if position.get("partial_profit_taken", False):
            return False, None

        # Calculate current profit
        if side == "long":
            profit_pct = (current_price - entry_price) / entry_price
        else:  # short
            profit_pct = (entry_price - current_price) / entry_price

        # Check if we hit partial profit target
        if profit_pct >= self.partial_profit_pct:
            return True, profit_pct

        return False, None
