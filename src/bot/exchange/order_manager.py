from typing import Dict, Optional, List
from datetime import datetime
import time
import pandas as pd
from bot.core.trailing_stop import TrailingStopManager


class OrderManager:
    """Manages order execution and tracking."""

    def __init__(
        self, api, risk_manager, config: dict, logger, indicators: Optional[dict] = None
    ):
        self.api = api
        self.risk_manager = risk_manager
        self.config = config
        self.logger = logger
        self.execution_config = config.get("execution", {})
        self.trading_config = config.get("trading", {})
        # Optional kill-switch: when false, we skip exchange order placement
        self.execution_enabled = self.execution_config.get("execute_orders", True)
        self.mode = self.trading_config.get("mode", "paper")

        # Initialize trailing stop manager
        self.trailing_stop = TrailingStopManager(config, logger)

        # Store indicators for ATR calculation in trailing stop
        self.indicators = indicators or {}

        # Load existing positions from API (async - will be called on first cycle)
        self.open_positions: Dict[str, dict] = {}
        self._positions_loaded = False

        self.max_positions = self.trading_config.get("max_open_positions", 1)

        # Make max_positions accessible from outside
        self.logger.debug(
            f"OrderManager initialized: max_positions={self.max_positions}"
        )

    def _get_quantity_step_size(
        self, symbol: str, price: Optional[float] = None
    ) -> float:
        """
        Determine the quantity step size (lot size) for a given symbol.

        Uses price-based logic: for very low prices, use whole numbers.
        Otherwise uses 0.1 as default (most common).

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT", "PIPPINUSDT", "BANDUSDT")
            price: Optional current price to help determine step size

        Returns:
            Step size (1.0, 0.1, or 0.01)
        """
        # Use price-based logic: for very low prices, use whole numbers
        # Otherwise use 0.1 as default (most common)
        if price is not None and price < 1.0:
            return 1.0  # Very low-priced coins often require whole numbers

        # Default step size for most symbols
        return 0.1

    def _get_price_precision(
        self, price: float, reference_price: Optional[float] = None
    ) -> int:
        """
        Determine the number of decimal places for price rounding based on price range.
        Uses same logic as CoinDCX API requirements.
        Enhanced precision for better accuracy in stop loss/take profit calculations.

        CoinDCX requires different price precisions:
        - Very low prices (< 1.0): typically 4-5 decimal places (0.0001 or 0.00001)
        - Low prices (1.0 - 10.0): typically 2-3 decimal places (0.01 or 0.001)
        - Medium prices (10.0 - 100.0): typically 2 decimal places (0.01)
        - High prices (100.0+): typically 1-2 decimal places (0.1 or 0.01)

        Args:
            price: Current price to determine precision
            reference_price: Optional reference price (e.g., entry_price) to match precision

        Returns:
            Number of decimal places (1, 2, 3, 4, or 5)
        """
        # If reference price is provided, detect its precision and use that
        if reference_price is not None:
            # Convert to string to detect decimal places
            price_str = f"{reference_price:.10f}".rstrip("0").rstrip(".")
            if "." in price_str:
                decimal_places = len(price_str.split(".")[1])
                # Clamp to reasonable range (1-5 decimals)
                return max(1, min(5, decimal_places))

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

    def _parse_api_position(self, api_position: dict) -> Optional[dict]:
        """
        Parse API position response into internal format.

        Args:
            api_position: Position dict from CoinDCX API

        Returns:
            Parsed position dict or None if invalid
        """
        try:
            position_id = str(
                api_position.get("id") or api_position.get("position_id", "")
            )
            if not position_id:
                return None

            # Get symbol/pair
            symbol = api_position.get("symbol") or api_position.get("pair", "")
            if not symbol:
                return None

            # Convert pair to symbol if needed (e.g., B-BTC_USDT -> BTCUSDT)
            if symbol.startswith(("B-", "KC-", "I-")):
                # Extract base from B-BTC_USDT format
                parts = symbol.split("_")
                if len(parts) == 2:
                    base_part = parts[0].split("-")[-1] if "-" in parts[0] else parts[0]
                    quote = parts[1]
                    symbol = f"{base_part}{quote}"

            # Get side (long/short)
            side = api_position.get("side", "").lower()
            if side not in ["long", "short"]:
                # Try to infer from position size
                size = float(
                    api_position.get("size", 0) or api_position.get("quantity", 0) or 0
                )
                side = "long" if size > 0 else "short"

            # Get entry price
            entry_price = float(
                api_position.get("entry_price")
                or api_position.get("avg_price")
                or api_position.get("average_price", 0)
            )
            if entry_price == 0:
                return None

            # Get current SL/TP from API
            current_sl = (
                api_position.get("stop_loss_trigger")
                or api_position.get("stop_loss")
                or None
            )
            current_tp = (
                api_position.get("take_profit_trigger")
                or api_position.get("take_profit")
                or None
            )

            if current_sl:
                current_sl = float(current_sl)
            if current_tp:
                current_tp = float(current_tp)

            # If no SL/TP set, calculate from config defaults
            if not current_sl or not current_tp:
                risk_config = self.config.get("risk_management", {})
                sl_pct = risk_config.get("stop_loss_percent", 0.005)  # Default -0.5%
                tp_pct = risk_config.get("take_profit_percent", 0.017)  # Default 1.7%

                if not current_sl:
                    if side == "long":
                        current_sl = entry_price * (1 - sl_pct)
                    else:
                        current_sl = entry_price * (1 + sl_pct)

                if not current_tp:
                    if side == "long":
                        current_tp = entry_price * (1 + tp_pct)
                    else:
                        current_tp = entry_price * (1 - tp_pct)

            # Get size
            size = float(
                api_position.get("size", 0) or api_position.get("quantity", 0) or 0
            )

            position = {
                "position_id": position_id,
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "stop_loss": current_sl,
                "take_profit": current_tp,
                "size": size,
                "entry_time": api_position.get("created_at")
                or datetime.now().isoformat(),
                "status": "open",
            }

            return position

        except Exception as e:
            self.logger.error(f"Error parsing position: {e}")
            return None

    async def _load_state(self):
        """Load positions from CoinDCX API (async)."""
        if not self._positions_loaded:
            try:
                # Fetch positions from API
                api_positions = await self.api.get_open_positions()

                # Filter to only active positions (non-zero mark_price)
                active_positions = []
                for pos in api_positions:
                    mark_price = pos.get("mark_price") or pos.get("markPrice") or 0
                    if mark_price and float(mark_price) != 0:
                        active_positions.append(pos)

                # Parse and store positions
                self.open_positions = {}
                for api_pos in active_positions:
                    parsed = self._parse_api_position(api_pos)
                    if parsed:
                        symbol = parsed["symbol"]
                        self.open_positions[symbol] = parsed

                self._positions_loaded = True

                if self.open_positions:
                    self.logger.info(
                        f"🔄 Loaded {len(self.open_positions)} open position(s) from CoinDCX API"
                    )
                    for symbol, pos in self.open_positions.items():
                        self.logger.info(
                            f"   • {symbol} {pos.get('side', 'unknown').upper()}: "
                            f"Entry={pos.get('entry_price', 0):.4f}, "
                            f"SL={pos.get('stop_loss', 0):.4f}, "
                            f"TP={pos.get('take_profit', 0):.4f}"
                        )
                else:
                    self.logger.info("🔄 No open positions found on CoinDCX")

            except Exception as e:
                self.logger.error(f"❌ Error loading positions from API: {e}")
                self.open_positions = {}
                self._positions_loaded = True  # Mark as loaded to avoid retry loops

    def can_open_position(self, symbol: str) -> bool:
        """Check if we can open a new position."""
        # Check max positions
        if len(self.open_positions) >= self.max_positions:
            return False

        # Check if already have position in this symbol
        if symbol in self.open_positions:
            return False

        return True

    async def execute_trade(
        self,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        account_balance: float,
    ) -> Optional[dict]:
        """
        Execute a trade with proper risk management.

        Args:
            symbol: Trading symbol
            side: 'long' or 'short'
            entry_price: Entry price
            stop_loss: Stop loss price
            take_profit: Take profit price
            account_balance: Current account balance

        Returns:
            Order details if successful, None otherwise
        """
        # Validate symbol is in allowed list from config
        allowed_symbols = self.config.get("market", {}).get("symbols", [])
        if symbol not in allowed_symbols:
            self.logger.warning(
                f"⏭️  Cannot execute trade for {symbol}: Not in allowed symbols list. "
                f"Allowed symbols: {', '.join(allowed_symbols)}"
            )
            return None

        # Check if we can open position
        if not self.can_open_position(symbol):
            if symbol in self.open_positions:
                self.logger.warning(
                    f"⏭️  Cannot open position for {symbol}: Already have an active position in this symbol"
                )
            else:
                self.logger.warning(
                    f"⏭️  Cannot open position for {symbol}: Max positions ({self.max_positions}) reached. "
                    f"Currently have {len(self.open_positions)} open position(s)"
                )
            return None

        self.logger.info(
            f"✅ Position check passed for {symbol}: No existing position, "
            f"current positions: {len(self.open_positions)}/{self.max_positions}"
        )

        # Get currency and USDT conversion rate for position sizing
        # For INR balance, we need to convert to USDT for position sizing
        currency = "INR"  # Default to INR (user has INR balance)
        usdt_rate = None  # Will be fetched from API

        # Fetch USDT to INR conversion rate from CoinDCX API
        try:
            usdt_rate = await self.api.get_usdt_inr_rate()
            if usdt_rate:
                self.logger.debug(f"✅ Using USDT/INR rate from API: {usdt_rate:.4f}")
            else:
                self.logger.warning(
                    "⚠️  Failed to fetch USDT/INR rate from API, using fallback rate 89.0"
                )
                usdt_rate = 89.0  # Fallback rate
        except Exception as e:
            self.logger.warning(
                f"⚠️  Error fetching USDT/INR rate: {e}, using fallback rate 89.0"
            )
            usdt_rate = 89.0  # Fallback rate

        # Calculate position size with currency conversion
        position_data = self.risk_manager.calculate_position_size(
            account_balance,
            entry_price,
            stop_loss,
            side,
            currency=currency,
            usdt_rate=usdt_rate,
            symbol=symbol,
        )

        # CRITICAL: Check if account balance is zero
        if account_balance <= 0:
            self.logger.error(
                f"❌ CRITICAL: Cannot execute trade for {symbol} - Account balance is {account_balance:.2f} {currency}. "
                f"Please deposit funds to your account or switch to paper trading mode."
            )
            return None

        # Log position size calculation details for debugging
        self.logger.debug(
            f"[{symbol}] Position size calculation: "
            f"balance={account_balance:.2f} {currency}, "
            f"entry={entry_price:.4f}, SL={stop_loss:.4f}, "
            f"risk_amount={position_data.get('risk_amount', 0):.6f} USDT, "
            f"calculated_size={position_data['size']:.6f}"
        )

        # Check if position size is zero or invalid (risk_manager returns 0.0 when trade cannot fit)
        # Also check if position size is too small to be meaningful (less than 0.0001)
        if position_data["size"] <= 0:
            # Check if it's because price_diff is 0 (entry == stop_loss)
            price_diff = (
                abs(entry_price - stop_loss)
                if side.lower() == "long"
                else abs(stop_loss - entry_price)
            )
            if price_diff == 0:
                self.logger.error(
                    f"❌ Skipping {symbol}: Entry price equals stop loss! "
                    f"Entry={entry_price:.4f}, SL={stop_loss:.4f}"
                )
            else:
                self.logger.warning(
                    f"⚠️  Skipping {symbol}: Position size is {position_data['size']:.6f}. "
                    f"This trade cannot fit within available balance constraints. "
                    f"(Balance: {account_balance:.2f} {currency}, Risk: {position_data.get('risk_amount', 0):.6f} USDT, "
                    f"Price diff: {price_diff:.6f}, Entry: {entry_price:.4f}, SL: {stop_loss:.4f})"
                )
            return None

        # Check if position size is extremely small (might round to zero)
        if position_data["size"] < 0.0001:
            self.logger.debug(
                f"[{symbol}] Position size is very small ({position_data['size']:.6f}), "
                f"may round to zero. Will attempt to use minimum step size if affordable."
            )

        # Round quantity to meet exchange step size requirements
        # Different pairs have different step size requirements
        step_size = self._get_quantity_step_size(symbol, entry_price)

        # Store original size BEFORE rounding for fallback logic
        original_size = position_data["size"]

        # Round DOWN to nearest step size to ensure we don't exceed balance
        # Use integer division to avoid floating point precision issues
        if step_size == 0.01:
            # Round to 2 decimal places (0.01)
            position_data["size"] = int(position_data["size"] * 100) / 100.0
        elif step_size == 0.1:
            # Round to 1 decimal place (0.1)
            position_data["size"] = int(position_data["size"] * 10) / 10.0
        elif step_size == 1.0:
            # Round to whole number
            position_data["size"] = int(position_data["size"])
        else:
            # For other step sizes, use the general formula
            position_data["size"] = int(position_data["size"] / step_size) * step_size

        # CRITICAL: If rounding made size zero, check if we can use minimum step size
        # This happens for high-priced assets where calculated size is very small
        # IMPORTANT: Check if original_size is positive (even if very small like 0.0001)
        if position_data["size"] == 0 and original_size > 0:
            # Try multiple step sizes (0.01, 0.1, 1.0) to find one that fits
            # Many exchanges allow 0.01 precision even if default is 0.1
            step_sizes_to_try = []
            if step_size == 0.1:
                # Try 0.01 first if calculated size is small
                if original_size < 0.1:
                    step_sizes_to_try = [0.01, 0.1]
                else:
                    step_sizes_to_try = [0.1]
            elif step_size == 1.0:
                # Try 0.1 and 0.01 if calculated size is small
                if original_size < 1.0:
                    step_sizes_to_try = [0.01, 0.1, 1.0]
                else:
                    step_sizes_to_try = [1.0]
            else:
                step_sizes_to_try = [step_size]

            leverage = self.config.get("market", {}).get("leverage", 1)
            max_balance_per_trade = self.config.get("trading", {}).get(
                "max_balance_per_trade", 0.20
            )
            fee_buffer = self.config.get("trading", {}).get("fee_buffer", 0.02)

            # Calculate what we can actually use
            calculated_risk_usdt = position_data.get("risk_amount", 0)
            calculated_risk_account = calculated_risk_usdt * (
                usdt_rate if currency == "INR" and usdt_rate else 1
            )

            if leverage == 1:
                max_usable_balance_normal = (
                    account_balance * max_balance_per_trade * (1 - fee_buffer)
                )
            else:
                max_usable_balance_normal = (
                    account_balance * max_balance_per_trade * (1 - fee_buffer - 0.05)
                )

            # Use max_balance_per_trade limit (no risk-based override)
            max_usable_balance = max_usable_balance_normal

            # Try each step size to find one that fits
            best_step_size = None
            best_size = None
            best_margin_account = None
            for test_step_size in step_sizes_to_try:
                # Round the original size to this step size
                if test_step_size == 0.01:
                    test_size = int(original_size * 100) / 100.0
                elif test_step_size == 0.1:
                    test_size = int(original_size * 10) / 10.0
                elif test_step_size == 1.0:
                    test_size = int(original_size)
                else:
                    test_size = int(original_size / test_step_size) * test_step_size

                if test_size <= 0:
                    continue

                # Check if this size fits in balance
                test_notional = entry_price * test_size
                if leverage == 1:
                    test_margin_usdt = test_notional
                else:
                    test_margin_usdt = test_notional / leverage

                test_margin_account = test_margin_usdt * (
                    usdt_rate if currency == "INR" and usdt_rate else 1
                )

                if test_margin_account <= max_usable_balance:
                    # This step size works!
                    best_step_size = test_step_size
                    best_size = test_size
                    best_margin_account = test_margin_account
                    break

            if (
                best_step_size is not None
                and best_size is not None
                and best_margin_account is not None
            ):
                # Found a step size that fits
                self.logger.info(
                    f"📊 Position size rounded to 0 with step {step_size}, using step {best_step_size} "
                    f"with size {best_size:.6f} for {symbol} "
                    f"(original size: {original_size:.6f}, margin: {best_margin_account:.2f} {currency})"
                )
                position_data["size"] = best_size
                step_size = best_step_size  # Update step_size for later checks
            else:
                # None of the step sizes fit - calculate affordable size
                min_notional = (
                    entry_price * step_sizes_to_try[0]
                )  # Use first (smallest) step size
                if leverage == 1:
                    min_margin_usdt = min_notional
                else:
                    min_margin_usdt = min_notional / leverage

                min_margin_account = min_margin_usdt * (
                    usdt_rate if currency == "INR" and usdt_rate else 1
                )

                # Check if minimum size fits within available balance
                if min_margin_account <= max_usable_balance:
                    # Use minimum step size - it fits the balance
                    self.logger.info(
                        f"📊 Position size rounded to 0, using minimum step size {step_sizes_to_try[0]} for {symbol} "
                        f"(original size: {original_size:.6f}, min margin: {min_margin_account:.2f} {currency})"
                    )
                    position_data["size"] = step_sizes_to_try[0]
                else:
                    # Minimum size doesn't fit - try to calculate what we CAN afford
                    # Calculate what position size we CAN afford based on available balance
                    affordable_margin_usdt = max_usable_balance / (
                        usdt_rate if currency == "INR" and usdt_rate else 1
                    )

                    # For futures with leverage, we can control more notional value
                    if leverage > 1:
                        affordable_notional = affordable_margin_usdt * leverage
                    else:
                        affordable_notional = affordable_margin_usdt

                    affordable_size = affordable_notional / entry_price

                    # Try to round to the smallest step size that works
                    # Try 0.01 first, then 0.1, then 1.0
                    for test_step in [0.01, 0.1, 1.0]:
                        if test_step == 0.01:
                            test_affordable = int(affordable_size * 100) / 100.0
                        elif test_step == 0.1:
                            test_affordable = int(affordable_size * 10) / 10.0
                        else:
                            test_affordable = int(affordable_size)

                        if test_affordable > 0:
                            affordable_size = test_affordable
                            break

                    # Check if affordable size meets minimum trade size
                    min_trade_size = self.config.get("market", {}).get(
                        "min_trade_size", 10
                    )
                    affordable_notional_check = entry_price * affordable_size
                    affordable_margin_check = (
                        affordable_notional_check / leverage
                        if leverage > 1
                        else affordable_notional_check
                    )

                    if (
                        affordable_size > 0
                        and affordable_notional_check >= min_trade_size
                    ):
                        # We can afford a position that meets minimum trade size
                        # Recalculate risk amount for this new size to maintain risk management
                        actual_price_diff = (
                            abs(entry_price - stop_loss)
                            if side.lower() == "long"
                            else abs(stop_loss - entry_price)
                        )
                        actual_risk_usdt = affordable_size * actual_price_diff
                        actual_risk_account = actual_risk_usdt * (
                            usdt_rate if currency == "INR" and usdt_rate else 1
                        )

                        self.logger.info(
                            f"📊 Using affordable position size {affordable_size:.6f} for {symbol} "
                            f"(original calculated: {original_size:.6f}, notional: {affordable_notional_check:.2f} USDT, "
                            f"margin: {affordable_margin_check:.2f} USDT, actual risk: {actual_risk_account:.2f} {currency})"
                        )
                        position_data["size"] = affordable_size
                        # Update risk amount to reflect actual risk
                        position_data["risk_amount"] = actual_risk_usdt
                    else:
                        # Can't afford even minimum trade size - skip this trade
                        self.logger.warning(
                            f"⚠️  Skipping {symbol}: Calculated size {original_size:.6f} rounded to 0, "
                            f"and cannot afford minimum trade size. "
                            f"Required margin for min step ({step_sizes_to_try[0]}): {min_margin_account:.2f} {currency}, "
                            f"Available: {max_usable_balance:.2f} {currency} ({max_usable_balance / account_balance * 100:.1f}% of balance), "
                            f"Account balance: {account_balance:.2f} {currency}. "
                            f"Consider: 1) Increasing risk_per_trade, 2) Using leverage, 3) Reducing max_balance_per_trade limit"
                        )
                        return None

        # Ensure minimum quantity (at least the step size)
        # BUT: Only if the rounded size is still valid (not zero)
        elif position_data["size"] < step_size and position_data["size"] > 0:
            # Before bumping to minimum, verify it still fits the balance
            # Get the margin requirement for minimum size
            min_notional = entry_price * step_size
            leverage = self.config.get("market", {}).get("leverage", 1)
            if leverage == 1:
                min_margin_usdt = min_notional
            else:
                min_margin_usdt = min_notional / leverage

            min_margin_account = min_margin_usdt * (
                usdt_rate if currency == "INR" and usdt_rate else 1
            )

            # Check if minimum size fits within available balance
            max_balance_per_trade = self.config.get("trading", {}).get(
                "max_balance_per_trade", 0.20
            )
            fee_buffer = self.config.get("trading", {}).get("fee_buffer", 0.02)
            if leverage == 1:
                max_usable_balance = (
                    account_balance * max_balance_per_trade * (1 - fee_buffer)
                )
            else:
                max_usable_balance = (
                    account_balance * max_balance_per_trade * (1 - fee_buffer - 0.05)
                )

            if min_margin_account <= max_usable_balance:
                self.logger.warning(
                    f"Position size {position_data['size']:.4f} too small, increasing to {step_size} (minimum step size)"
                )
                position_data["size"] = step_size
            else:
                # Minimum size doesn't fit - skip this trade
                self.logger.warning(
                    f"⚠️  Skipping {symbol}: Minimum size {step_size} requires margin "
                    f"{min_margin_account:.2f} {currency}, but only {max_usable_balance:.2f} {currency} available."
                )
                return None

        # Additional validation: cap quantity at 9500.0 (CoinDCX limit)
        if position_data["size"] > 9500.0:
            self.logger.warning(
                f"Position size {position_data['size']:.4f} exceeds 9500.0 limit for {symbol}, "
                f"capping to 9500.0"
            )
            position_data["size"] = 9500.0

        # Get margin info from position_data (already calculated in risk_manager)
        notional_value_usdt = position_data.get(
            "notional_value_usdt", entry_price * position_data["size"]
        )

        # Balance validation is already handled in risk_manager.calculate_position_size()
        # which respects max_balance_per_trade from config. No need for redundant check here.

        # Check minimum order value (CoinDCX typically requires minimum 10 USDT notional)
        min_order_value_usdt = self.config.get("market", {}).get(
            "min_trade_size", 10
        )  # Default 10 USDT
        if notional_value_usdt < min_order_value_usdt:
            self.logger.warning(
                f"⚠️  Order value too small for {symbol}: "
                f"Notional value: {notional_value_usdt:.2f} USDT, "
                f"Minimum required: {min_order_value_usdt} USDT"
            )
            return None

        # Fetch current market price to validate TP/SL against exchange requirements FIRST
        # We need to adjust TP/SL based on current price BEFORE risk validation
        # CoinDCX requires TP/SL to be validated against current market price, not just entry price
        try:
            ticker = await self.api.get_ticker(symbol)
            if ticker and "last_price" in ticker:
                current_market_price = float(ticker["last_price"])

                # Validate and adjust stop loss based on current market price
                # CRITICAL: When adjustments would exceed limits, take the MOST FAVORABLE value within allowed range
                if side.lower() == "short":
                    # For SHORT: SL must be ABOVE current market price, TP must be BELOW current market price
                    max_sl_pct = self.risk_manager.sl_max
                    min_tp_pct = self.risk_manager.tp_min

                    if stop_loss <= current_market_price:
                        # SL needs adjustment - take the MOST FAVORABLE (lowest = less risk)
                        # Option 1: Just above current price (exchange requirement)
                        sl_option1 = (
                            current_market_price * 1.005
                        )  # 0.5% above current price
                        # Option 2: Maximum allowed from entry (risk management limit)
                        sl_option2 = entry_price * (1 + max_sl_pct)

                        # For SHORT, lower SL is better (less risk) - but must be above current price
                        # Take the minimum (best) that's still above current price
                        if sl_option2 >= current_market_price:
                            # Max allowed SL is valid (above current price) - use the lower one (better)
                            adjusted_sl = min(sl_option1, sl_option2)
                        else:
                            # Max allowed SL is below current price - must use option 1 to meet exchange requirement
                            adjusted_sl = sl_option1
                            self.logger.warning(
                                f"⚠️  Max allowed SL {sl_option2:.4f} is below current price {current_market_price:.4f}. "
                                f"Using {adjusted_sl:.4f} to meet exchange requirement (may exceed max {max_sl_pct * 100:.2f}% from entry)"
                            )

                        self.logger.warning(
                            f"⚠️  Stop loss {stop_loss:.4f} adjusted to {adjusted_sl:.4f} for SHORT "
                            f"(current price: {current_market_price:.4f}, entry: {entry_price:.4f})"
                        )
                        stop_loss = adjusted_sl

                    if take_profit >= current_market_price:
                        # TP needs adjustment - take the MOST FAVORABLE (higher = more profit)
                        # Option 1: Just below current price (exchange requirement)
                        tp_option1 = (
                            current_market_price * 0.995
                        )  # 0.5% below current price
                        # Option 2: Minimum required from entry (risk management limit)
                        tp_option2 = entry_price * (1 - min_tp_pct)

                        # For SHORT, higher TP is better (more profit) - but must be below current price
                        # Take the maximum (best) that's still below current price
                        if tp_option2 <= current_market_price:
                            # Min required TP is valid (below current price) - use the higher one (better)
                            adjusted_tp = max(tp_option1, tp_option2)
                        else:
                            # Min required TP is above current price - must use option 1 to meet exchange requirement
                            adjusted_tp = tp_option1
                            self.logger.warning(
                                f"⚠️  Min required TP {tp_option2:.4f} is above current price {current_market_price:.4f}. "
                                f"Using {adjusted_tp:.4f} to meet exchange requirement (may be below min {min_tp_pct * 100:.2f}% from entry)"
                            )

                        self.logger.warning(
                            f"⚠️  Take profit {take_profit:.4f} adjusted to {adjusted_tp:.4f} for SHORT "
                            f"(current price: {current_market_price:.4f}, entry: {entry_price:.4f})"
                        )
                        take_profit = adjusted_tp
                else:  # long
                    # For LONG: SL must be BELOW current market price, TP must be ABOVE current market price
                    max_sl_pct = self.risk_manager.sl_max
                    min_tp_pct = self.risk_manager.tp_min

                    if stop_loss >= current_market_price:
                        # SL needs adjustment - take the MOST FAVORABLE (higher = less risk)
                        # Option 1: Just below current price (exchange requirement)
                        sl_option1 = (
                            current_market_price * 0.995
                        )  # 0.5% below current price
                        # Option 2: Maximum allowed from entry (risk management limit)
                        sl_option2 = entry_price * (1 - max_sl_pct)

                        # For LONG, higher SL is better (less risk) - but must be below current price
                        # Take the maximum (best) that's still below current price
                        if sl_option2 <= current_market_price:
                            # Max allowed SL is valid (below current price) - use the higher one (better)
                            adjusted_sl = max(sl_option1, sl_option2)
                        else:
                            # Max allowed SL is above current price - must use option 1 to meet exchange requirement
                            adjusted_sl = sl_option1
                            self.logger.warning(
                                f"⚠️  Max allowed SL {sl_option2:.4f} is above current price {current_market_price:.4f}. "
                                f"Using {adjusted_sl:.4f} to meet exchange requirement (may exceed max {max_sl_pct * 100:.2f}% from entry)"
                            )

                        self.logger.warning(
                            f"⚠️  Stop loss {stop_loss:.4f} adjusted to {adjusted_sl:.4f} for LONG "
                            f"(current price: {current_market_price:.4f}, entry: {entry_price:.4f})"
                        )
                        stop_loss = adjusted_sl

                    if take_profit <= current_market_price:
                        # TP needs adjustment - take the MOST FAVORABLE (higher = more profit)
                        # Option 1: Just above current price (exchange requirement)
                        tp_option1 = (
                            current_market_price * 1.005
                        )  # 0.5% above current price
                        # Option 2: Minimum required from entry (risk management limit)
                        tp_option2 = entry_price * (1 + min_tp_pct)

                        # For LONG, higher TP is better (more profit) - but must be above current price
                        # Take the maximum (best) that's still above current price
                        if tp_option2 >= current_market_price:
                            # Min required TP is valid (above current price) - use the higher one (better)
                            adjusted_tp = max(tp_option1, tp_option2)
                        else:
                            # Min required TP is below current price - must use option 1 to meet exchange requirement
                            adjusted_tp = tp_option1
                            self.logger.warning(
                                f"⚠️  Min required TP {tp_option2:.4f} is below current price {current_market_price:.4f}. "
                                f"Using {adjusted_tp:.4f} to meet exchange requirement (may be below min {min_tp_pct * 100:.2f}% from entry)"
                            )

                        self.logger.warning(
                            f"⚠️  Take profit {take_profit:.4f} adjusted to {adjusted_tp:.4f} for LONG "
                            f"(current price: {current_market_price:.4f}, entry: {entry_price:.4f})"
                        )
                        take_profit = adjusted_tp

                # Ensure TP and SL are not too close to each other (minimum 0.5% difference)
                if side.lower() == "short":
                    if stop_loss - take_profit < current_market_price * 0.005:
                        # If too close, adjust TP to be further below
                        take_profit = stop_loss - (
                            current_market_price * 0.01
                        )  # 1% below SL
                        self.logger.warning(
                            f"⚠️  TP and SL too close for {symbol} SHORT. Adjusting TP to {take_profit:.4f}"
                        )
                else:  # long
                    if take_profit - stop_loss < current_market_price * 0.005:
                        # If too close, adjust TP to be further above
                        take_profit = stop_loss + (
                            current_market_price * 0.01
                        )  # 1% above SL
                        self.logger.warning(
                            f"⚠️  TP and SL too close for {symbol} LONG. Adjusting TP to {take_profit:.4f}"
                        )
            else:
                self.logger.warning(
                    f"⚠️  Could not fetch current market price for {symbol}, proceeding with original TP/SL"
                )
        except Exception as e:
            self.logger.warning(
                f"⚠️  Error fetching current market price for {symbol}: {e}, proceeding with original TP/SL"
            )

        # CLAMP SL/TP to required percentages from config BEFORE validation
        # This ensures values are clamped to the strategy's required percentages (0.25% SL, 0.35% TP)
        risk_config = self.config.get("risk_management", {})
        sl_required_percent = risk_config.get("sl_required_percent", 0.0025)  # 0.25%
        tp_required_percent = risk_config.get("tp_required_percent", 0.0035)  # 0.35%

        # Calculate current percentages
        if side.lower() == "long":
            sl_pct = abs((entry_price - stop_loss) / entry_price)
            tp_pct = abs((take_profit - entry_price) / entry_price)
        else:  # short
            sl_pct = abs((stop_loss - entry_price) / entry_price)
            tp_pct = abs((entry_price - take_profit) / entry_price)

        # Clamp SL to required percentage if it's too far or too close
        # Use a small tolerance (0.0001%) to account for floating point precision
        tolerance = 0.000001  # 0.0001% tolerance
        sl_needs_clamping = False
        clamp_reason = ""  # Initialize to avoid unbound variable

        if sl_pct < sl_required_percent - tolerance:
            # SL is too close to entry (too risky) - clamp it further away
            sl_needs_clamping = True
            clamp_reason = "too close"
        elif sl_pct > sl_required_percent + tolerance:
            # SL is too far from entry (too conservative) - clamp it closer
            sl_needs_clamping = True
            clamp_reason = "too far"

        if sl_needs_clamping:
            # Clamp to required percentage
            if side.lower() == "long":
                stop_loss = entry_price * (1 - sl_required_percent)
            else:  # short
                stop_loss = entry_price * (1 + sl_required_percent)

            # Recalculate to verify it's within bounds
            if side.lower() == "long":
                sl_pct_after = abs((entry_price - stop_loss) / entry_price)
            else:
                sl_pct_after = abs((stop_loss - entry_price) / entry_price)

            # If still not at required percentage due to floating point, adjust slightly
            if abs(sl_pct_after - sl_required_percent) > tolerance:
                if side.lower() == "long":
                    stop_loss = entry_price * (
                        1 - sl_required_percent * 0.9999
                    )  # 0.01% buffer
                else:
                    stop_loss = entry_price * (1 + sl_required_percent * 0.9999)

            self.logger.info(
                f"🔧 Clamping SL for {symbol} ({side.upper()}): {sl_pct * 100:.4f}% → {sl_required_percent * 100:.2f}% "
                f"({clamp_reason}, price: {stop_loss:.4f})"
            )

        # Clamp TP to required percentage if it's too far or too close
        tp_needs_clamping = False
        tp_clamp_reason = ""  # Initialize to avoid unbound variable

        if tp_pct < tp_required_percent - tolerance:
            # TP is too close to entry (too conservative) - clamp it further away
            tp_needs_clamping = True
            tp_clamp_reason = "too close"
        elif tp_pct > tp_required_percent + tolerance:
            # TP is too far from entry (too aggressive) - clamp it closer
            tp_needs_clamping = True
            tp_clamp_reason = "too far"

        if tp_needs_clamping:
            # Clamp to required percentage
            if side.lower() == "long":
                take_profit = entry_price * (1 + tp_required_percent)
            else:  # short
                take_profit = entry_price * (1 - tp_required_percent)

            # Recalculate to verify it's within bounds
            if side.lower() == "long":
                tp_pct_after = abs((take_profit - entry_price) / entry_price)
            else:
                tp_pct_after = abs((entry_price - take_profit) / entry_price)

            # If still not at required percentage due to floating point, adjust slightly
            if abs(tp_pct_after - tp_required_percent) > tolerance:
                if side.lower() == "long":
                    take_profit = entry_price * (
                        1 + tp_required_percent * 0.9999
                    )  # 0.01% buffer
                else:
                    take_profit = entry_price * (1 - tp_required_percent * 0.9999)
            self.logger.info(
                f"🔧 Clamping TP for {symbol} ({side.upper()}): {tp_pct * 100:.4f}% → {tp_required_percent * 100:.2f}% "
                f"({tp_clamp_reason}, price: {take_profit:.4f})"
            )

        # Validate risk parameters AFTER clamping
        # This ensures the final TP/SL values are within acceptable ranges
        is_valid, error_msg = self.risk_manager.validate_risk_parameters(
            entry_price, stop_loss, take_profit, side
        )

        if not is_valid:
            self.logger.warning(
                f"Risk validation failed for {symbol} after clamping: {error_msg}"
            )
            # Always return a stub so upstream logging persists even when risk blocks execution
            return {
                "status": "RISK_VALIDATION_FAILED",
                "symbol": symbol,
                "side": side,
                "order_type": self.execution_config.get("order_type", "limit").upper(),
                "price": entry_price,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "quantity": position_data.get("size"),
                "error": error_msg,
            }

        # CLAMP SL/TP to required percentages from entry price
        # If SL/TP are MORE than required (too far), clamp them to required values
        # If SL/TP are LESS than required (too close), skip the trade
        risk_config = self.config.get("risk_management", {})
        sl_required_percent = risk_config.get(
            "sl_required_percent", 0.0025
        )  # Default 0.25%
        tp_required_percent = risk_config.get(
            "tp_required_percent", 0.0035
        )  # Default 0.35%

        # Calculate required SL and TP based on entry price
        if side.lower() == "long":
            # For LONG: SL below entry, TP above entry
            required_sl = entry_price * (1 - sl_required_percent)
            required_tp = entry_price * (1 + tp_required_percent)

            # Check if SL is too close (less than required distance) - skip if so
            if stop_loss > required_sl:
                sl_actual_pct = abs((stop_loss - entry_price) / entry_price) * 100
                sl_required_pct = sl_required_percent * 100
                self.logger.warning(
                    f"⏭️  Skipping {symbol} (LONG): SL is too close to entry. "
                    f"SL={stop_loss:.4f} ({sl_actual_pct:.4f}% from entry), "
                    f"required={required_sl:.4f} ({sl_required_pct:.2f}% from entry)"
                )
                return {
                    "status": "SL_TOO_CLOSE",
                    "symbol": symbol,
                    "side": side,
                    "error": f"SL too close: {sl_actual_pct:.4f}% < {sl_required_pct:.2f}% required",
                }

            # Check if TP is too close (less than required distance) - skip if so
            if take_profit < required_tp:
                tp_actual_pct = abs((take_profit - entry_price) / entry_price) * 100
                tp_required_pct = tp_required_percent * 100
                self.logger.warning(
                    f"⏭️  Skipping {symbol} (LONG): TP is too close to entry. "
                    f"TP={take_profit:.4f} ({tp_actual_pct:.4f}% from entry), "
                    f"required={required_tp:.4f} ({tp_required_pct:.2f}% from entry)"
                )
                return {
                    "status": "TP_TOO_CLOSE",
                    "symbol": symbol,
                    "side": side,
                    "error": f"TP too close: {tp_actual_pct:.4f}% < {tp_required_pct:.2f}% required",
                }

            # Clamp SL if it's too far (more than required distance)
            if stop_loss < required_sl:
                sl_actual_pct = abs((stop_loss - entry_price) / entry_price) * 100
                self.logger.info(
                    f"🔧 Clamping SL for {symbol} (LONG): {stop_loss:.4f} ({sl_actual_pct:.4f}% from entry) "
                    f"→ {required_sl:.4f} ({sl_required_percent * 100:.2f}% from entry)"
                )
                stop_loss = required_sl

            # Clamp TP if it's too far (more than required distance)
            if take_profit > required_tp:
                tp_actual_pct = abs((take_profit - entry_price) / entry_price) * 100
                self.logger.info(
                    f"🔧 Clamping TP for {symbol} (LONG): {take_profit:.4f} ({tp_actual_pct:.4f}% from entry) "
                    f"→ {required_tp:.4f} ({tp_required_percent * 100:.2f}% from entry)"
                )
                take_profit = required_tp

        else:  # short
            # For SHORT: SL above entry, TP below entry
            required_sl = entry_price * (1 + sl_required_percent)
            required_tp = entry_price * (1 - tp_required_percent)

            # Check if SL is too close (less than required distance) - skip if so
            if stop_loss < required_sl:
                sl_actual_pct = abs((stop_loss - entry_price) / entry_price) * 100
                sl_required_pct = sl_required_percent * 100
                self.logger.warning(
                    f"⏭️  Skipping {symbol} (SHORT): SL is too close to entry. "
                    f"SL={stop_loss:.4f} ({sl_actual_pct:.4f}% from entry), "
                    f"required={required_sl:.4f} ({sl_required_pct:.2f}% from entry)"
                )
                return {
                    "status": "SL_TOO_CLOSE",
                    "symbol": symbol,
                    "side": side,
                    "error": f"SL too close: {sl_actual_pct:.4f}% < {sl_required_pct:.2f}% required",
                }

            # Check if TP is too close (less than required distance) - skip if so
            if take_profit > required_tp:
                tp_actual_pct = abs((take_profit - entry_price) / entry_price) * 100
                tp_required_pct = tp_required_percent * 100
                self.logger.warning(
                    f"⏭️  Skipping {symbol} (SHORT): TP is too close to entry. "
                    f"TP={take_profit:.4f} ({tp_actual_pct:.4f}% from entry), "
                    f"required={required_tp:.4f} ({tp_required_pct:.2f}% from entry)"
                )
                return {
                    "status": "TP_TOO_CLOSE",
                    "symbol": symbol,
                    "side": side,
                    "error": f"TP too close: {tp_actual_pct:.4f}% < {tp_required_pct:.2f}% required",
                }

            # Clamp SL if it's too far (more than required distance)
            if stop_loss > required_sl:
                sl_actual_pct = abs((stop_loss - entry_price) / entry_price) * 100
                self.logger.info(
                    f"🔧 Clamping SL for {symbol} (SHORT): {stop_loss:.4f} ({sl_actual_pct:.4f}% from entry) "
                    f"→ {required_sl:.4f} ({sl_required_percent * 100:.2f}% from entry)"
                )
                stop_loss = required_sl

            # Clamp TP if it's too far (more than required distance)
            if take_profit < required_tp:
                tp_actual_pct = abs((take_profit - entry_price) / entry_price) * 100
                self.logger.info(
                    f"🔧 Clamping TP for {symbol} (SHORT): {take_profit:.4f} ({tp_actual_pct:.4f}% from entry) "
                    f"→ {required_tp:.4f} ({tp_required_percent * 100:.2f}% from entry)"
                )
                take_profit = required_tp

        self.logger.debug(
            f"✅ SL/TP validated/clamped for {symbol} ({side.upper()}): "
            f"SL={stop_loss:.4f} ({sl_required_percent * 100:.2f}% from entry), "
            f"TP={take_profit:.4f} ({tp_required_percent * 100:.2f}% from entry)"
        )

        # CRITICAL: Recalculate position size after SL/TP clamping using available balance
        # Calculate position size directly based on available balance and clamped SL/TP
        fee_buffer = self.config.get("trading", {}).get("fee_buffer", 0.02)
        max_balance_per_trade = self.config.get("trading", {}).get(
            "max_balance_per_trade",
            1.0,  # Default to 100% now
        )
        leverage = self.config.get("market", {}).get("leverage", 1)

        # Calculate available balance for this trade
        if leverage == 1:
            available_balance = (
                account_balance * max_balance_per_trade * (1 - fee_buffer)
            )
        else:
            available_balance = (
                account_balance * max_balance_per_trade * (1 - fee_buffer - 0.05)
            )

        # Convert to USDT for position size calculation
        if currency == "INR" and usdt_rate:
            available_balance_usdt = available_balance / usdt_rate
        else:
            available_balance_usdt = available_balance

        # Calculate position size directly: available_balance / entry_price
        # This gives us the maximum position we can afford
        max_position_size = available_balance_usdt / entry_price

        # But we still need to consider the SL/TP for realistic sizing
        # Calculate what position size gives us proper risk management
        if side.lower() == "long":
            price_risk = abs(entry_price - stop_loss)
        else:
            price_risk = abs(stop_loss - entry_price)

        if price_risk > 0:
            # Position size based on available balance but constrained by SL distance
            # This ensures we don't get positions that are too large relative to risk
            risk_constrained_size = max_position_size * min(
                1.0, (price_risk / entry_price) * 100
            )  # Scale down if SL is tight
            final_size = min(max_position_size, risk_constrained_size)
        else:
            final_size = max_position_size

        self.logger.info(
            f"🔄 Recalculating position size for {symbol} after SL/TP clamping: "
            f"{position_data['size']:.6f} → {final_size:.6f} "
            f"(using {available_balance:.0f} INR available balance)"
        )

        # Update position data with the new size
        position_data["size"] = final_size
        position_data["risk_amount"] = available_balance_usdt
        position_data["notional_value_usdt"] = final_size * entry_price
        position_data["margin_usdt"] = (
            position_data["notional_value_usdt"]
            if leverage == 1
            else position_data["notional_value_usdt"] / leverage
        )

        # Final validation: Ensure quantity is properly rounded to step size
        # This prevents "Quantity should be divisible by X" errors from exchange
        final_step_size = self._get_quantity_step_size(symbol, entry_price)
        final_quantity = position_data["size"]

        # Re-round to ensure it matches step size exactly
        if final_step_size == 0.01:
            final_quantity = int(final_quantity * 100) / 100.0
        elif final_step_size == 0.1:
            final_quantity = int(final_quantity * 10) / 10.0
        elif final_step_size == 1.0:
            final_quantity = int(final_quantity)
        else:
            final_quantity = int(final_quantity / final_step_size) * final_step_size

        # Validate divisibility
        if final_step_size == 1.0:
            if final_quantity != int(final_quantity):
                self.logger.error(
                    f"❌ Quantity {final_quantity} is not divisible by step_size {final_step_size} for {symbol}. "
                    f"Rounded to {int(final_quantity)}"
                )
                final_quantity = int(final_quantity)
        elif abs(final_quantity % final_step_size) > 0.0001:
            # Round to nearest step size
            final_quantity = round(final_quantity / final_step_size) * final_step_size
            self.logger.warning(
                f"⚠️  Quantity {position_data['size']} adjusted to {final_quantity} to match step_size {final_step_size} for {symbol}"
            )

        if final_quantity <= 0:
            self.logger.error(
                f"❌ Final quantity {final_quantity} is invalid for {symbol} (step_size: {final_step_size})"
            )
            return {
                "status": "INVALID_QUANTITY",
                "symbol": symbol,
                "error": f"Final quantity {final_quantity} is invalid",
            }

        position_data["size"] = final_quantity

        # Additional margin check before placing order
        # Recalculate margin requirement with final quantity
        leverage = self.config.get("market", {}).get("leverage", 1)
        final_notional = entry_price * final_quantity
        final_margin_usdt = (
            final_notional / leverage if leverage > 1 else final_notional
        )

        # Use existing currency and usdt_rate from earlier in the function
        if currency == "INR" and usdt_rate:
            final_margin_account = final_margin_usdt * usdt_rate
        else:
            final_margin_account = final_margin_usdt

        # Check if we have enough balance (consistent with position sizing logic)
        fee_buffer = self.config.get("trading", {}).get("fee_buffer", 0.02)
        max_balance_per_trade = self.config.get("trading", {}).get(
            "max_balance_per_trade", 0.20
        )
        available_balance = account_balance * max_balance_per_trade * (1 - fee_buffer)

        if final_margin_account > available_balance:
            self.logger.error(
                f"❌ Insufficient funds for {symbol}: "
                f"Required margin: {final_margin_account:.2f} {currency}, "
                f"Available: {available_balance:.2f} {currency} ({max_balance_per_trade * 100:.1f}% of {account_balance:.2f} {currency})"
            )
            return {
                "status": "INSUFFICIENT_FUNDS",
                "symbol": symbol,
                "error": f"Insufficient funds: need {final_margin_account:.2f} {currency}, have {available_balance:.2f} {currency}",
            }

        # Determine order side for exchange
        order_side = "buy" if side.lower() == "long" else "sell"

        # Get order type
        order_type = self.execution_config.get("order_type", "limit").upper()

        # For limit orders, adjust price to meet exchange requirements
        # CoinDCX has price range restrictions based on current market price
        if order_type == "LIMIT":
            # Get buffer percentages from config
            min_limit_buffer_pct = self.execution_config.get(
                "limit_price_min_buffer_pct", 0.001
            )  # Default 0.1% minimum buffer
            max_limit_buffer_pct = self.execution_config.get(
                "limit_price_max_buffer_pct", 0.002
            )  # Default 0.2% maximum buffer

            # Get current market price to adjust limit price appropriately
            try:
                ticker = await self.api.get_ticker(symbol)
                if ticker and "last_price" in ticker:
                    current_market_price = float(ticker["last_price"])

                    if side.lower() == "short":
                        # For SHORT (sell) limit orders, price must be above current market price
                        # But keep it reasonable: only min-max% above to avoid being too far from market
                        # This prevents setting limit price above day's high or too far from current price

                        # Calculate limit price with small buffer above current price
                        limit_price_with_buffer = current_market_price * (
                            1 + min_limit_buffer_pct
                        )

                        # If entry_price is provided and is reasonable (within 0.2% above current), use it
                        # Otherwise, use current price + small buffer
                        if entry_price > current_market_price:
                            # Entry price is already above current (good for SHORT)
                            # But cap it to max 0.2% above current to avoid being too far
                            max_allowed_price = current_market_price * (
                                1 + max_limit_buffer_pct
                            )
                            if entry_price <= max_allowed_price:
                                # Entry price is reasonable, use it
                                adjusted_entry_price = entry_price
                            else:
                                # Entry price is too far above, cap it to max buffer
                                adjusted_entry_price = max_allowed_price
                                self.logger.warning(
                                    f"⚠️  Limit price {entry_price:.6f} is too far above current price {current_market_price:.6f} "
                                    f"({((entry_price - current_market_price) / current_market_price * 100):.2f}%). "
                                    f"Adjusting to {adjusted_entry_price:.6f} ({max_limit_buffer_pct * 100:.2f}% above current) for SHORT limit order."
                                )
                        else:
                            # Entry price is at or below current price (invalid for SHORT limit)
                            # Use current price + minimum buffer
                            adjusted_entry_price = limit_price_with_buffer
                            self.logger.warning(
                                f"⚠️  Entry price {entry_price:.6f} is at or below current price {current_market_price:.6f}. "
                                f"Adjusting to {adjusted_entry_price:.6f} ({min_limit_buffer_pct * 100:.2f}% above current) for SHORT limit order."
                            )

                        entry_price = adjusted_entry_price
                    elif side.lower() == "long":
                        # For LONG (buy) limit orders, price must be below current market price
                        # But keep it reasonable: only min-max% below to avoid being too far from market

                        # Calculate limit price with small buffer below current price
                        limit_price_with_buffer = current_market_price * (
                            1 - min_limit_buffer_pct
                        )

                        # If entry_price is provided and is reasonable (within 0.2% below current), use it
                        # Otherwise, use current price - small buffer
                        if entry_price < current_market_price:
                            # Entry price is already below current (good for LONG)
                            # But cap it to max 0.2% below current to avoid being too far
                            min_allowed_price = current_market_price * (
                                1 - max_limit_buffer_pct
                            )
                            if entry_price >= min_allowed_price:
                                # Entry price is reasonable, use it
                                adjusted_entry_price = entry_price
                            else:
                                # Entry price is too far below, cap it to max buffer
                                adjusted_entry_price = min_allowed_price
                                self.logger.warning(
                                    f"⚠️  Limit price {entry_price:.6f} is too far below current price {current_market_price:.6f} "
                                    f"({((current_market_price - entry_price) / current_market_price * 100):.2f}%). "
                                    f"Adjusting to {adjusted_entry_price:.6f} ({max_limit_buffer_pct * 100:.2f}% below current) for LONG limit order."
                                )
                        else:
                            # Entry price is at or above current price (invalid for LONG limit)
                            # Use current price - minimum buffer
                            adjusted_entry_price = limit_price_with_buffer
                            self.logger.warning(
                                f"⚠️  Entry price {entry_price:.6f} is at or above current price {current_market_price:.6f}. "
                                f"Adjusting to {adjusted_entry_price:.6f} ({min_limit_buffer_pct * 100:.2f}% below current) for LONG limit order."
                            )

                        entry_price = adjusted_entry_price
            except Exception as e:
                # If we can't get current price, log warning but proceed with original entry_price
                # The exchange will reject it if invalid, and we'll catch that error
                self.logger.warning(
                    f"⚠️  Could not fetch current price to adjust limit price for {symbol}: {e}. "
                    f"Using original entry_price {entry_price:.6f}. Exchange may reject if invalid."
                )

        # Execution kill-switch: skip exchange placement but still return data for logging
        if not self.execution_enabled:
            self.logger.warning(
                "⚠️  Order execution disabled via config (execution.execute_orders=false). "
                "Skipping exchange placement but returning log data."
            )
            return {
                "status": "SKIPPED_EXECUTION_DISABLED",
                "symbol": symbol,
                "side": side,
                "order_type": order_type,
                "price": entry_price,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "quantity": position_data["size"],
            }

        # Paper trading mode
        if self.mode == "paper":
            return await self._execute_paper_trade(
                symbol, side, entry_price, stop_loss, take_profit, position_data
            )

        # Live trading
        try:
            # Place entry order
            order = await self.api.place_order(
                pair=symbol,
                side=order_side,
                order_type=order_type,
                quantity=position_data["size"],
                price=entry_price if order_type == "LIMIT" else None,
                stop_loss=stop_loss,
                take_profit=take_profit,
            )
        except ValueError as ve:
            # Handle specific errors like "Instrument is not active" or quantity limits
            error_msg = str(ve)
            if "Instrument is not active" in error_msg or "422" in error_msg:
                self.logger.warning(
                    f"⚠️  Skipping {symbol}: Instrument not active or invalid. "
                    f"This symbol may not be available for futures trading."
                )
                return None
            elif "Quantity" in error_msg and "exceeds" in error_msg:
                self.logger.warning(f"⚠️  Skipping {symbol}: {error_msg}")
                return None
            elif "Price out of range for limit order" in error_msg:
                # Price range restriction - switch to market order
                self.logger.warning(
                    f"⚠️  Limit order price out of range for {symbol}. Switching to market order."
                )
                try:
                    order = await self.api.place_order(
                        pair=symbol,
                        side=order_side,
                        order_type="MARKET",
                        quantity=position_data["size"],
                        price=None,  # Market orders don't need price
                        stop_loss=stop_loss,
                        take_profit=take_profit,
                    )
                    # Continue with order processing below
                except Exception as market_error:
                    self.logger.error(
                        f"Error placing market order for {symbol}: {market_error}"
                    )
                    return None
            else:
                raise

            # Get position_id from order response (needed for SL/TP updates later)
            position_id = order.get("position_id") or order.get("id", "")

            # Note: Stop loss and take profit are included in the order object
            # when creating the order, so no separate API call needed here.
            # We'll use create_stop_loss_take_profit() only for trailing stop updates.

            # Track position
            position = {
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "entry_time": datetime.now().isoformat(),
                "size": position_data["size"],
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "order_id": order.get("id", ""),
                "position_id": position_id,  # Store position_id for SL/TP updates
                "status": "open",
                "risk_amount": position_data["risk_amount"],
            }

            self.open_positions[symbol] = position

            self.logger.info(
                f"🚀🚀🚀 Order placed: {symbol} {side.upper()} "
                f"Size={position_data['size']:.4f} @ {entry_price:.4f} "
                f"SL={stop_loss:.4f} TP={take_profit:.4f}"
            )

            return order

        except Exception as e:
            self.logger.error(f"Error executing trade for {symbol}: {e}")
            return None

    async def _execute_paper_trade(
        self,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        position_data: dict,
    ) -> dict:
        """Execute a paper trade (simulation)."""
        position = {
            "symbol": symbol,
            "side": side,
            "entry_price": entry_price,
            "entry_time": datetime.now().isoformat(),
            "size": position_data["size"],
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "order_id": f"PAPER_{int(time.time())}",
            "status": "open",
            "risk_amount": position_data["risk_amount"],
            "paper_trade": True,
        }

        self.open_positions[symbol] = position

        self.logger.info(
            f"🚀🚀🚀 [PAPER] Order placed: {symbol} {side.upper()} "
            f"Size={position_data['size']:.4f} @ {entry_price:.4f} "
            f"SL={stop_loss:.4f} TP={take_profit:.4f}"
        )

        return position

    async def check_positions(
        self,
        current_prices: Dict[str, float],
        market_data: Optional[Dict[str, pd.DataFrame]] = None,
    ) -> List[dict]:
        """
        Check open positions and update status with trailing stop loss.

        Args:
            current_prices: Dict of symbol -> current price
            market_data: Optional dict of symbol -> DataFrame for ATR calculation

        Returns:
            List of closed positions
        """
        closed_positions = []

        for symbol, position in list(self.open_positions.items()):
            if symbol not in current_prices:
                continue

            current_price = current_prices[symbol]
            side = position["side"]
            stop_loss = position["stop_loss"]
            take_profit = position["take_profit"]

            # Update trailing stop loss if enabled
            atr_value = None
            if market_data and symbol in market_data:
                # Get ATR if available
                df = market_data[symbol]
                if "atr" in self.indicators:
                    atr_value = self.indicators["atr"].calculate(df)

            # Update trailing stop loss AND take profit
            new_stop_loss, new_take_profit = (
                self.trailing_stop.update_stop_loss_and_take_profit(
                    position, current_price, atr_value
                )
            )

            updated = False
            position_id = position.get("position_id")

            if new_stop_loss:
                # Update position with new stop loss
                position["stop_loss"] = new_stop_loss
                position["stop_loss_updated"] = datetime.now().isoformat()
                stop_loss = new_stop_loss  # Use updated stop loss for checks
                updated = True
                self.logger.info(
                    f"📈 Trailing SL updated for {symbol} {side.upper()}: "
                    f"SL={new_stop_loss:.4f}"
                )

            if new_take_profit:
                # Update position with new take profit
                position["take_profit"] = new_take_profit
                position["take_profit_updated"] = datetime.now().isoformat()
                take_profit = new_take_profit  # Use updated take profit for checks
                updated = True
                self.logger.info(
                    f"📈 Trailing TP updated for {symbol} {side.upper()}: "
                    f"TP={new_take_profit:.4f}"
                )

            # Update SL/TP on exchange if position_id is available and in live mode
            if (
                updated
                and position_id
                and self.mode == "live"
                and not position.get("paper_trade", False)
            ):
                try:
                    await self.api.create_stop_loss_take_profit(
                        position_id=position_id,
                        stop_loss_price=new_stop_loss if new_stop_loss else None,
                        take_profit_price=new_take_profit if new_take_profit else None,
                    )
                    self.logger.info(
                        f"✅ Updated SL/TP on exchange for {symbol} (position_id: {position_id})"
                    )
                except Exception as update_error:
                    self.logger.warning(
                        f"⚠️  Could not update SL/TP on exchange for {symbol}: {update_error}. "
                        f"Bot will continue managing SL/TP internally."
                    )

            if updated:
                pass  # No state saving needed - positions are fetched from API

            # Check stop loss
            if side == "long":
                if current_price <= stop_loss:
                    closed_pos = await self._close_position(
                        symbol, "stop_loss", current_price
                    )
                    if closed_pos:
                        closed_positions.append(closed_pos)
                elif current_price >= take_profit:
                    closed_pos = await self._close_position(
                        symbol, "take_profit", current_price
                    )
                    if closed_pos:
                        closed_positions.append(closed_pos)
            else:  # short
                if current_price >= stop_loss:
                    closed_pos = await self._close_position(
                        symbol, "stop_loss", current_price
                    )
                    if closed_pos:
                        closed_positions.append(closed_pos)
                elif current_price <= take_profit:
                    closed_pos = await self._close_position(
                        symbol, "take_profit", current_price
                    )
                    if closed_pos:
                        closed_positions.append(closed_pos)

        return closed_positions

    async def _close_position(
        self, symbol: str, reason: str, exit_price: float
    ) -> Optional[dict]:
        """Close a position."""
        if symbol not in self.open_positions:
            return None

        position = self.open_positions.pop(symbol)
        position["exit_price"] = exit_price
        position["exit_time"] = datetime.now().isoformat()
        position["exit_reason"] = reason
        position["status"] = "closed"

        # Calculate P&L
        side = position["side"]
        entry_price = position["entry_price"]
        size = position["size"]

        if side == "long":
            pnl = (exit_price - entry_price) * size
            pnl_pct = ((exit_price - entry_price) / entry_price) * 100
        else:  # short
            pnl = (entry_price - exit_price) * size
            pnl_pct = ((entry_price - exit_price) / entry_price) * 100

        position["pnl"] = pnl
        position["pnl_percent"] = pnl_pct

        # Close in live mode
        if self.mode == "live" and not position.get("paper_trade", False):
            try:
                # Use dedicated exit endpoint if position_id is available
                position_id = position.get("position_id")
                if position_id:
                    # Use the dedicated exit endpoint (closes entire position)
                    await self.api.exit_position(position_id)
                    self.logger.info(
                        f"✅ Closed position {symbol} using exit endpoint (position_id: {position_id})"
                    )
                else:
                    # Fallback: Use place_order with opposite side (if position_id not available)
                    order_side = "sell" if side == "long" else "buy"
                    await self.api.place_order(
                        pair=symbol, side=order_side, order_type="MARKET", quantity=size
                    )
                    self.logger.info(
                        f"✅ Closed position {symbol} using place_order (no position_id available)"
                    )
            except Exception as e:
                self.logger.error(f"Error closing position {symbol}: {e}")

        self.logger.info(
            f"Position closed: {symbol} {side.upper()} "
            f"Exit={exit_price:.4f} Reason={reason} "
            f"P&L={pnl:.2f} USDT ({pnl_pct:.2f}%)"
        )

        return position

    def get_open_positions(self) -> Dict[str, dict]:
        """Get all open positions."""
        return self.open_positions.copy()

    def has_position(self, symbol: str) -> bool:
        """Check if we have an open position for symbol."""
        return symbol in self.open_positions
