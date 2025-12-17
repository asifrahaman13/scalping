"""Trailing stop loss and take profit management."""
from typing import Dict, Optional, Tuple
from datetime import datetime
import logging


class TrailingStopManager:
    """Manages trailing stop loss and take profit updates."""

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        """
        Initialize trailing stop manager.
        
        Args:
            config: Bot configuration
            logger: Optional logger instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        # Trailing stop config
        trailing_config = config.get("risk_management", {}).get("trailing_stop", {})
        self.enabled = trailing_config.get("enabled", True)
        self.trailing_activation_pct = trailing_config.get("activation_percent", 0.005)  # 0.5%
        self.trailing_distance_pct = trailing_config.get("distance_percent", 0.003)  # 0.3%

    def update_stop_loss_and_take_profit(
        self,
        position: Dict,
        current_price: float,
        atr_value: Optional[float] = None,
    ) -> Tuple[Optional[float], Optional[float]]:
        """
        Update trailing stop loss and take profit for a position.
        
        Args:
            position: Position dict with entry_price, stop_loss, take_profit, side
            current_price: Current market price
            atr_value: Optional ATR value for dynamic trailing
            
        Returns:
            Tuple of (new_stop_loss, new_take_profit) or (None, None) if no update
        """
        if not self.enabled:
            return None, None

        entry_price = position.get("entry_price")
        current_sl = position.get("stop_loss")
        current_tp = position.get("take_profit")
        side = position.get("side", "long")

        if not entry_price or not current_sl:
            return None, None

        new_sl = None
        new_tp = None

        if side == "long":
            # Calculate profit percentage
            profit_pct = (current_price - entry_price) / entry_price

            # Activate trailing stop if in profit
            if profit_pct >= self.trailing_activation_pct:
                # Calculate new stop loss (trailing distance below current price)
                trailing_sl = current_price * (1 - self.trailing_distance_pct)

                # Only update if new SL is higher than current SL
                if trailing_sl > current_sl:
                    new_sl = trailing_sl

                # Update take profit to maintain risk-reward ratio
                if new_sl:
                    sl_distance = (entry_price - new_sl) / entry_price
                    risk_reward = self.config.get("risk_management", {}).get(
                        "risk_reward_ratio", 2.0
                    )
                    new_tp = entry_price * (1 + sl_distance * risk_reward)

                    # Only update TP if it's higher than current TP
                    if current_tp and new_tp <= current_tp:
                        new_tp = None

        else:  # short
            # Calculate profit percentage
            profit_pct = (entry_price - current_price) / entry_price

            # Activate trailing stop if in profit
            if profit_pct >= self.trailing_activation_pct:
                # Calculate new stop loss (trailing distance above current price)
                trailing_sl = current_price * (1 + self.trailing_distance_pct)

                # Only update if new SL is lower than current SL
                if trailing_sl < current_sl:
                    new_sl = trailing_sl

                # Update take profit to maintain risk-reward ratio
                if new_sl:
                    sl_distance = (new_sl - entry_price) / entry_price
                    risk_reward = self.config.get("risk_management", {}).get(
                        "risk_reward_ratio", 2.0
                    )
                    new_tp = entry_price * (1 - sl_distance * risk_reward)

                    # Only update TP if it's lower than current TP
                    if current_tp and new_tp >= current_tp:
                        new_tp = None

        return new_sl, new_tp

