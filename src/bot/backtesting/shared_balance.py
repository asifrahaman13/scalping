class SharedBalance:
    """Manages shared balance across multiple symbols in backtesting."""

    def __init__(self, initial_balance: float, logger):
        self.initial_balance = initial_balance
        self.available_balance = initial_balance
        self.locked_margin = {}  # symbol -> locked margin amount
        self.logger = logger

    def lock_margin(self, symbol: str, margin: float) -> bool:
        """
        Lock margin for a position.

        Args:
            symbol: Trading symbol
            margin: Margin amount to lock

        Returns:
            True if margin was locked, False if insufficient balance
        """
        if margin <= self.available_balance:
            self.available_balance -= margin
            self.locked_margin[symbol] = margin
            self.logger.debug(
                f"🔒 Locked ${margin:.2f} margin for {symbol}. "
                f"Available: ${self.available_balance:.2f}"
            )
            return True
        else:
            self.logger.debug(
                f"❌ Insufficient balance for {symbol}: "
                f"need ${margin:.2f}, have ${self.available_balance:.2f}"
            )
            return False

    def release_margin(
        self, symbol: str, margin: float, pnl: float = 0.0, is_partial: bool = False
    ):
        """
        Release margin and add P&L to available balance.

        Args:
            symbol: Trading symbol
            margin: Margin amount to release
            pnl: Net P&L from the trade (can be negative)
            is_partial: If True, only release partial margin (for partial profit taking)
        """
        if symbol in self.locked_margin:
            if is_partial:
                # Partial release: reduce locked margin, don't remove from dict
                current_locked = self.locked_margin[symbol]
                if margin > current_locked:
                    self.logger.warning(
                        f"⚠️  Trying to release ${margin:.2f} but only ${current_locked:.2f} locked for {symbol}. "
                        f"Releasing all locked margin."
                    )
                    released = self.locked_margin.pop(symbol)
                else:
                    # Reduce locked margin by partial amount
                    self.locked_margin[symbol] = current_locked - margin
                    released = margin
                # Return partial margin + P&L to available balance
                self.available_balance += released + pnl
                self.logger.debug(
                    f"🔓 Partially released ${released:.2f} margin for {symbol} "
                    f"(remaining locked: ${self.locked_margin.get(symbol, 0):.2f}), "
                    f"P&L: ${pnl:+.2f}. Available: ${self.available_balance:.2f}"
                )
            else:
                # Full release: remove from dict
                released = self.locked_margin.pop(symbol)
                # Return margin + P&L to available balance
                self.available_balance += released + pnl
                self.logger.debug(
                    f"🔓 Released ${released:.2f} margin for {symbol}, "
                    f"P&L: ${pnl:+.2f}. Available: ${self.available_balance:.2f}"
                )
        else:
            # Margin not found (shouldn't happen, but handle gracefully)
            self.available_balance += margin + pnl
            self.logger.warning(
                f"⚠️  Margin for {symbol} not found in locked_margin, "
                f"but releasing ${margin:.2f} anyway"
            )

    def get_available_balance(self) -> float:
        """Get current available balance."""
        return self.available_balance

    def get_total_balance(self) -> float:
        """Get total balance (available + locked)."""
        total_locked = sum(self.locked_margin.values())
        return self.available_balance + total_locked

    def has_position(self, symbol: str) -> bool:
        """Check if symbol has locked margin (open position)."""
        return symbol in self.locked_margin

    def get_locked_margin(self, symbol: str) -> float:
        """Get locked margin for a symbol."""
        return self.locked_margin.get(symbol, 0.0)
