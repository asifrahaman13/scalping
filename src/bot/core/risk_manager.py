"""Risk management for position sizing and risk validation."""

from typing import Optional, Tuple


class RiskManager:
    """Manages risk calculations and position sizing."""

    def __init__(self, config: dict):
        self.config = config
        risk_config = config.get("risk_management", {})
        trading_config = config.get("trading", {})

        # Risk parameters
        self.risk_per_trade = trading_config.get("risk_per_trade", 0.01)  # 1% default
        self.stop_loss_percent = risk_config.get("stop_loss_percent", 0.005)  # 0.5%
        self.take_profit_percent = risk_config.get("take_profit_percent", 0.017)  # 1.7%
        self.risk_reward_ratio = risk_config.get("risk_reward_ratio", 2.0)

        # Risk limits (read from config each time to stay updated)
        # Note: These are stored as instance vars for performance, but config may change
        self._update_risk_limits()

    def _update_risk_limits(self):
        """Update risk limits from current config."""
        risk_config = self.config.get("risk_management", {})
        self.sl_min = risk_config.get("sl_min_percent", 0.002)  # 0.2% minimum
        self.sl_max = risk_config.get("sl_max_percent", 0.01)  # 1% maximum
        self.tp_min = risk_config.get("tp_min_percent", 0.01)  # 1% minimum
        self.tp_max = risk_config.get("tp_max_percent", 0.05)  # 5% maximum

    def calculate_position_size(
        self,
        account_balance: float,
        entry_price: float,
        stop_loss: float,
        side: str,
        currency: str = "INR",
        usdt_rate: Optional[float] = None,
        symbol: Optional[str] = None,
        max_risk_amount: Optional[float] = None,
    ) -> dict:
        """
        Calculate position size based on risk management rules.

        Args:
            account_balance: Total account balance
            entry_price: Entry price
            stop_loss: Stop loss price
            side: 'long' or 'short'
            currency: Account currency (INR or USDT)
            usdt_rate: USDT to INR conversion rate
            symbol: Trading symbol (for logging)
            max_risk_amount: Maximum risk amount to use (takes precedence over risk_per_trade if provided)

        Returns:
            Dict with position size, risk amount, and margin info
        """
        # Calculate risk amount (max_risk_amount takes precedence if provided)
        if max_risk_amount is not None:
            # Use the balance limit instead of risk limit for better capital utilization
            risk_amount = max_risk_amount
        else:
            # Fallback to traditional risk-based calculation
            risk_amount = account_balance * self.risk_per_trade

        # Convert to USDT if needed
        if currency == "INR" and usdt_rate:
            risk_amount_usdt = risk_amount / usdt_rate
        else:
            risk_amount_usdt = risk_amount

        # Calculate price difference (risk per unit)
        if side.lower() == "long":
            price_diff = abs(entry_price - stop_loss)
        else:  # short
            price_diff = abs(stop_loss - entry_price)

        if price_diff == 0:
            return {
                "size": 0.0,
                "risk_amount": 0.0,
                "notional_value_usdt": 0.0,
                "margin_usdt": 0.0,
            }

        # Calculate position size: risk_amount / price_diff
        position_size = risk_amount_usdt / price_diff

        # Get leverage from config
        leverage = self.config.get("market", {}).get("leverage", 1)

        # Calculate notional value and margin
        notional_value_usdt = entry_price * position_size
        margin_usdt = (
            notional_value_usdt / leverage if leverage > 1 else notional_value_usdt
        )

        return {
            "size": position_size,
            "risk_amount": risk_amount_usdt,
            "notional_value_usdt": notional_value_usdt,
            "margin_usdt": margin_usdt,
            "leverage": leverage,
        }

    def validate_risk_parameters(
        self, entry_price: float, stop_loss: float, take_profit: float, side: str
    ) -> Tuple[bool, Optional[str]]:
        """
        Validate that risk parameters are within acceptable ranges.

        Args:
            entry_price: Entry price
            stop_loss: Stop loss price
            take_profit: Take profit price
            side: 'long' or 'short'

        Returns:
            Tuple of (is_valid, error_message)
        """
        # Update risk limits from current config (in case config changed)
        self._update_risk_limits()

        # Calculate percentages
        if side.lower() == "long":
            sl_pct = abs((entry_price - stop_loss) / entry_price)
            tp_pct = abs((take_profit - entry_price) / entry_price)
        else:  # short
            sl_pct = abs((stop_loss - entry_price) / entry_price)
            tp_pct = abs((entry_price - take_profit) / entry_price)

        # Validate stop loss
        # Use small tolerance (0.0001%) to account for floating point precision errors
        tolerance = 0.000001  # 0.0001% tolerance
        if sl_pct < self.sl_min - tolerance:
            return (
                False,
                f"Stop loss {sl_pct * 100:.2f}% is below minimum {self.sl_min * 100:.2f}%",
            )
        if sl_pct > self.sl_max + tolerance:
            return (
                False,
                f"Stop loss {sl_pct * 100:.2f}% exceeds maximum {self.sl_max * 100:.2f}%",
            )

        # Validate take profit
        if tp_pct < self.tp_min - tolerance:
            return (
                False,
                f"Take profit {tp_pct * 100:.2f}% is below minimum {self.tp_min * 100:.2f}%",
            )
        if tp_pct > self.tp_max + tolerance:
            return (
                False,
                f"Take profit {tp_pct * 100:.2f}% exceeds maximum {self.tp_max * 100:.2f}%",
            )

        # Validate risk-reward ratio
        rr_ratio = tp_pct / sl_pct if sl_pct > 0 else 0
        if rr_ratio < self.risk_reward_ratio:
            return (
                False,
                f"Risk-reward ratio {rr_ratio:.2f} is below minimum {self.risk_reward_ratio:.2f}",
            )

        # Validate direction
        if side.lower() == "long":
            if stop_loss >= entry_price:
                return False, "Stop loss must be below entry price for long"
            if take_profit <= entry_price:
                return False, "Take profit must be above entry price for long"
        else:  # short
            if stop_loss <= entry_price:
                return False, "Stop loss must be above entry price for short"
            if take_profit >= entry_price:
                return False, "Take profit must be below entry price for short"

        return True, None
