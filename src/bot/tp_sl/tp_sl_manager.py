import os
import sys
import time
import json
import hmac
import hashlib
import httpx
import asyncio
import random
from typing import Dict, List, Optional, Tuple
from datetime import datetime
from collections import deque
from dotenv import load_dotenv
from bot.indicators.atr import ATR  # noqa: E402
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402

# Add src to path for imports
# File is at: src/bot/tp_sl/tp_sl_manager.py
# Need to go up to project root, then add src/
project_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
)
src_path = os.path.join(project_root, "src")
if os.path.exists(src_path):
    sys.path.insert(0, src_path)
else:
    # Fallback: try relative to current file
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from bot.core.trailing_stop import TrailingStopManager  # noqa: E402
from bot.core.logger import setup_logger  # noqa: E402
from bot.core.config_loader import load_config  # noqa: E402


class TPSLManager:
    """Standalone service for managing TP/SL on active positions."""

    def __init__(self, config_path: Optional[str] = None):
        """Initialize the TP/SL manager."""
        # Load environment variables
        load_dotenv()

        if config_path is None:
            config_path = os.path.join(project_root, "configs", "shared.yaml")

        # Load configuration (shared+service split aware)
        self.config = load_config(config_path)

        # Initialize logger
        log_level = self.config.get("logging", {}).get("level", "INFO")
        log_file = self.config.get("logging", {}).get("file", "logs/tp_sl_manager.log")
        self.logger = setup_logger("tp_sl_manager", log_level, log_file)
        self.logger.info("=" * 70)
        self.logger.info("TP/SL Management Service Starting")
        self.logger.info("=" * 70)

        # Get API credentials
        self.api_key = os.getenv("COINDCX_API_KEY") or self.config.get("api", {}).get(
            "api_key", ""
        )
        self.api_secret = os.getenv("COINDCX_API_SECRET") or self.config.get(
            "api", {}
        ).get("api_secret", "")
        self.secret_bytes = (
            bytes(self.api_secret, encoding="utf-8") if self.api_secret else None
        )
        self.base_url = self.config.get("api", {}).get(
            "base_url", "https://api.coindcx.com"
        )

        if not self.api_key or not self.api_secret:
            self.logger.error("❌ API credentials not found. Cannot run TP/SL manager.")
            self.logger.error(
                "   Set COINDCX_API_KEY and COINDCX_API_SECRET environment variables."
            )
            sys.exit(1)

        # Public API client for klines (ATR)
        self.api_client = CoinDCXAPI(
            self.api_key,
            self.api_secret,
            self.base_url,
            self.logger,
            use_futures=True,
            config=self.config,
        )

        # Initialize trailing stop manager
        self.trailing_stop = TrailingStopManager(self.config, self.logger)

        # API endpoints
        self.positions_url = (
            "https://api.coindcx.com/exchange/v1/derivatives/futures/positions"
        )
        self.tpsl_url = "https://api.coindcx.com/exchange/v1/derivatives/futures/positions/create_tpsl"
        self.orderbook_url = "https://public.coindcx.com/market_data/orderbook"
        self.place_order_url = (
            "https://api.coindcx.com/exchange/v1/derivatives/futures/orders/create"
        )
        self.update_leverage_url = "https://api.coindcx.com/exchange/v1/derivatives/futures/positions/update_leverage"
        self.edit_order_url = (
            "https://api.coindcx.com/exchange/v1/derivatives/futures/orders/edit"
        )
        self.list_orders_url = (
            "https://api.coindcx.com/exchange/v1/derivatives/futures/orders"
        )

        # Check interval (from config or default)
        self.check_interval = self.config.get("tp_sl_service", {}).get(
            "check_interval_seconds", 5
        )  # Default 5 seconds

        # Test mode: randomly adjust TP/SL by 1 INR each cycle
        self.test_mode = self.config.get("tp_sl_service", {}).get("test_mode", False)
        self.test_adjustment_amount = self.config.get("tp_sl_service", {}).get(
            "test_adjustment_amount", 1.0
        )  # 1 INR by default

        # Track positions
        self.tracked_positions: Dict[str, dict] = {}  # position_id -> position dict
        # Track recent prices per symbol for simple ATR estimation
        self.price_history: Dict[str, deque] = {}
        self.atr_period = (
            self.config.get("indicators", {}).get("atr", {}).get("period", 14)
        )
        self.atr_interval = self.config.get("tp_sl_service", {}).get(
            "atr_interval", "5m"
        )
        self.atr_limit = self.config.get("tp_sl_service", {}).get("atr_limit", 120)
        self.atr_indicator = ATR(self.config)

        # Track pending limit orders (orders that haven't filled yet)
        self.tracked_orders: Dict[str, dict] = {}  # order_id -> order dict

        # Limit order update settings
        tp_sl_config = self.config.get("tp_sl_service", {})
        self.update_limit_orders_enabled = tp_sl_config.get("update_limit_orders", True)
        self.limit_order_price_threshold_pct = tp_sl_config.get(
            "limit_order_price_threshold_pct", 0.01
        )  # Default 1% threshold

        # Get limit price buffer settings from execution config
        execution_config = self.config.get("execution", {})
        self.limit_price_min_buffer_pct = execution_config.get(
            "limit_price_min_buffer_pct", 0.0002
        )
        self.limit_price_max_buffer_pct = execution_config.get(
            "limit_price_max_buffer_pct", 0.0002
        )

        # HTTP client (will be initialized in run())
        self.client: Optional[httpx.AsyncClient] = None

        # Partial profit taking settings
        trailing_config = self.config.get("trailing_stop", {})
        self.partial_profit_enabled = trailing_config.get(
            "partial_profit_enabled", False
        )
        self.partial_profit_pct = trailing_config.get("partial_profit_pct", 0.008)
        self.partial_profit_size = trailing_config.get("partial_profit_size", 0.5)

        # Dynamic leverage increase settings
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

        # Track positions that have had leverage increased (to avoid doing it multiple times)
        self.leverage_increased_positions: set = set()

        # Stop loss and take profit thresholds from risk_management config
        risk_config = self.config.get("risk_management", {})

        # Stop Loss thresholds
        # stop_loss_max: MAXIMUM SL threshold - SL should NEVER exceed this
        # For SHORT: SL should NEVER be more than stop_loss_max% above entry
        # For LONG: SL should NEVER be more than stop_loss_max% below entry
        self.max_stop_loss_pct = risk_config.get("stop_loss_max", 0.007)
        # stop_loss_min: MINIMUM SL threshold - SL should NEVER go tighter than this
        # For SHORT: SL should NEVER be less than stop_loss_min% above entry
        # For LONG: SL should NEVER be less than stop_loss_min% below entry
        self.min_stop_loss_pct = risk_config.get("stop_loss_min", 0.004)
        # stop_loss_percent: Default SL percentage for initial setup
        self.default_stop_loss_pct = risk_config.get("stop_loss_percent", 0.005)

        # Take Profit thresholds
        # take_profit_min: MINIMUM TP threshold - TP should NEVER go below this
        # For SHORT: TP should NEVER be less than take_profit_min% below entry
        # For LONG: TP should NEVER be less than take_profit_min% above entry
        self.min_take_profit_pct = risk_config.get("take_profit_min", 0.014)
        # take_profit_max: MAXIMUM TP threshold - TP should NEVER exceed this (if you want to cap it)
        # For SHORT: TP should NEVER be more than take_profit_max% below entry
        # For LONG: TP should NEVER be more than take_profit_max% above entry
        self.max_take_profit_pct = risk_config.get("take_profit_max", 0.02)
        # take_profit_percent: Default TP percentage for initial setup
        self.default_take_profit_pct = risk_config.get("take_profit_percent", 0.017)

        self.logger.info("✅ TP/SL Manager initialized")
        self.logger.info(
            f"   🛡️  Stop Loss: min={self.min_stop_loss_pct * 100:.2f}%, max={self.max_stop_loss_pct * 100:.2f}%, default={self.default_stop_loss_pct * 100:.2f}% (from risk_management config)"
        )
        self.logger.info(
            f"   🎯 Take Profit: min={self.min_take_profit_pct * 100:.2f}%, max={self.max_take_profit_pct * 100:.2f}%, default={self.default_take_profit_pct * 100:.2f}% (from risk_management config)"
        )
        self.logger.info(f"   Check interval: {self.check_interval} seconds")
        if self.partial_profit_enabled:
            self.logger.info(
                f"   💰 Partial profit taking: ENABLED (take {self.partial_profit_size * 100:.0f}% at {self.partial_profit_pct * 100:.2f}% profit)"
            )
        if self.leverage_increase_enabled:
            self.logger.info(
                f"   📈 Dynamic leverage increase: ENABLED (increase by {self.leverage_increase_multiplier}x after {self.leverage_increase_profit_pct * 100:.2f}% profit, max {self.max_leverage}x)"
            )
        if self.test_mode:
            self.logger.warning(
                f"⚠️  TEST MODE ENABLED: TP/SL will be randomly adjusted by {self.test_adjustment_amount} INR each cycle"
            )
        self.logger.info("=" * 70)

    def _get_price_precision(
        self, price: float, reference_price: Optional[float] = None
    ) -> int:
        """
        Determine the number of decimal places for price rounding based on price range.
        Uses same logic as CoinDCX API requirements.
        Enhanced precision for better accuracy in stop loss/take profit calculations.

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

    def _generate_signature(self, body: dict) -> str:
        """Generate HMAC signature for authenticated requests."""
        if not self.secret_bytes:
            raise ValueError("API secret not available")
        json_body = json.dumps(body, separators=(",", ":"))
        signature = hmac.new(
            self.secret_bytes, json_body.encode(), hashlib.sha256
        ).hexdigest()
        return signature

    def _get_headers(self, body: dict) -> dict:
        """Get request headers with authentication."""
        signature = self._generate_signature(body)
        return {
            "Content-Type": "application/json",
            "X-AUTH-APIKEY": self.api_key,
            "X-AUTH-SIGNATURE": signature,
        }

    def _compute_atr_pct(self, symbol: str, current_price: float) -> Optional[float]:
        """
        Lightweight ATR% estimator using recent mid-prices.
        Uses rolling mean of absolute price changes over atr_period.
        """
        if current_price is None or current_price <= 0:
            return None

        history = self.price_history.setdefault(symbol, deque(maxlen=200))
        history.append(current_price)

        if len(history) < self.atr_period + 1:
            return None

        # Compute absolute differences between consecutive prices
        diffs = [abs(history[i] - history[i - 1]) for i in range(1, len(history))]
        if len(diffs) < self.atr_period:
            return None

        atr = sum(diffs[-self.atr_period :]) / self.atr_period
        atr_pct = atr / current_price
        return atr_pct

    async def fetch_active_positions(self) -> List[dict]:
        """
        Fetch all active futures positions from CoinDCX.

        Returns:
            List of active position dictionaries
        """
        try:
            timeStamp = int(round(time.time() * 1000))
            body = {"timestamp": timeStamp, "margin_currency_short_name": ["USDT"]}

            json_body = json.dumps(body, separators=(",", ":"))
            headers = self._get_headers(body)

            self.logger.info("🔍 Fetching active positions from CoinDCX...")
            if not self.client:
                self.logger.error("HTTP client not initialized")
                return []
            response = await self.client.post(
                self.positions_url, content=json_body, headers=headers
            )
            response.raise_for_status()
            data = response.json()

            # Parse response (handle different formats)
            positions = []
            if isinstance(data, list):
                positions = data
            elif isinstance(data, dict):
                positions = (
                    data.get("data", [])
                    or data.get("positions", [])
                    or data.get("result", [])
                    or []
                )

            # Filter to only active positions (non-zero mark_price)
            active_positions = []
            for pos in positions:
                mark_price = pos.get("mark_price") or pos.get("markPrice") or 0
                if mark_price and float(mark_price) != 0:
                    active_positions.append(pos)

            self.logger.info(f"✅ Found {len(active_positions)} active position(s)")
            return active_positions

        except httpx.HTTPError as e:
            self.logger.error(f"❌ HTTP Error fetching positions: {e}")
            if hasattr(e, "response") and e.response is not None:  # type: ignore
                self.logger.error(f"   Response: {e.response.text}")  # type: ignore
            return []
        except Exception as e:
            self.logger.error(f"❌ Error fetching positions: {e}")
            return []

    async def get_current_price(self, symbol: str) -> Optional[float]:
        """
        Get current market price for a symbol.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")

        Returns:
            Current price or None if unavailable
        """
        try:
            # Convert symbol to pair format (e.g., BTCUSDT -> B-BTC_USDT)
            pair = self._symbol_to_pair(symbol)
            if not pair:
                self.logger.warning(
                    f"⚠️  Could not convert symbol {symbol} to pair format"
                )
                return None

            # Fetch orderbook
            if not self.client:
                self.logger.warning(f"⚠️  HTTP client not initialized for {symbol}")
                return None
            url = self.orderbook_url
            params = {"pair": pair}

            response = await self.client.get(url, params=params, timeout=5.0)
            response.raise_for_status()
            orderbook = response.json()

            if orderbook and isinstance(orderbook, dict):
                asks = orderbook.get("asks", {})
                bids = orderbook.get("bids", {})

                if asks and bids:
                    # Get best ask and best bid
                    ask_prices = sorted([float(p) for p in asks.keys()])
                    bid_prices = sorted([float(p) for p in bids.keys()], reverse=True)

                    if ask_prices and bid_prices:
                        best_ask = ask_prices[0]
                        best_bid = bid_prices[0]
                        current_price = (best_ask + best_bid) / 2.0
                        return current_price

            # Fallback: try trade_history
            try:
                if not self.client:
                    return None
                trade_url = "https://public.coindcx.com/market_data/trade_history"
                params = {"pair": pair, "limit": 1}
                response = await self.client.get(trade_url, params=params, timeout=5.0)
                response.raise_for_status()
                trades = response.json()

                if trades and isinstance(trades, list) and len(trades) > 0:
                    latest_trade = trades[0]
                    if isinstance(latest_trade, dict):
                        price = latest_trade.get("p")
                        if price is not None:
                            return float(price)
            except Exception:
                pass

            return None

        except Exception as e:
            self.logger.debug(f"Error fetching price for {symbol}: {e}")
            return None

    def _symbol_to_pair(self, symbol: str) -> Optional[str]:
        """
        Convert symbol to CoinDCX pair format.
        Examples: BTCUSDT -> B-BTC_USDT, ETHUSDT -> B-ETH_USDT
        """
        if symbol.endswith("USDT"):
            base = symbol[:-4]  # Remove USDT
            return f"B-{base}_USDT"
        return None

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

    def _parse_position(self, api_position: dict) -> Optional[dict]:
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
                # Try to infer from active_pos (negative = short, positive = long)
                active_pos = api_position.get("active_pos", 0)
                side = "long" if float(active_pos) > 0 else "short"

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

            # If no SL/TP set, calculate from risk_management config defaults
            if not current_sl or not current_tp:
                # Use default percentages from risk_management config (already loaded in __init__)
                if not current_sl:
                    if side == "long":
                        current_sl = entry_price * (1 - self.default_stop_loss_pct)
                    else:
                        current_sl = entry_price * (1 + self.default_stop_loss_pct)

                if not current_tp:
                    if side == "long":
                        current_tp = entry_price * (1 + self.default_take_profit_pct)
                    else:
                        current_tp = entry_price * (1 - self.default_take_profit_pct)

            # Get size from active_pos (absolute value for size)
            # active_pos is negative for short positions, positive for long
            active_pos = api_position.get("active_pos", 0)
            size = abs(float(active_pos)) if active_pos else 0

            # Get leverage from API or use default from config
            leverage = api_position.get("leverage") or api_position.get(
                "leverage_multiplier"
            )
            if leverage:
                leverage = int(float(leverage))
            else:
                # Fallback to config default if not in API response
                leverage = self.config.get("market", {}).get("leverage", 1)

            position = {
                "position_id": position_id,
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "stop_loss": current_sl,
                "take_profit": current_tp,
                "size": size,
                "leverage": leverage,
                "entry_time": api_position.get("created_at")
                or datetime.now().isoformat(),
                "status": "open",
            }

            return position

        except Exception as e:
            self.logger.error(f"Error parsing position: {e}")
            return None

    def _symbol_to_pair_for_order(self, symbol: str) -> Optional[str]:
        """
        Convert symbol to CoinDCX pair format for order placement.
        Examples: BTCUSDT -> B-BTC_USDT, ETHUSDT -> B-ETH_USDT
        """
        if symbol.endswith("USDT"):
            base = symbol[:-4]  # Remove USDT
            return f"B-{base}_USDT"
        return None

    async def execute_partial_profit(
        self, position: dict, current_price: float
    ) -> bool:
        """
        Execute partial profit taking by placing an opposite order.

        Args:
            position: Position dictionary with symbol, side, size, etc.
            current_price: Current market price

        Returns:
            True if successful, False otherwise
        """
        symbol = position.get("symbol")
        if not symbol:
            self.logger.error(
                "Invalid position data for partial profit: missing symbol"
            )
            return False

        try:
            side = position.get("side", "long")
            current_size = position.get("size", 0)

            if current_size <= 0:
                self.logger.error(
                    f"Invalid position data for partial profit: {symbol}, size={current_size}"
                )
                return False

            # Calculate partial size to close
            raw_partial_size = current_size * self.partial_profit_size

            # Determine step size for this symbol (some pairs require whole numbers)
            step_size = self._get_quantity_step_size(symbol)

            # Round DOWN to nearest step size to ensure we don't exceed position size
            # Use floor division (int) to round DOWN, then round to exact precision
            if step_size == 0.01:
                # Round DOWN to 2 decimal places (0.01)
                partial_size = (int(raw_partial_size * 100)) / 100.0
                partial_size = round(partial_size, 2)  # Ensure exact 2 decimal places
            elif step_size == 0.1:
                # Round DOWN to 1 decimal place (0.1)
                partial_size = (int(raw_partial_size * 10)) / 10.0
                partial_size = round(partial_size, 1)  # Ensure exact 1 decimal place
            elif step_size == 1.0:
                # Round DOWN to whole number
                partial_size = int(raw_partial_size)
                partial_size = float(
                    partial_size
                )  # Ensure it's a clean integer as float
            else:
                # For other step sizes, use the general formula with floor division
                partial_size = (int(raw_partial_size / step_size)) * step_size
                # Round to appropriate precision based on step_size
                if step_size >= 1.0:
                    partial_size = round(partial_size, 0)
                elif step_size >= 0.1:
                    partial_size = round(partial_size, 1)
                else:
                    partial_size = round(partial_size, 2)

            # Ensure minimum size (at least the step size)
            if partial_size < step_size:
                self.logger.warning(
                    f"⚠️  Partial size {partial_size:.4f} too small for {symbol} (min: {step_size}), skipping partial profit"
                )
                return False

            # Convert symbol to pair format
            pair = self._symbol_to_pair_for_order(symbol)
            if not pair:
                self.logger.error(f"Could not convert symbol {symbol} to pair format")
                return False

            # Determine opposite side for closing
            # LONG position -> SELL to close
            # SHORT position -> BUY to close
            order_side = "sell" if side == "long" else "buy"

            # Prepare order body
            timeStamp = int(round(time.time() * 1000))
            order_body = {
                "timestamp": timeStamp,
                "order": {
                    "side": order_side,
                    "pair": pair,
                    "order_type": "market_order",  # Use market order for immediate execution
                    "total_quantity": partial_size,
                    "leverage": self.config.get("market", {}).get("leverage", 1),
                },
            }

            # Add margin currency for 1x leverage (USDT)
            leverage = self.config.get("market", {}).get("leverage", 1)
            if leverage == 1:
                order_body["order"]["margin_currency_short_name"] = "USDT"

            json_body = json.dumps(order_body, separators=(",", ":"))
            headers = self._get_headers(order_body)

            # Log with appropriate precision based on step size
            if step_size == 0.01:
                size_format = f"{partial_size:.2f}"
            elif step_size == 0.1:
                size_format = f"{partial_size:.1f}"
            else:
                size_format = f"{partial_size:.0f}"

            self.logger.info(
                f"💰 Executing partial profit for {symbol} {side.upper()}: "
                f"Closing {size_format} of {current_size:.2f} ({self.partial_profit_size * 100:.0f}%) "
                f"(raw: {raw_partial_size:.4f}, step_size: {step_size})"
            )

            if not self.client:
                self.logger.error("HTTP client not initialized")
                return False
            response = await self.client.post(
                self.place_order_url, content=json_body, headers=headers, timeout=10.0
            )
            response.raise_for_status()
            result = response.json()

            # Update position size in tracking
            new_size = current_size - partial_size
            position["size"] = round(new_size, 2)
            position["partial_profit_taken"] = True
            position["partial_profit_time"] = datetime.now().isoformat()

            self.logger.info(
                f"✅ Partial profit executed for {symbol}: "
                f"Closed {partial_size:.2f}, Remaining: {new_size:.2f}"
            )
            self.logger.debug(f"   API Response: {json.dumps(result, indent=2)}")

            return True

        except httpx.HTTPError as e:
            self.logger.error(
                f"❌ HTTP Error executing partial profit for {symbol}: {e}"
            )
            if hasattr(e, "response") and e.response is not None:  # type: ignore
                self.logger.error(f"   Response: {e.response.text}")  # type: ignore
            return False
        except Exception as e:
            self.logger.error(f"❌ Error executing partial profit for {symbol}: {e}")
            import traceback

            self.logger.error(traceback.format_exc())
            return False

    async def increase_position_leverage(
        self, position: dict, current_price: float
    ) -> bool:
        """
        Increase leverage on an existing position using CoinDCX update_leverage endpoint.
        This is done after break-even is crossed to maximize profits.

        Uses: POST /exchange/v1/derivatives/futures/positions/update_leverage

        Args:
            position: Position dictionary with symbol, side, size, leverage, position_id, etc.
            current_price: Current market price

        Returns:
            True if successful, False otherwise
        """
        symbol = position.get("symbol")
        position_id = position.get("position_id")
        if not symbol:
            self.logger.error(
                "Invalid position data for leverage increase: missing symbol"
            )
            return False

        try:
            current_leverage = position.get("leverage", 1)

            # Calculate new leverage (multiply by configured factor, but cap at max)
            new_leverage = min(
                int(current_leverage * self.leverage_increase_multiplier),
                self.max_leverage,
            )

            # Don't increase if already at max leverage
            if new_leverage <= current_leverage:
                self.logger.info(
                    f"⚠️  Leverage already at maximum ({current_leverage}x) or would exceed max ({self.max_leverage}x) for {symbol}"
                )
                return False

            # Convert symbol to pair format
            pair = self._symbol_to_pair_for_order(symbol)
            if not pair:
                self.logger.error(f"Could not convert symbol {symbol} to pair format")
                return False

            # Determine margin currency (USDT for all leverage levels since we're trading in USDT)
            margin_currency = "USDT"

            # Prepare request body for update_leverage endpoint
            # CoinDCX API requires: timestamp (in SECONDS), leverage (string), margin_currency_short_name (mandatory)
            # and either pair OR id
            timeStamp = int(
                time.time()
            )  # EPOCH timestamp in SECONDS (not milliseconds)
            leverage_body = {
                "timestamp": timeStamp,
                "leverage": str(new_leverage),  # API expects string
                "margin_currency_short_name": margin_currency,  # Mandatory: INR or USDT
            }

            # Use position_id if available, otherwise use pair
            if position_id:
                leverage_body["id"] = str(position_id)
            else:
                leverage_body["pair"] = pair

            json_body = json.dumps(leverage_body, separators=(",", ":"))
            headers = self._get_headers(leverage_body)

            self.logger.info(
                f"📈 Updating leverage for {symbol}: "
                f"{current_leverage}x → {new_leverage}x "
                f"(position_id: {position_id or 'N/A'}, pair: {pair})"
            )

            # Make API request to update_leverage endpoint
            if not self.client:
                self.logger.error("HTTP client not initialized")
                return False

            response = await self.client.post(
                self.update_leverage_url,
                content=json_body,
                headers=headers,
                timeout=10.0,
            )

            if response.status_code == 200:
                response.json()  # Verify response is valid JSON
                # Update position leverage in tracking
                position["leverage"] = new_leverage
                self.logger.info(
                    f"✅ Leverage updated for {symbol}: {current_leverage}x → {new_leverage}x"
                )
                return True
            else:
                error_msg = response.text
                self.logger.error(
                    f"❌ Failed to update leverage for {symbol}: "
                    f"Status {response.status_code}, Response: {error_msg}"
                )
                return False

        except httpx.HTTPError as e:
            self.logger.error(f"❌ HTTP Error updating leverage for {symbol}: {e}")
            if hasattr(e, "response") and e.response is not None:  # type: ignore
                self.logger.error(f"   Response: {e.response.text}")  # type: ignore
            return False
        except Exception as e:
            self.logger.error(f"❌ Error updating leverage for {symbol}: {e}")
            import traceback

            self.logger.error(traceback.format_exc())
            return False

    def validate_tpsl_values(
        self,
        position: dict,
        current_price: float,
        new_stop_loss: Optional[float] = None,
        new_take_profit: Optional[float] = None,
    ) -> Tuple[Optional[float], Optional[float], bool]:
        """
        Validate TP/SL values against CoinDCX requirements and risk management ranges.

        For LONG positions:
        - Stop Loss must be BELOW current price
        - Take Profit must be ABOVE current price
        - SL distance must be between min_stop_loss_pct and max_stop_loss_pct
        - TP distance must be between min_take_profit_pct and max_take_profit_pct

        For SHORT positions:
        - Stop Loss must be ABOVE current price
        - Take Profit must be BELOW current price
        - SL distance must be between min_stop_loss_pct and max_stop_loss_pct
        - TP distance must be between min_take_profit_pct and max_take_profit_pct

        Returns:
            (validated_sl, validated_tp, is_valid)
        """
        side = position.get("side", "long")
        entry_price = position.get("entry_price", 0)
        validated_sl = new_stop_loss
        validated_tp = new_take_profit
        is_valid = True

        # Validate Stop Loss
        if new_stop_loss is not None:
            if side == "long":
                # For LONG: SL must be below current price
                if new_stop_loss >= current_price:
                    self.logger.warning(
                        f"⚠️  Invalid SL for LONG: {new_stop_loss:.4f} >= current price {current_price:.4f}. "
                        f"Skipping SL update."
                    )
                    validated_sl = None
                    is_valid = False
            else:  # short
                # For SHORT: SL must be above current price
                if new_stop_loss <= current_price:
                    self.logger.warning(
                        f"⚠️  Invalid SL for SHORT: {new_stop_loss:.4f} <= current price {current_price:.4f}. "
                        f"Skipping SL update."
                    )
                    validated_sl = None
                    is_valid = False

        # Validate Take Profit
        if new_take_profit is not None:
            if side == "long":
                # For LONG: TP must be above current price
                if new_take_profit <= current_price:
                    self.logger.warning(
                        f"⚠️  Invalid TP for LONG: {new_take_profit:.4f} <= current price {current_price:.4f}. "
                        f"Skipping TP update."
                    )
                    validated_tp = None
                    is_valid = False
            else:  # short
                # For SHORT: TP must be below current price
                if new_take_profit >= current_price:
                    self.logger.warning(
                        f"⚠️  Invalid TP for SHORT: {new_take_profit:.4f} >= current price {current_price:.4f}. "
                        f"Skipping TP update."
                    )
                    validated_tp = None
                    is_valid = False

        # ENFORCE RISK MANAGEMENT DISTANCE RANGES
        # Ensure SL and TP are within the configured min/max distance ranges
        if entry_price > 0:
            # Validate Stop Loss distance range
            if validated_sl is not None:
                if side == "long":
                    sl_distance_pct = (entry_price - validated_sl) / entry_price
                else:  # short
                    sl_distance_pct = (validated_sl - entry_price) / entry_price

                # Clamp SL distance within allowed range
                if sl_distance_pct < self.min_stop_loss_pct:
                    # Too tight - expand to minimum allowed distance
                    if side == "long":
                        validated_sl = entry_price * (1 - self.min_stop_loss_pct)
                    else:  # short
                        validated_sl = entry_price * (1 + self.min_stop_loss_pct)
                    self.logger.info(
                        f"🛡️  SL distance {sl_distance_pct:.4f} too tight, clamped to min {self.min_stop_loss_pct:.4f} → {validated_sl:.6f}"
                    )
                elif sl_distance_pct > self.max_stop_loss_pct:
                    # Too wide - tighten to maximum allowed distance
                    if side == "long":
                        validated_sl = entry_price * (1 - self.max_stop_loss_pct)
                    else:  # short
                        validated_sl = entry_price * (1 + self.max_stop_loss_pct)
                    self.logger.info(
                        f"🛡️  SL distance {sl_distance_pct:.4f} too wide, clamped to max {self.max_stop_loss_pct:.4f} → {validated_sl:.6f}"
                    )

            # Validate Take Profit distance range
            if validated_tp is not None:
                if side == "long":
                    tp_distance_pct = (validated_tp - entry_price) / entry_price
                else:  # short
                    tp_distance_pct = (entry_price - validated_tp) / entry_price

                # Clamp TP distance within allowed range
                if tp_distance_pct < self.min_take_profit_pct:
                    # Too tight - expand to minimum allowed distance
                    if side == "long":
                        validated_tp = entry_price * (1 + self.min_take_profit_pct)
                    else:  # short
                        validated_tp = entry_price * (1 - self.min_take_profit_pct)
                    self.logger.info(
                        f"🎯 TP distance {tp_distance_pct:.4f} too tight, clamped to min {self.min_take_profit_pct:.4f} → {validated_tp:.6f}"
                    )
                elif tp_distance_pct > self.max_take_profit_pct:
                    # Too wide - tighten to maximum allowed distance
                    if side == "long":
                        validated_tp = entry_price * (1 + self.max_take_profit_pct)
                    else:  # short
                        validated_tp = entry_price * (1 - self.max_take_profit_pct)
                    self.logger.info(
                        f"🎯 TP distance {tp_distance_pct:.4f} too wide, clamped to max {self.max_take_profit_pct:.4f} → {validated_tp:.6f}"
                    )

        return validated_sl, validated_tp, is_valid

    async def update_tpsl_on_exchange(
        self,
        position_id: str,
        position: dict,
        current_price: float,
        new_stop_loss: Optional[float] = None,
        new_take_profit: Optional[float] = None,
    ) -> bool:
        """
        Update stop loss and/or take profit on CoinDCX exchange.

        IMPORTANT: All calculations use full precision (4+ decimal places).
        Rounding only happens at the very end when sending to exchange API.
        This ensures direction checks and comparisons are accurate.

        Args:
            position_id: Position ID
            position: Position dictionary (for side validation)
            current_price: Current market price (for validation)
            new_stop_loss: New stop loss price (optional, full precision)
            new_take_profit: New take profit price (optional, full precision)

        Returns:
            True if successful, False otherwise
        """
        try:
            # Validate values before sending
            validated_sl, validated_tp, is_valid = self.validate_tpsl_values(
                position, current_price, new_stop_loss, new_take_profit
            )

            # If both are invalid, skip update
            if validated_sl is None and validated_tp is None:
                if not is_valid:
                    self.logger.warning(
                        f"⚠️  Skipping TP/SL update for {position_id}: All values invalid"
                    )
                return False

            timeStamp = int(round(time.time() * 1000))
            body = {
                "id": position_id,
                "timestamp": timeStamp,
            }

            # Add stop loss if provided and valid
            # Round to appropriate precision based on price range (dynamic, not fixed 2 decimals)
            # Keep full precision (4+ decimals) for all calculations, only round when sending to exchange
            # Use entry price from position as reference for TP/SL precision
            entry_price = position.get("entry_price")
            if validated_sl is not None:
                sl_precision = self._get_price_precision(
                    float(validated_sl), reference_price=entry_price
                )
                # CoinDCX step size requires divisibility by 0.0001 → max 4 decimals
                sl_precision = min(sl_precision, 4)
                rounded_sl = round(float(validated_sl), sl_precision)
                body["stop_loss"] = {
                    "stop_price": str(rounded_sl),
                    "order_type": "stop_market",
                }

            # Add take profit if provided and valid
            # Round to appropriate precision based on price range (dynamic, not fixed 2 decimals)
            # Keep full precision (4+ decimals) for all calculations, only round when sending to exchange
            if validated_tp is not None:
                tp_precision = self._get_price_precision(
                    float(validated_tp), reference_price=entry_price
                )
                # CoinDCX step size requires divisibility by 0.0001 → max 4 decimals
                tp_precision = min(tp_precision, 4)
                rounded_tp = round(float(validated_tp), tp_precision)
                body["take_profit"] = {
                    "stop_price": str(rounded_tp),
                    "order_type": "take_profit_market",
                }

            json_body = json.dumps(body, separators=(",", ":"))
            headers = self._get_headers(body)

            if not self.client:
                self.logger.error("HTTP client not initialized")
                return False
            response = await self.client.post(
                self.tpsl_url, content=json_body, headers=headers, timeout=10.0
            )
            response.raise_for_status()
            result = response.json()

            # Build log message
            sl_msg = f"{validated_sl:.4f}" if validated_sl is not None else "unchanged"
            tp_msg = f"{validated_tp:.4f}" if validated_tp is not None else "unchanged"

            self.logger.info(
                f"✅ Updated TP/SL on exchange for position {position_id}: "
                f"SL={sl_msg}, TP={tp_msg}"
            )

            # Log API response for debugging
            if result:
                self.logger.debug(f"   API Response: {json.dumps(result, indent=2)}")

            return True

        except httpx.HTTPError as e:
            self.logger.error(f"❌ HTTP Error updating TP/SL for {position_id}: {e}")
            if hasattr(e, "response") and e.response is not None:  # type: ignore
                self.logger.error(f"   Response: {e.response.text}")  # type: ignore
            return False
        except Exception as e:
            self.logger.error(f"❌ Error updating TP/SL for {position_id}: {e}")
            return False

    async def process_positions(self):
        """Process all tracked positions and update TP/SL if needed."""
        if not self.tracked_positions:
            return

        self.logger.info(f"📊 Processing {len(self.tracked_positions)} position(s)...")

        # Log all positions being monitored
        for pos_id, pos in self.tracked_positions.items():
            self.logger.info(
                f"   📍 Monitoring: {pos.get('symbol', 'UNKNOWN')} {pos.get('side', 'unknown').upper()} "
                f"(ID: {pos_id[:8]}...), "
                f"Entry={pos.get('entry_price', 0):.4f}, "
                f"SL={pos.get('stop_loss', 0):.4f}, "
                f"TP={pos.get('take_profit', 0):.4f}"
            )

        for position_id, position in list(self.tracked_positions.items()):
            symbol = position.get("symbol")
            if not symbol:
                continue

            # Get current price
            current_price = await self.get_current_price(symbol)
            if current_price is None:
                self.logger.warning(f"⚠️  Could not fetch price for {symbol}, skipping")
                continue

            # Fetch candles for ATR (preferred); fallback to lightweight ATR estimate
            atr_pct = None
            atr_value = None
            try:
                if self.api_client:
                    df_klines = await self.api_client.get_klines(
                        symbol,
                        interval=self.atr_interval,
                        limit=self.atr_limit,
                    )
                    if df_klines is not None and not df_klines.empty:
                        atr_pct = self.atr_indicator.get_atr_percentage(
                            df_klines, current_price
                        )
                        if atr_pct is not None:
                            atr_value = atr_pct * current_price
            except Exception as atr_error:
                self.logger.debug(f"ATR fetch error for {symbol}: {atr_error}")

            self.logger.info(f"ATR percentage: {atr_pct}")
            # Fallback ATR estimate from price history if full ATR not available
            if atr_pct is None:
                atr_pct = self._compute_atr_pct(symbol, current_price)
                atr_value = atr_pct * current_price if atr_pct is not None else None

            # Check for partial profit taking (before TP/SL updates)
            if self.partial_profit_enabled and not self.test_mode:
                should_take, profit_pct = self.trailing_stop.should_take_partial_profit(
                    position, current_price
                )
                if should_take and profit_pct is not None:
                    entry_price = position.get("entry_price", 0)
                    side = position.get("side", "long")
                    self.logger.info(
                        f"💰 Partial profit target reached for {symbol} {side.upper()}: "
                        f"Profit={profit_pct * 100:.2f}% (target: {self.partial_profit_pct * 100:.2f}%)"
                    )
                    if await self.execute_partial_profit(position, current_price):
                        self.logger.info(
                            f"✅ Partial profit taken for {symbol}: "
                            f"Closed {self.partial_profit_size * 100:.0f}% of position"
                        )
                    else:
                        self.logger.warning(
                            f"⚠️  Failed to execute partial profit for {symbol}"
                        )

            # Check for leverage increase (after break-even is crossed)
            if (
                self.leverage_increase_enabled
                and not self.test_mode
                and position_id not in self.leverage_increased_positions
            ):
                entry_price = position.get("entry_price", 0)
                side = position.get("side", "long")

                # Calculate current profit percentage
                if entry_price > 0:
                    if side == "long":
                        profit_pct = (current_price - entry_price) / entry_price
                    else:  # short
                        profit_pct = (entry_price - current_price) / entry_price

                    # Check if profit has crossed the break-even threshold
                    if profit_pct >= self.leverage_increase_profit_pct:
                        self.logger.info(
                            f"📈 Break-even crossed for {symbol} {side.upper()}: "
                            f"Profit={profit_pct * 100:.2f}% (threshold: {self.leverage_increase_profit_pct * 100:.2f}%)"
                        )
                        if await self.increase_position_leverage(
                            position, current_price
                        ):
                            self.leverage_increased_positions.add(position_id)
                            self.logger.info(
                                f"✅ Leverage increased for {symbol} {side.upper()}"
                            )
                        else:
                            self.logger.warning(
                                f"⚠️  Failed to increase leverage for {symbol}"
                            )

            # TEST MODE: Randomly adjust TP/SL by 1 INR
            if self.test_mode:
                side = position.get("side", "long")
                current_sl = position.get("stop_loss", 0)
                current_tp = position.get("take_profit", 0)

                # Randomly decide to adjust SL or TP (or both)
                adjust_sl = random.choice([True, False])
                adjust_tp = random.choice([True, False])

                new_sl = current_sl
                new_tp = current_tp

                if adjust_sl:
                    # For long: SL can only move up (+1), for short: SL can only move down (-1)
                    if side == "long":
                        new_sl = current_sl + self.test_adjustment_amount
                        # Ensure SL stays below current price for LONG
                        if new_sl >= current_price:
                            self.logger.warning(
                                f"⚠️  Test mode: Adjusted SL {new_sl:.4f} would be >= current price {current_price:.4f} for LONG. "
                                f"Skipping SL adjustment."
                            )
                            adjust_sl = False
                            new_sl = current_sl
                    else:  # short
                        new_sl = current_sl - self.test_adjustment_amount
                        # Ensure SL stays above current price for SHORT
                        if new_sl <= current_price:
                            self.logger.warning(
                                f"⚠️  Test mode: Adjusted SL {new_sl:.4f} would be <= current price {current_price:.4f} for SHORT. "
                                f"Skipping SL adjustment."
                            )
                            adjust_sl = False
                            new_sl = current_sl

                if adjust_tp:
                    # For long: TP can only move up (+1), for short: TP can only move down (-1)
                    if side == "long":
                        new_tp = current_tp + self.test_adjustment_amount
                        # Ensure TP stays above current price for LONG
                        if new_tp <= current_price:
                            self.logger.warning(
                                f"⚠️  Test mode: Adjusted TP {new_tp:.4f} would be <= current price {current_price:.4f} for LONG. "
                                f"Skipping TP adjustment."
                            )
                            adjust_tp = False
                            new_tp = current_tp
                    else:  # short
                        new_tp = current_tp - self.test_adjustment_amount
                        # Ensure TP stays below current price for SHORT
                        if new_tp >= current_price:
                            self.logger.warning(
                                f"⚠️  Test mode: Adjusted TP {new_tp:.4f} would be >= current price {current_price:.4f} for SHORT. "
                                f"Skipping TP adjustment."
                            )
                            adjust_tp = False
                            new_tp = current_tp

                # Update position tracking
                if adjust_sl:
                    position["stop_loss"] = new_sl
                if adjust_tp:
                    position["take_profit"] = new_tp

                # Always update on exchange (send both to keep the other unchanged)
                # This ensures the exchange keeps the unchanged value while updating the adjusted one
                final_sl = new_sl if adjust_sl else current_sl
                final_tp = new_tp if adjust_tp else current_tp

                await self.update_tpsl_on_exchange(
                    position_id,
                    position,  # Pass position for validation
                    current_price,  # Pass current price for validation
                    new_stop_loss=final_sl,  # Always send SL (new or current)
                    new_take_profit=final_tp,  # Always send TP (new or current)
                )

                # Log the test update
                entry_price = position.get("entry_price", 0)
                profit_pct = (
                    ((current_price - entry_price) / entry_price * 100)
                    if side == "long"
                    else ((entry_price - current_price) / entry_price * 100)
                )

                sl_change = (
                    f"{current_sl:.4f} → {new_sl:.4f}"
                    if adjust_sl
                    else f"{current_sl:.4f} (unchanged)"
                )
                tp_change = (
                    f"{current_tp:.4f} → {new_tp:.4f}"
                    if adjust_tp
                    else f"{current_tp:.4f} (unchanged)"
                )

                self.logger.info(
                    f"🧪 [TEST MODE] {symbol} {side.upper()}: "
                    f"Price={current_price:.4f}, Entry={entry_price:.4f}, "
                    f"Profit={profit_pct:+.2f}%, "
                    f"SL={sl_change}, TP={tp_change}"
                )
                self.logger.info(
                    f"   📤 Sending to exchange: SL={final_sl:.4f}, TP={final_tp:.4f}"
                )

                continue  # Skip normal trailing stop logic in test mode

            # NORMAL MODE: Use trailing stop algorithm
            # Calculate new SL/TP using trailing stop algorithm
            new_sl, new_tp = self.trailing_stop.update_stop_loss_and_take_profit(
                position,
                current_price,
                atr_value=atr_value,  # ATR-aware trailing distance if available
            )

            # Apply ATR-based smart targets (dynamic, clamped to min/max)
            # Use atr_pct * 0.5 for SL distance, atr_pct * 1.0 for TP distance by default
            if atr_pct is not None:
                desired_sl_pct = max(
                    self.min_stop_loss_pct,
                    min(self.max_stop_loss_pct, atr_pct * 0.5),
                )
                desired_tp_pct = max(
                    self.min_take_profit_pct,
                    min(self.max_take_profit_pct, atr_pct * 1.0),
                )

                entry_price = position.get("entry_price", 0)
                side = position.get("side", "long")

                if entry_price > 0:
                    if side == "long":
                        atr_sl = entry_price * (1 - desired_sl_pct)
                        atr_tp = entry_price * (1 + desired_tp_pct)
                        # SL should only move UP (tighter), so take the tighter of (new_sl, atr_sl) above current
                        if new_sl is None:
                            new_sl = atr_sl
                        else:
                            new_sl = max(new_sl, atr_sl)
                        # TP should only move UP for longs
                        if new_tp is None:
                            new_tp = atr_tp
                        else:
                            new_tp = max(new_tp, atr_tp)
                    else:  # short
                        atr_sl = entry_price * (1 + desired_sl_pct)
                        atr_tp = entry_price * (1 - desired_tp_pct)
                        # SL should only move DOWN (tighter) for shorts
                        if new_sl is None:
                            new_sl = atr_sl
                        else:
                            new_sl = min(new_sl, atr_sl)
                        # TP should only move DOWN for shorts
                        if new_tp is None:
                            new_tp = atr_tp
                        else:
                            new_tp = min(new_tp, atr_tp)

            # Check if updates are needed
            needs_update = False
            update_sl = None
            update_tp = None

            side = position.get("side", "long")
            entry_price = position.get("entry_price", 0)
            current_sl = position.get("stop_loss", 0)

            # CRITICAL: Ensure stop loss respects min/max thresholds from risk_management config
            # Calculate allowed SL range based on entry price
            if entry_price > 0:
                if side == "long":
                    # For LONG: SL should be between min and max thresholds
                    # min_allowed_sl: minimum SL (tightest = entry * (1 - min_stop_loss_pct))
                    # max_allowed_sl: maximum SL (widest = entry * (1 - max_stop_loss_pct))
                    # For LONG, SL is BELOW entry, so a HIGHER SL is BETTER (closer to entry = less risk)
                    min_allowed_sl = entry_price * (1 - self.min_stop_loss_pct)
                    max_allowed_sl = entry_price * (1 - self.max_stop_loss_pct)

                    # CRITICAL: SL should NEVER exceed maximum (0.7% below entry)
                    # SL should ONLY move in favorable direction (UP = closer to entry, locking profit)
                    # SL should NEVER reverse (DOWN = further from entry, increasing risk)

                    # Check current SL first - ensure it's within min/max range
                    # For LONG: max_allowed_sl < min_allowed_sl (max is lower price, min is higher price)
                    # SL must be: max_allowed_sl <= SL <= min_allowed_sl
                    if current_sl > 0:
                        if current_sl < max_allowed_sl:
                            # Current SL is too wide (too far below entry) - adjust to maximum allowed
                            current_sl_pct = (
                                (entry_price - current_sl) / entry_price
                            ) * 100
                            self.logger.warning(
                                f"🛡️  Current stop loss {current_sl:.4f} ({current_sl_pct:.2f}%) is TOO WIDE and exceeds maximum allowed ({self.max_stop_loss_pct * 100:.2f}% = {max_allowed_sl:.4f}) for {symbol} LONG. "
                                f"Adjusting to maximum allowed: {max_allowed_sl:.4f}"
                            )
                            new_sl = max_allowed_sl
                            needs_update = True
                        elif current_sl > min_allowed_sl:
                            # Current SL is tighter than minimum
                            # CRITICAL: This is OK - we keep tighter SLs to preserve profit
                            # Don't force it back to minimum (that would reverse direction - make SL wider/worse)
                            # But still allow trailing stop to calculate a new SL if it's better
                            self.logger.debug(
                                f"🛡️  Current stop loss {current_sl:.4f} is tighter than minimum threshold ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} LONG. "
                                f"This is OK - keeping tighter SL. Trailing stop will continue to move it in favorable direction."
                            )
                            # Don't set new_sl = None here - let trailing stop's calculation be used
                            # needs_update stays False unless trailing stop calculates a better SL
                    # Check new SL from trailing stop
                    elif new_sl:
                        # CRITICAL: FIRST check if moving in wrong direction - reject immediately
                        # Use epsilon tolerance to handle floating point precision issues
                        # For LONG: SL should ONLY move UP (new_sl > current_sl), never DOWN
                        epsilon = 1e-6  # Small tolerance for floating point comparison
                        if new_sl < (current_sl - epsilon):
                            self.logger.warning(
                                f"🛡️  Trailing stop wants to move SL DOWN from {current_sl:.4f} to {new_sl:.4f} for {symbol} LONG. "
                                f"This would INCREASE risk - REJECTING. Keeping current SL."
                            )
                            new_sl = current_sl  # Reject - don't allow reverse movement
                            needs_update = False
                        # NEVER allow SL to exceed maximum (go below max_allowed_sl = too wide)
                        elif new_sl < max_allowed_sl:
                            # Trailing stop wants SL that's too wide - clamp to maximum
                            new_sl_pct = ((entry_price - new_sl) / entry_price) * 100
                            self.logger.warning(
                                f"🛡️  Trailing stop loss {new_sl:.4f} ({new_sl_pct:.2f}%) is TOO WIDE and exceeds maximum allowed ({self.max_stop_loss_pct * 100:.2f}% = {max_allowed_sl:.4f}) for {symbol} LONG. "
                                f"Adjusting to maximum allowed: {max_allowed_sl:.4f}"
                            )
                            new_sl = max_allowed_sl
                            needs_update = True
                        # NEVER allow SL to go tighter than minimum (go above min_allowed_sl = too tight)
                        # BUT: When trailing stop is active, allow it to go tighter than initial minimum
                        # to lock in profits (as long as it's moving in favorable direction)
                        elif new_sl > min_allowed_sl:
                            # Check if this is from trailing stop (profit >= activation threshold)
                            # Calculate current profit to see if trailing stop should be active
                            if side == "long":
                                profit_pct = (current_price - entry_price) / entry_price
                            else:  # short
                                profit_pct = (entry_price - current_price) / entry_price

                            # Get trailing stop activation threshold
                            trailing_config = self.config.get("trailing_stop", {})
                            activation_profit_pct = trailing_config.get(
                                "activation_profit_pct", 0.005
                            )

                            # If trailing stop is active (profit >= activation), allow tighter SL
                            if profit_pct >= activation_profit_pct:
                                # Trailing stop is active - allow it to go tighter than initial minimum
                                # This locks in profits as price moves in our favor
                                if current_sl > min_allowed_sl:
                                    # Current SL is already tighter - allow further tightening
                                    if new_sl > current_sl:
                                        # Moving in favorable direction (up for longs)
                                        self.logger.info(
                                            f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than initial minimum ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} LONG. "
                                            f"This is OK - trailing stop is active (profit: {profit_pct * 100:.2f}%) and locking in profits. "
                                            f"Moving SL from {current_sl:.4f} to {new_sl:.4f}"
                                        )
                                        needs_update = True
                                    else:
                                        # Would reverse or not improve
                                        new_sl = current_sl
                                        needs_update = False
                                else:
                                    # Current SL is at minimum, but trailing stop wants to go tighter
                                    # This is OK - allow it to lock in profits
                                    self.logger.info(
                                        f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than initial minimum ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} LONG. "
                                        f"This is OK - trailing stop is active (profit: {profit_pct * 100:.2f}%) and locking in profits. "
                                        f"Moving SL from {current_sl:.4f} to {new_sl:.4f}"
                                    )
                                    needs_update = True
                            else:
                                # Trailing stop not active yet - clamp to minimum
                                # Check if clamping would reverse direction
                                if current_sl > min_allowed_sl:
                                    # Current SL is already tighter than minimum
                                    # Clamping would move SL DOWN (worse/wider), which is a REVERSAL
                                    # Don't do it - keep the tighter SL
                                    # But still allow update if new_sl is better (higher) than current_sl
                                    if new_sl > current_sl:
                                        # This is OK - moving in favorable direction (up/tighter)
                                        self.logger.debug(
                                            f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than minimum threshold ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} LONG, "
                                            f"but it's better (tighter) than current {current_sl:.4f}. Allowing update to preserve profit lock."
                                        )
                                        needs_update = True
                                    else:
                                        # new_sl is worse than current_sl, don't update
                                        self.logger.debug(
                                            f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than minimum threshold, "
                                            f"but current {current_sl:.4f} is better. Keeping current SL."
                                        )
                                        new_sl = current_sl
                                        needs_update = False
                                else:
                                    # Current SL is at or below minimum, clamping is OK
                                    self.logger.warning(
                                        f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than minimum threshold ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} LONG. "
                                        f"Adjusting to minimum: {min_allowed_sl:.4f}"
                                    )
                                    new_sl = min_allowed_sl
                                    needs_update = True
                        # Allow SL to move UP (favorable direction) as long as it's within range
                        # Use epsilon tolerance for floating point comparison
                        # Note: We already checked for wrong direction above, so new_sl >= current_sl here
                        epsilon = 1e-6
                        if (
                            new_sl > (current_sl + epsilon)
                            and max_allowed_sl <= new_sl <= min_allowed_sl
                        ):
                            # This is good - moving SL up (closer to entry, locking profit)
                            self.logger.debug(
                                f"🛡️  Trailing stop moving SL UP from {current_sl:.4f} to {new_sl:.4f} for {symbol} LONG (favorable direction, locking profit)"
                            )
                else:  # short
                    # For SHORT: SL should be between min and max thresholds
                    # min_allowed_sl: minimum SL (tightest = entry * (1 + min_stop_loss_pct))
                    # max_allowed_sl: maximum SL (widest = entry * (1 + max_stop_loss_pct))
                    # For SHORT, SL is ABOVE entry, so a LOWER SL is BETTER (closer to entry = less risk)
                    min_allowed_sl = entry_price * (1 + self.min_stop_loss_pct)
                    max_allowed_sl = entry_price * (1 + self.max_stop_loss_pct)

                    # CRITICAL: SL should NEVER exceed maximum (0.7% above entry)
                    # SL should ONLY move in favorable direction (DOWN = closer to entry, locking profit)
                    # SL should NEVER reverse (UP = further from entry, increasing risk)

                    # Check current SL first - ensure it's within min/max range
                    # BUT: Never force SL to reverse direction (move UP for SHORT = worse)
                    # NOTE: We check current_sl but don't override new_sl from trailing stop
                    # The trailing stop's new_sl should be used if it's better
                    if current_sl > 0:
                        if current_sl > max_allowed_sl:
                            # Current SL is too wide (too far above entry) - adjust to maximum allowed
                            current_sl_pct = (
                                (current_sl - entry_price) / entry_price
                            ) * 100
                            self.logger.warning(
                                f"🛡️  Current stop loss {current_sl:.4f} ({current_sl_pct:.2f}%) is TOO WIDE and exceeds maximum allowed ({self.max_stop_loss_pct * 100:.2f}% = {max_allowed_sl:.4f}) for {symbol} SHORT. "
                                f"Adjusting to maximum allowed: {max_allowed_sl:.4f}"
                            )
                            # Only override trailing stop's new_sl if we haven't calculated one yet
                            if new_sl is None or new_sl > max_allowed_sl:
                                new_sl = max_allowed_sl
                                needs_update = True
                        elif current_sl < min_allowed_sl:
                            # Current SL is tighter than minimum
                            # CRITICAL: This is OK - we keep tighter SLs to preserve profit
                            # Don't force it back to minimum (that would reverse direction)
                            # But still allow trailing stop to calculate a new SL if it's better
                            self.logger.debug(
                                f"🛡️  Current stop loss {current_sl:.4f} is tighter than minimum threshold ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} SHORT. "
                                f"This is OK - keeping tighter SL. Trailing stop will continue to move it in favorable direction."
                            )
                            # Don't set new_sl = None here - let trailing stop's calculation be used
                            # needs_update stays False unless trailing stop calculates a better SL
                    # Check new SL from trailing stop
                    if new_sl:
                        # CRITICAL: FIRST check if moving in wrong direction - reject immediately
                        # Use epsilon tolerance to handle floating point precision issues
                        # For SHORT: SL should ONLY move DOWN (new_sl < current_sl), never UP
                        epsilon = 1e-6  # Small tolerance for floating point comparison
                        if new_sl > (current_sl + epsilon):
                            self.logger.warning(
                                f"🛡️  Trailing stop wants to move SL UP from {current_sl:.4f} to {new_sl:.4f} for {symbol} SHORT. "
                                f"This would INCREASE risk - REJECTING. Keeping current SL."
                            )
                            new_sl = current_sl  # Reject - don't allow reverse movement
                            needs_update = False
                        # NEVER allow SL to exceed maximum
                        elif new_sl > max_allowed_sl:
                            # Trailing stop wants SL that's too wide - clamp to maximum
                            new_sl_pct = ((new_sl - entry_price) / entry_price) * 100
                            self.logger.warning(
                                f"🛡️  Trailing stop loss {new_sl:.4f} ({new_sl_pct:.2f}%) is TOO WIDE and exceeds maximum allowed ({self.max_stop_loss_pct * 100:.2f}% = {max_allowed_sl:.4f}) for {symbol} SHORT. "
                                f"Adjusting to maximum allowed: {max_allowed_sl:.4f}"
                            )
                            new_sl = max_allowed_sl
                            needs_update = True
                        # NEVER allow SL to go tighter than minimum
                        # BUT: When trailing stop is active, allow it to go tighter than initial minimum
                        # to lock in profits (as long as it's moving in favorable direction)
                        elif new_sl < min_allowed_sl:
                            # Check if this is from trailing stop (profit >= activation threshold)
                            # Calculate current profit to see if trailing stop should be active
                            if side == "short":
                                profit_pct = (entry_price - current_price) / entry_price
                            else:  # long
                                profit_pct = (current_price - entry_price) / entry_price

                            # Get trailing stop activation threshold
                            trailing_config = self.config.get("trailing_stop", {})
                            activation_profit_pct = trailing_config.get(
                                "activation_profit_pct", 0.005
                            )

                            # If trailing stop is active (profit >= activation), allow tighter SL
                            if profit_pct >= activation_profit_pct:
                                # Trailing stop is active - allow it to go tighter than initial minimum
                                # This locks in profits as price moves in our favor
                                if current_sl < min_allowed_sl:
                                    # Current SL is already tighter - allow further tightening
                                    if new_sl < current_sl:
                                        # Moving in favorable direction (down for shorts)
                                        self.logger.info(
                                            f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than initial minimum ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} SHORT. "
                                            f"This is OK - trailing stop is active (profit: {profit_pct * 100:.2f}%) and locking in profits. "
                                            f"Moving SL from {current_sl:.4f} to {new_sl:.4f}"
                                        )
                                        needs_update = True
                                    else:
                                        # Would reverse or not improve
                                        new_sl = current_sl
                                        needs_update = False
                                else:
                                    # Current SL is at minimum, but trailing stop wants to go tighter
                                    # This is OK - allow it to lock in profits
                                    self.logger.info(
                                        f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than initial minimum ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} SHORT. "
                                        f"This is OK - trailing stop is active (profit: {profit_pct * 100:.2f}%) and locking in profits. "
                                        f"Moving SL from {current_sl:.4f} to {new_sl:.4f}"
                                    )
                                    needs_update = True
                            else:
                                # Trailing stop not active yet - clamp to minimum
                                # Check if clamping would reverse direction
                                if current_sl < min_allowed_sl:
                                    # Current SL is already tighter than minimum
                                    # Clamping would move SL UP (worse), which is a REVERSAL
                                    # Don't do it - keep the tighter SL
                                    self.logger.warning(
                                        f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than minimum threshold ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} SHORT. "
                                        f"However, current SL {current_sl:.4f} is also tighter, and clamping would REVERSE direction (move SL UP). "
                                        f"Keeping tighter SL to preserve profit lock."
                                    )
                                    # Only update if new_sl is still better (lower) than current_sl
                                    if new_sl < current_sl:
                                        # This is OK - moving in favorable direction (down)
                                        needs_update = True
                                    else:
                                        # Don't update - would reverse or not improve
                                        new_sl = current_sl
                                        needs_update = False
                                else:
                                    # Current SL is at or above minimum, clamping is OK
                                    self.logger.warning(
                                        f"🛡️  Trailing stop loss {new_sl:.4f} is tighter than minimum threshold ({self.min_stop_loss_pct * 100:.2f}% = {min_allowed_sl:.4f}) for {symbol} SHORT. "
                                        f"Adjusting to minimum: {min_allowed_sl:.4f}"
                                    )
                                    new_sl = min_allowed_sl
                                    needs_update = True
                        # Allow SL to move DOWN (favorable direction)
                        # Use epsilon tolerance for floating point comparison
                        # NOTE: We already handled the case where new_sl < min_allowed_sl above
                        # Note: We already checked for wrong direction above, so new_sl <= current_sl here
                        elif (
                            new_sl < (current_sl - epsilon)
                            and min_allowed_sl <= new_sl <= max_allowed_sl
                        ):
                            # This is good - moving SL down (closer to entry, locking profit)
                            self.logger.debug(
                                f"🛡️  Trailing stop moving SL DOWN from {current_sl:.4f} to {new_sl:.4f} for {symbol} SHORT (favorable direction, locking profit)"
                            )
                            needs_update = True

            if new_sl and new_sl != position.get("stop_loss"):
                # CRITICAL: Double-check direction before updating
                # Use epsilon tolerance for floating point precision
                # For LONG: new_sl must be > current_sl (moving UP = better)
                # For SHORT: new_sl must be < current_sl (moving DOWN = better)
                epsilon = 1e-6
                if side == "long":
                    if new_sl > (current_sl + epsilon) or needs_update:
                        # Only allow if moving in correct direction (UP) or if we adjusted due to threshold
                        update_sl = new_sl
                        needs_update = True
                        position["stop_loss"] = new_sl
                    else:
                        self.logger.warning(
                            f"🛡️  Rejecting SL update: {new_sl:.4f} is DOWN from current {current_sl:.4f} for {symbol} LONG. "
                            f"This would increase risk - REJECTING."
                        )
                elif side == "short":
                    if new_sl < (current_sl - epsilon) or needs_update:
                        # Only allow if moving in correct direction (DOWN) or if we adjusted due to threshold
                        update_sl = new_sl
                        needs_update = True
                        position["stop_loss"] = new_sl
                    else:
                        self.logger.warning(
                            f"🛡️  Rejecting SL update: {new_sl:.4f} is UP from current {current_sl:.4f} for {symbol} SHORT. "
                            f"This would increase risk - REJECTING."
                        )

            # CRITICAL: Ensure take profit respects min/max thresholds from risk_management config
            current_tp = position.get("take_profit", 0)
            if entry_price > 0:
                if side == "long":
                    # For LONG: TP should be between min and max thresholds
                    # min_allowed_tp: minimum TP (tightest = entry * (1 + min_take_profit_pct))
                    # max_allowed_tp: maximum TP (widest = entry * (1 + max_take_profit_pct))
                    # For LONG, TP is ABOVE entry, so a HIGHER TP is BETTER (more profit potential)
                    min_allowed_tp = entry_price * (1 + self.min_take_profit_pct)
                    max_allowed_tp = entry_price * (1 + self.max_take_profit_pct)

                    # Check current TP first - ensure it's within min/max range
                    if current_tp > 0:
                        if current_tp < min_allowed_tp:
                            # Current TP is too low (too close to entry) - adjust to minimum
                            current_tp_pct = (
                                (current_tp - entry_price) / entry_price
                            ) * 100
                            self.logger.warning(
                                f"🎯 Current take profit {current_tp:.4f} ({current_tp_pct:.2f}%) is TOO LOW and below minimum required ({self.min_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} LONG. "
                                f"Adjusting to minimum required: {min_allowed_tp:.4f}"
                            )
                            new_tp = min_allowed_tp
                            needs_update = True
                        elif current_tp > max_allowed_tp:
                            # Current TP exceeds maximum - adjust to maximum
                            self.logger.warning(
                                f"🎯 Current take profit {current_tp:.4f} exceeds maximum threshold ({self.max_take_profit_pct * 100:.2f}% = {max_allowed_tp:.4f}) for {symbol} LONG. "
                                f"Immediately adjusting to maximum: {max_allowed_tp:.4f}"
                            )
                            new_tp = max_allowed_tp
                            needs_update = True
                    # Check new TP from trailing stop
                    elif new_tp:
                        # CRITICAL: FIRST check if moving in wrong direction - reject immediately
                        # Use epsilon tolerance to handle floating point precision issues
                        # For LONG: TP should ONLY move UP (new_tp > current_tp), never DOWN
                        epsilon = 1e-6  # Small tolerance for floating point comparison
                        if new_tp < (current_tp - epsilon):
                            self.logger.warning(
                                f"🎯 Trailing take profit wants to move TP DOWN from {current_tp:.4f} to {new_tp:.4f} for {symbol} LONG. "
                                f"This would REDUCE profit potential - REJECTING. Keeping current TP."
                            )
                            new_tp = current_tp  # Reject - don't allow reverse movement
                            needs_update = False
                        # NEVER allow TP to go below minimum
                        elif new_tp < min_allowed_tp:
                            # Trailing stop wants TP that's too low - clamp to minimum
                            new_tp_pct = ((new_tp - entry_price) / entry_price) * 100
                            self.logger.warning(
                                f"🎯 Trailing take profit {new_tp:.4f} ({new_tp_pct:.2f}%) is TOO LOW and below minimum required ({self.min_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} LONG. "
                                f"Adjusting to minimum required: {min_allowed_tp:.4f}"
                            )
                            new_tp = min_allowed_tp
                            needs_update = True
                        # NEVER allow TP to exceed maximum
                        elif new_tp > max_allowed_tp:
                            self.logger.warning(
                                f"🎯 Trailing take profit {new_tp:.4f} exceeds maximum threshold ({self.max_take_profit_pct * 100:.2f}% = {max_allowed_tp:.4f}) for {symbol} LONG. "
                                f"Adjusting to maximum: {max_allowed_tp:.4f}"
                            )
                            new_tp = max_allowed_tp
                            needs_update = True
                else:  # short
                    # For SHORT: TP should be between min and max thresholds
                    # min_allowed_tp: minimum TP (tightest = entry * (1 - max_take_profit_pct))
                    # max_allowed_tp: maximum TP (widest = entry * (1 - min_take_profit_pct))
                    # For SHORT, TP is BELOW entry, so a LOWER TP is BETTER (further from entry = more profit)
                    min_allowed_tp = entry_price * (1 - self.max_take_profit_pct)
                    max_allowed_tp = entry_price * (1 - self.min_take_profit_pct)

                    # Check current TP first - ensure it's within min/max range
                    # CRITICAL: For SHORT, lower TP = better (more profit), so we should NEVER adjust UP
                    if current_tp > 0:
                        if current_tp > max_allowed_tp:
                            # Current TP is above maximum (too close to entry) - adjust to maximum
                            # This moves TP DOWN (better), so it's OK
                            self.logger.warning(
                                f"🎯 Current take profit {current_tp:.4f} exceeds maximum threshold ({self.min_take_profit_pct * 100:.2f}% = {max_allowed_tp:.4f}) for {symbol} SHORT. "
                                f"Adjusting to maximum: {max_allowed_tp:.4f}"
                            )
                            new_tp = max_allowed_tp
                            needs_update = True
                        elif current_tp < min_allowed_tp:
                            # Current TP is below minimum (too far from entry)
                            # BUT: For SHORT, lower TP = better, so adjusting UP would be a REVERSAL
                            # Only adjust if we're not already in profit and it's the initial setup
                            # If trailing TP is active, keep the better (lower) TP
                            profit_pct = (
                                (entry_price - current_price) / entry_price
                                if current_price > 0
                                else 0
                            )
                            trailing_config = self.config.get("trailing_stop", {})
                            tp_activation_profit_pct = trailing_config.get(
                                "tp_activation_profit_pct", 0.008
                            )

                            if profit_pct >= tp_activation_profit_pct:
                                # Trailing TP is active - keep the better (lower) TP, don't reverse
                                self.logger.info(
                                    f"🎯 Current take profit {current_tp:.4f} is below minimum threshold ({self.max_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} SHORT. "
                                    f"However, trailing TP is active (profit: {profit_pct * 100:.2f}%) and current TP {current_tp:.4f} is BETTER (lower = more profit). "
                                    f"Keeping current TP to preserve profit potential."
                                )
                                # Don't adjust - keep the better TP
                                new_tp = None
                                needs_update = False
                            else:
                                # Trailing TP not active yet - adjust to minimum (only if initial setup)
                                self.logger.warning(
                                    f"🎯 Current take profit {current_tp:.4f} is below minimum threshold ({self.max_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} SHORT. "
                                    f"Adjusting to minimum: {min_allowed_tp:.4f}"
                                )
                                new_tp = min_allowed_tp
                                needs_update = True
                    # Check new TP from trailing stop
                    elif new_tp:
                        # CRITICAL: FIRST check if moving in wrong direction - reject immediately
                        # Use epsilon tolerance to handle floating point precision issues
                        # For SHORT: TP should ONLY move DOWN (new_tp < current_tp), never UP
                        epsilon = 1e-6  # Small tolerance for floating point comparison
                        if new_tp > (current_tp + epsilon):
                            self.logger.warning(
                                f"🎯 Trailing take profit wants to move TP UP from {current_tp:.4f} to {new_tp:.4f} for {symbol} SHORT. "
                                f"This would REDUCE profit potential - REJECTING. Keeping current TP."
                            )
                            new_tp = current_tp  # Reject - don't allow reverse movement
                            needs_update = False
                        # NEVER allow TP to exceed maximum (go above max_allowed_tp = too close to entry)
                        elif new_tp > max_allowed_tp:
                            # Clamping to maximum moves TP DOWN (better), so check if it's still better than current
                            if max_allowed_tp < current_tp:
                                # Maximum is better (lower) than current - this is OK
                                self.logger.warning(
                                    f"🎯 Trailing take profit {new_tp:.4f} exceeds maximum threshold ({self.min_take_profit_pct * 100:.2f}% = {max_allowed_tp:.4f}) for {symbol} SHORT. "
                                    f"Adjusting to maximum: {max_allowed_tp:.4f}"
                                )
                                new_tp = max_allowed_tp
                                needs_update = True
                            else:
                                # Maximum is worse (higher) than current - would be a reversal
                                self.logger.warning(
                                    f"🎯 Trailing take profit {new_tp:.4f} exceeds maximum threshold ({self.min_take_profit_pct * 100:.2f}% = {max_allowed_tp:.4f}) for {symbol} SHORT. "
                                    f"However, clamping to maximum {max_allowed_tp:.4f} would REVERSE direction (move TP UP from {current_tp:.4f}). "
                                    f"Keeping current TP to preserve profit potential."
                                )
                                new_tp = current_tp
                                needs_update = False
                        # NEVER allow TP to go below minimum (go below min_allowed_tp = too far from entry)
                        # BUT: For SHORT, lower TP = better, so if current TP is already below minimum,
                        # we should keep it (don't reverse by moving UP)
                        elif new_tp < min_allowed_tp:
                            # Check if current TP is also below minimum
                            if current_tp < min_allowed_tp:
                                # Current TP is already below minimum (better)
                                # Only update if new_tp is still better (lower) than current_tp
                                if new_tp < current_tp:
                                    # Moving in favorable direction (down) - allow it
                                    self.logger.info(
                                        f"🎯 Trailing take profit {new_tp:.4f} is below minimum threshold ({self.max_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} SHORT. "
                                        f"However, current TP {current_tp:.4f} is also below minimum, and new TP is BETTER (lower = more profit). "
                                        f"Allowing update to preserve profit potential."
                                    )
                                    needs_update = True
                                else:
                                    # Would reverse or not improve
                                    self.logger.warning(
                                        f"🎯 Trailing take profit {new_tp:.4f} is below minimum threshold ({self.max_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} SHORT. "
                                        f"However, current TP {current_tp:.4f} is better. Keeping current TP."
                                    )
                                    new_tp = current_tp
                                    needs_update = False
                            else:
                                # Current TP is at or above minimum, but new TP is below
                                # Clamping would move TP UP (worse) - this is a REVERSAL
                                # Don't do it - keep current TP
                                self.logger.warning(
                                    f"🎯 Trailing take profit {new_tp:.4f} is below minimum threshold ({self.max_take_profit_pct * 100:.2f}% = {min_allowed_tp:.4f}) for {symbol} SHORT. "
                                    f"However, clamping to minimum {min_allowed_tp:.4f} would REVERSE direction (move TP UP from {current_tp:.4f}). "
                                    f"Keeping current TP to preserve profit potential."
                                )
                                new_tp = current_tp
                                needs_update = False

            if new_tp and new_tp != position.get("take_profit"):
                # CRITICAL: Double-check direction before updating
                # Use epsilon tolerance for floating point precision
                # For LONG: new_tp must be > current_tp (moving UP = better)
                # For SHORT: new_tp must be < current_tp (moving DOWN = better)
                epsilon = 1e-6
                if side == "long":
                    if new_tp > (current_tp + epsilon) or needs_update:
                        # Only allow if moving in correct direction (UP) or if we adjusted due to threshold
                        update_tp = new_tp
                        needs_update = True
                        position["take_profit"] = new_tp
                    else:
                        self.logger.warning(
                            f"🎯 Rejecting TP update: {new_tp:.4f} is DOWN from current {current_tp:.4f} for {symbol} LONG. "
                            f"This would reduce profit potential - REJECTING."
                        )
                elif side == "short":
                    if new_tp < (current_tp - epsilon) or needs_update:
                        # Only allow if moving in correct direction (DOWN) or if we adjusted due to threshold
                        update_tp = new_tp
                        needs_update = True
                        position["take_profit"] = new_tp
                    else:
                        self.logger.warning(
                            f"🎯 Rejecting TP update: {new_tp:.4f} is UP from current {current_tp:.4f} for {symbol} SHORT. "
                            f"This would reduce profit potential - REJECTING."
                        )
                # If new_tp == current_tp, no update needed (already correct)

            # Update on exchange if needed
            if needs_update:
                # Always send both SL and TP to keep the other unchanged
                current_sl = position.get("stop_loss")
                current_tp = position.get("take_profit")

                # If we're updating SL, keep TP unchanged
                if update_sl:
                    success = await self.update_tpsl_on_exchange(
                        position_id,
                        position,  # Pass position for validation
                        current_price,  # Pass current price for validation
                        new_stop_loss=update_sl,
                        new_take_profit=current_tp,  # Keep TP unchanged
                    )
                    # If update was successful, mark that we've updated (to prevent re-adjustment)
                    if success:
                        position["_last_sl_update"] = time.time()
                # If we're updating TP, keep SL unchanged
                elif update_tp:
                    success = await self.update_tpsl_on_exchange(
                        position_id,
                        position,  # Pass position for validation
                        current_price,  # Pass current price for validation
                        new_stop_loss=current_sl,  # Keep SL unchanged
                        new_take_profit=update_tp,
                    )
                    # If update was successful, mark that we've updated (to prevent re-adjustment)
                    if success:
                        position["_last_tp_update"] = time.time()
                        # Also update the tracked TP value so sync_positions doesn't overwrite it
                        position["take_profit"] = update_tp

                # Log the update
                entry_price = position.get("entry_price", 0)
                profit_pct = (
                    ((current_price - entry_price) / entry_price * 100)
                    if position.get("side") == "long"
                    else ((entry_price - current_price) / entry_price * 100)
                )

                self.logger.info(
                    f"📈 {symbol} {position.get('side', '').upper()}: "
                    f"Price={current_price:.4f}, Entry={entry_price:.4f}, "
                    f"Profit={profit_pct:+.2f}%, "
                    f"SL={position.get('stop_loss', 0):.4f}, TP={position.get('take_profit', 0):.4f}"
                )

    async def fetch_open_orders(self) -> List[dict]:
        """
        Fetch all open/pending orders from CoinDCX.

        According to CoinDCX API: POST /exchange/v1/derivatives/futures/orders
        Reference: https://docs.coindcx.com/?python#futures-end-points

        Returns:
            List of open order dictionaries
        """
        try:
            # Note: CoinDCX API expects timestamp in milliseconds (example uses * 1000)
            timeStamp = int(round(time.time() * 1000))

            all_orders = []

            if not self.client:
                self.logger.error("HTTP client not initialized")
                return []

            # Fetch buy orders with open status
            body_buy = {
                "timestamp": timeStamp,
                "status": "open,partially_filled",  # Comma separated statuses
                "side": "buy",  # buy OR sell
                "page": "1",  # Page number (string)
                "size": "100",  # Number of records per page (string)
                "margin_currency_short_name": ["INR", "USDT"],  # Optional, include both
            }

            json_body = json.dumps(body_buy, separators=(",", ":"))
            headers = self._get_headers(body_buy)

            response = await self.client.post(
                self.list_orders_url, content=json_body, headers=headers
            )
            response.raise_for_status()
            buy_orders = response.json()

            print(f"Buy orders: {buy_orders}")

            # Parse buy orders
            if isinstance(buy_orders, list):
                all_orders.extend(buy_orders)
            elif isinstance(buy_orders, dict):
                all_orders.extend(
                    buy_orders.get("data", [])
                    or buy_orders.get("orders", [])
                    or buy_orders.get("result", [])
                    or []
                )

            # Fetch sell orders with open status
            body_sell = {
                "timestamp": timeStamp,
                "status": "open,partially_filled",
                "side": "sell",
                "page": "1",
                "size": "100",
                "margin_currency_short_name": ["INR", "USDT"],
            }

            json_body = json.dumps(body_sell, separators=(",", ":"))
            headers = self._get_headers(body_sell)

            response = await self.client.post(
                self.list_orders_url, content=json_body, headers=headers
            )
            response.raise_for_status()
            sell_orders = response.json()

            # Parse sell orders
            if isinstance(sell_orders, list):
                all_orders.extend(sell_orders)
            elif isinstance(sell_orders, dict):
                all_orders.extend(
                    sell_orders.get("data", [])
                    or sell_orders.get("orders", [])
                    or sell_orders.get("result", [])
                    or []
                )

            # Filter to only open/partially_filled limit orders
            open_limit_orders = []
            for order in all_orders:
                order_status = order.get("status", "").lower()
                order_type = order.get("order_type", "").lower()
                # Only track open/partially_filled limit orders
                # Note: API returns "limit_order" or "limit" as order_type
                if order_status in ["open", "partially_filled"] and order_type in [
                    "limit_order",
                    "limit",
                ]:
                    open_limit_orders.append(order)

            return open_limit_orders

        except httpx.HTTPError as e:
            self.logger.error(f"❌ HTTP Error fetching open orders: {e}")
            if hasattr(e, "response") and e.response is not None:  # type: ignore
                self.logger.error(f"   Response: {e.response.text}")  # type: ignore
            return []
        except Exception as e:
            self.logger.error(f"❌ Error fetching open orders: {e}")
            import traceback

            self.logger.error(traceback.format_exc())
            return []

    async def update_limit_order_price(
        self, order_id: str, order: dict, new_price: float, current_price: float
    ) -> bool:
        """
        Update the limit price of a pending limit order and recalculate TP/SL accordingly.

        Args:
            order_id: Order ID
            order: Order dictionary with current details
            new_price: New limit price to set
            current_price: Current market price (for validation)

        Returns:
            True if successful, False otherwise
        """
        try:
            symbol = order.get("symbol") or order.get("pair", "")
            side = order.get("side", "").lower()
            quantity = float(order.get("total_quantity") or order.get("quantity", 0))

            if not symbol or quantity <= 0:
                self.logger.error(
                    f"Invalid order data for {order_id}: missing symbol or quantity"
                )
                return False

            # Validate new price based on side
            if side == "short":
                # For SHORT: new price must be above current price
                if new_price <= current_price:
                    self.logger.warning(
                        f"⚠️  New limit price {new_price:.6f} is not above current price {current_price:.6f} for SHORT order {order_id}. Skipping update."
                    )
                    return False
            elif side == "long":
                # For LONG: new price must be below current price
                if new_price >= current_price:
                    self.logger.warning(
                        f"⚠️  New limit price {new_price:.6f} is not below current price {current_price:.6f} for LONG order {order_id}. Skipping update."
                    )
                    return False

            # Get current limit price and TP/SL from order
            old_price = float(order.get("price", 0))
            if old_price == 0:
                old_price = new_price  # Fallback if not available

            current_tp = order.get("take_profit_price") or order.get("take_profit")
            current_sl = order.get("stop_loss_price") or order.get("stop_loss")

            # Calculate new TP/SL based on new limit price
            # If TP/SL exist, maintain the same percentage from entry
            new_tp = None
            new_sl = None

            if current_tp and old_price > 0:
                # Calculate TP percentage from old price
                if side == "long":
                    tp_pct = (float(current_tp) - old_price) / old_price
                else:  # short
                    tp_pct = (old_price - float(current_tp)) / old_price

                # Recalculate TP based on new price with same percentage
                if side == "long":
                    new_tp = new_price * (1 + tp_pct)
                else:  # short
                    new_tp = new_price * (1 - tp_pct)

                # Round to appropriate precision (use new_price as reference)
                tp_precision = self._get_price_precision(
                    new_tp, reference_price=new_price
                )
                new_tp = round(new_tp, tp_precision)

                # Validate TP is still valid (LONG: above new price, SHORT: below new price)
                if side == "long" and new_tp <= new_price:
                    # TP would be invalid, use default from config
                    new_tp = new_price * (1 + self.default_take_profit_pct)
                    tp_precision = self._get_price_precision(
                        new_tp, reference_price=new_price
                    )
                    new_tp = round(new_tp, tp_precision)
                    self.logger.warning(
                        f"⚠️  Recalculated TP {new_tp:.6f} would be invalid for LONG. Using default {self.default_take_profit_pct * 100:.2f}% from new price."
                    )
                elif side == "short" and new_tp >= new_price:
                    # TP would be invalid, use default from config
                    new_tp = new_price * (1 - self.default_take_profit_pct)
                    tp_precision = self._get_price_precision(
                        new_tp, reference_price=new_price
                    )
                    new_tp = round(new_tp, tp_precision)
                    self.logger.warning(
                        f"⚠️  Recalculated TP {new_tp:.6f} would be invalid for SHORT. Using default {self.default_take_profit_pct * 100:.2f}% from new price."
                    )
            elif not current_tp:
                # No TP set, calculate from config defaults
                if side == "long":
                    new_tp = new_price * (1 + self.default_take_profit_pct)
                else:  # short
                    new_tp = new_price * (1 - self.default_take_profit_pct)
                tp_precision = self._get_price_precision(
                    new_tp, reference_price=new_price
                )
                new_tp = round(new_tp, tp_precision)

            if current_sl and old_price > 0:
                # Calculate SL percentage from old price
                if side == "long":
                    sl_pct = (old_price - float(current_sl)) / old_price
                else:  # short
                    sl_pct = (float(current_sl) - old_price) / old_price

                # Recalculate SL based on new price with same percentage
                if side == "long":
                    new_sl = new_price * (1 - sl_pct)
                else:  # short
                    new_sl = new_price * (1 + sl_pct)

                # Round to appropriate precision (use new_price as reference)
                sl_precision = self._get_price_precision(
                    new_sl, reference_price=new_price
                )
                new_sl = round(new_sl, sl_precision)

                # Validate SL is still valid (LONG: below new price, SHORT: above new price)
                if side == "long" and new_sl >= new_price:
                    # SL would be invalid, use default from config
                    new_sl = new_price * (1 - self.default_stop_loss_pct)
                    sl_precision = self._get_price_precision(
                        new_sl, reference_price=new_price
                    )
                    new_sl = round(new_sl, sl_precision)
                    self.logger.warning(
                        f"⚠️  Recalculated SL {new_sl:.6f} would be invalid for LONG. Using default {self.default_stop_loss_pct * 100:.2f}% from new price."
                    )
                elif side == "short" and new_sl <= new_price:
                    # SL would be invalid, use default from config
                    new_sl = new_price * (1 + self.default_stop_loss_pct)
                    sl_precision = self._get_price_precision(
                        new_sl, reference_price=new_price
                    )
                    new_sl = round(new_sl, sl_precision)
                    self.logger.warning(
                        f"⚠️  Recalculated SL {new_sl:.6f} would be invalid for SHORT. Using default {self.default_stop_loss_pct * 100:.2f}% from new price."
                    )
            elif not current_sl:
                # No SL set, calculate from config defaults
                if side == "long":
                    new_sl = new_price * (1 - self.default_stop_loss_pct)
                else:  # short
                    new_sl = new_price * (1 + self.default_stop_loss_pct)
                sl_precision = self._get_price_precision(
                    new_sl, reference_price=new_price
                )
                new_sl = round(new_sl, sl_precision)

            # Prepare request body for edit_order endpoint
            # According to CoinDCX API docs: timestamp in milliseconds (example uses * 1000)
            timeStamp = int(round(time.time() * 1000))

            # Get price precision and round (use new_price as reference for itself)
            price_precision = self._get_price_precision(
                new_price, reference_price=new_price
            )
            rounded_price = round(new_price, price_precision)

            # Build request body matching CoinDCX API format
            # Note: API accepts floats for price/TP/SL despite doc saying Integer/Decimal
            body = {
                "id": str(order_id),
                "timestamp": timeStamp,
                "total_quantity": int(quantity),  # API expects Integer (whole number)
                "price": rounded_price,  # API accepts float (example: 0.999501)
            }

            # Add TP/SL if calculated (API expects float/decimal)
            if new_tp is not None:
                body["take_profit_price"] = float(new_tp)
            if new_sl is not None:
                body["stop_loss_price"] = float(new_sl)

            json_body = json.dumps(body, separators=(",", ":"))
            headers = self._get_headers(body)

            tp_msg = (
                f", TP: {current_tp:.6f} → {new_tp:.6f}"
                if new_tp and current_tp
                else (f", TP: {new_tp:.6f}" if new_tp else "")
            )
            sl_msg = (
                f", SL: {current_sl:.6f} → {new_sl:.6f}"
                if new_sl and current_sl
                else (f", SL: {new_sl:.6f}" if new_sl else "")
            )

            self.logger.info(
                f"📝 Updating limit order {order_id} for {symbol} {side.upper()}: "
                f"Price {old_price:.6f} → {rounded_price:.6f} "
                f"(current market: {current_price:.6f}){tp_msg}{sl_msg}"
            )

            if not self.client:
                self.logger.error("HTTP client not initialized")
                return False

            response = await self.client.post(
                self.edit_order_url, content=json_body, headers=headers, timeout=10.0
            )

            if response.status_code == 200:
                response.json()  # Verify response is valid JSON
                # Update tracked order
                order["price"] = rounded_price
                if new_tp is not None:
                    order["take_profit_price"] = new_tp
                    order["take_profit"] = new_tp
                if new_sl is not None:
                    order["stop_loss_price"] = new_sl
                    order["stop_loss"] = new_sl
                order["_last_price_update"] = time.time()
                self.logger.info(
                    f"✅ Limit order {order_id} updated: Price={rounded_price:.6f}"
                    f"{', TP=' + str(new_tp) if new_tp else ''}"
                    f"{', SL=' + str(new_sl) if new_sl else ''}"
                )
                return True
            else:
                error_msg = response.text
                self.logger.error(
                    f"❌ Failed to update limit order {order_id}: "
                    f"Status {response.status_code}, Response: {error_msg}"
                )
                return False

        except httpx.HTTPError as e:
            self.logger.error(f"❌ HTTP Error updating limit order {order_id}: {e}")
            if hasattr(e, "response") and e.response is not None:  # type: ignore
                self.logger.error(f"   Response: {e.response.text}")  # type: ignore
            return False
        except Exception as e:
            self.logger.error(f"❌ Error updating limit order {order_id}: {e}")
            import traceback

            self.logger.error(traceback.format_exc())
            return False

    async def process_pending_orders(self):
        """Process all pending limit orders and update prices if market moved significantly."""
        if not self.update_limit_orders_enabled:
            return

        if not self.tracked_orders:
            return

        self.logger.debug(
            f"📋 Processing {len(self.tracked_orders)} pending limit order(s)..."
        )

        for order_id, order in list(self.tracked_orders.items()):
            symbol = order.get("symbol") or order.get("pair", "")
            if not symbol:
                continue

            # Get current price
            current_price = await self.get_current_price(symbol)
            if current_price is None:
                self.logger.warning(
                    f"⚠️  Could not fetch price for {symbol}, skipping order {order_id}"
                )
                continue

            # Get original limit price (use original_price if tracked, otherwise use current price)
            original_price = order.get("original_price")
            if original_price is None:
                original_price = float(order.get("price", 0))
                order["original_price"] = original_price  # Track it for future updates

            if original_price == 0:
                continue

            current_limit_price = float(order.get("price", original_price))

            side = order.get("side", "").lower()
            if side not in ["long", "short"]:
                continue

            # Calculate price movement from original limit price
            if side == "short":
                # For SHORT: price moved down (favorable) or up (unfavorable)
                price_diff_pct = (original_price - current_price) / original_price
                # If price moved down significantly, we should lower the limit price
                # If price moved up significantly, we should raise the limit price
            else:  # long
                # For LONG: price moved up (favorable) or down (unfavorable)
                price_diff_pct = (current_price - original_price) / original_price
                # If price moved up significantly, we should raise the limit price
                # If price moved down significantly, we should lower the limit price

            # Check if price moved beyond threshold
            if abs(price_diff_pct) >= self.limit_order_price_threshold_pct:
                # Calculate new limit price based on current price + buffer
                if side == "short":
                    # For SHORT: new limit should be above current price (use min buffer)
                    new_limit_price = current_price * (
                        1 + self.limit_price_min_buffer_pct
                    )
                else:  # long
                    # For LONG: new limit should be below current price (use min buffer)
                    new_limit_price = current_price * (
                        1 - self.limit_price_min_buffer_pct
                    )

                # Round to appropriate precision (use current_price as reference)
                price_precision = self._get_price_precision(
                    new_limit_price, reference_price=current_price
                )
                new_limit_price = round(new_limit_price, price_precision)

                # Only update if new price is different from current limit price
                if (
                    abs(new_limit_price - current_limit_price) > 0.0001
                ):  # Small threshold for floating point
                    self.logger.info(
                        f"📊 Market moved {abs(price_diff_pct) * 100:.2f}% for {symbol} {side.upper()} limit order {order_id[:8]}... "
                        f"(original: {original_price:.6f}, current limit: {current_limit_price:.6f}, market: {current_price:.6f}). "
                        f"Updating limit price to {new_limit_price:.6f}"
                    )

                    if await self.update_limit_order_price(
                        order_id, order, new_limit_price, current_price
                    ):
                        # Update tracked order (keep original_price for threshold calculation)
                        order["price"] = new_limit_price
                        # Don't update original_price - keep it for future threshold calculations
                    else:
                        self.logger.warning(
                            f"⚠️  Failed to update limit order {order_id} for {symbol}"
                        )

    async def sync_positions(self):
        """Sync tracked positions with exchange (fetch and update)."""
        # Fetch active positions from exchange
        active_positions = await self.fetch_active_positions()

        # Parse and update tracked positions
        current_position_ids = set()
        for api_pos in active_positions:
            parsed = self._parse_position(api_pos)
            if parsed:
                position_id = parsed["position_id"]
                current_position_ids.add(position_id)

                # Update or add position
                if position_id in self.tracked_positions:
                    # Update existing position with latest data
                    # BUT: preserve TP/SL values if we just updated them (within last 10 seconds)
                    # This prevents overwriting our updates with stale API data
                    existing = self.tracked_positions[position_id]
                    current_time = time.time()

                    # Preserve SL if we just updated it
                    if (
                        existing.get("_last_sl_update", 0) > 0
                        and (current_time - existing.get("_last_sl_update", 0)) < 10
                    ):
                        parsed["stop_loss"] = existing.get("stop_loss")

                    # Preserve TP if we just updated it
                    if (
                        existing.get("_last_tp_update", 0) > 0
                        and (current_time - existing.get("_last_tp_update", 0)) < 10
                    ):
                        parsed["take_profit"] = existing.get("take_profit")
                        # Also preserve the timestamp
                        parsed["_last_tp_update"] = existing.get("_last_tp_update")

                    # Update with parsed data (which may have preserved values)
                    existing.update(parsed)
                else:
                    # New position - add it
                    self.tracked_positions[position_id] = parsed
                    self.logger.info(
                        f"➕ New position tracked: {parsed['symbol']} {parsed['side'].upper()} "
                        f"(ID: {position_id}, Entry: {parsed['entry_price']:.4f})"
                    )

        # Remove positions that are no longer active
        removed_ids = set(self.tracked_positions.keys()) - current_position_ids
        for pos_id in removed_ids:
            removed_pos = self.tracked_positions.pop(pos_id)
            self.logger.info(
                f"➖ Position closed/removed: {removed_pos.get('symbol')} "
                f"(ID: {pos_id})"
            )

    async def sync_orders(self):
        """Sync tracked pending orders with exchange (fetch and update)."""
        if not self.update_limit_orders_enabled:
            return

        # Fetch open orders from exchange
        open_orders = await self.fetch_open_orders()

        print(f"Open orders: {open_orders}")

        # Parse and update tracked orders
        current_order_ids = set()
        for api_order in open_orders:
            order_id = str(api_order.get("id") or api_order.get("order_id", ""))
            if not order_id:
                continue

            current_order_ids.add(order_id)

            # Parse order data
            symbol = api_order.get("symbol") or api_order.get("pair", "")
            if symbol.startswith(("B-", "KC-", "I-")):
                # Convert pair to symbol if needed
                parts = symbol.split("_")
                if len(parts) == 2:
                    base_part = parts[0].split("-")[-1] if "-" in parts[0] else parts[0]
                    quote = parts[1]
                    symbol = f"{base_part}{quote}"

            side = api_order.get("side", "").lower()
            price = float(api_order.get("price", 0))
            quantity = float(
                api_order.get("total_quantity") or api_order.get("quantity", 0)
            )

            # Extract TP/SL from API response (according to CoinDCX API docs)
            take_profit_price = api_order.get("take_profit_price")
            stop_loss_price = api_order.get("stop_loss_price")
            if take_profit_price is not None:
                take_profit_price = float(take_profit_price)
            if stop_loss_price is not None:
                stop_loss_price = float(stop_loss_price)

            if not symbol or price == 0 or quantity == 0:
                continue

            # Update or add order
            if order_id in self.tracked_orders:
                # Update existing order
                existing = self.tracked_orders[order_id]
                # Preserve original price if we've updated it
                if existing.get("_last_price_update", 0) > 0:
                    # Keep the original price for threshold calculation
                    if "original_price" not in existing:
                        existing["original_price"] = existing.get("price", price)
                existing.update(
                    {
                        "symbol": symbol,
                        "side": side,
                        "price": price,
                        "quantity": quantity,
                        "status": api_order.get("status", "pending"),
                        "take_profit_price": take_profit_price,
                        "stop_loss_price": stop_loss_price,
                    }
                )
            else:
                # New order - add it
                self.tracked_orders[order_id] = {
                    "order_id": order_id,
                    "symbol": symbol,
                    "side": side,
                    "price": price,
                    "original_price": price,  # Track original price
                    "quantity": quantity,
                    "status": api_order.get("status", "pending"),
                    "take_profit_price": take_profit_price,
                    "stop_loss_price": stop_loss_price,
                }
                self.logger.info(
                    f"➕ New pending limit order tracked: {symbol} {side.upper()} "
                    f"(ID: {order_id[:8]}..., Price: {price:.6f}, Qty: {quantity:.4f})"
                )

        # Remove orders that are no longer pending (filled or cancelled)
        removed_order_ids = set(self.tracked_orders.keys()) - current_order_ids
        for order_id in removed_order_ids:
            removed_order = self.tracked_orders.pop(order_id)
            self.logger.info(
                f"➖ Order filled/cancelled: {removed_order.get('symbol')} "
                f"(ID: {order_id[:8]}...)"
            )

    async def run(self):
        """Main service loop."""
        self.logger.info("🚀 Starting TP/SL management service...")

        # Initialize HTTP client
        async with httpx.AsyncClient(timeout=30.0) as client:
            self.client = client

            # Initial sync on startup
            self.logger.info("\n" + "=" * 70)
            self.logger.info("INITIAL POSITION SYNC")
            self.logger.info("=" * 70)
            await self.sync_positions()

            if not self.tracked_positions:
                self.logger.info(
                    "ℹ️  No active positions found. Service will continue monitoring..."
                )
            else:
                self.logger.info(
                    f"✅ Tracking {len(self.tracked_positions)} position(s)"
                )
                for pos_id, pos in self.tracked_positions.items():
                    self.logger.info(
                        f"   • {pos['symbol']} {pos['side'].upper()}: "
                        f"Entry={pos['entry_price']:.4f}, "
                        f"SL={pos['stop_loss']:.4f}, TP={pos['take_profit']:.4f}"
                    )

            # Main loop
            self.logger.info("\n" + "=" * 70)
            self.logger.info("STARTING MONITORING LOOP")
            self.logger.info("=" * 70)

            cycle_count = 0
            try:
                while True:
                    cycle_count += 1
                    self.logger.info(f"\n--- Cycle #{cycle_count} ---")

                    # Sync positions (fetch latest from exchange)
                    await self.sync_positions()

                    # Sync pending orders (fetch latest from exchange)
                    await self.sync_orders()

                    # Process pending orders (update limit prices if market moved)
                    if self.tracked_orders:
                        await self.process_pending_orders()

                    # Process positions (update TP/SL if needed)
                    if self.tracked_positions:
                        await self.process_positions()
                    else:
                        self.logger.debug("No positions to process")

                    # Wait before next cycle
                    await asyncio.sleep(self.check_interval)

            except KeyboardInterrupt:
                self.logger.info("\n" + "=" * 70)
                self.logger.info("Service stopped by user")
                self.logger.info("=" * 70)
            except Exception as e:
                self.logger.error(f"❌ Fatal error in service loop: {e}")
                import traceback

                self.logger.error(traceback.format_exc())


def main():
    """Entry point for the service."""
    import argparse

    parser = argparse.ArgumentParser(description="TP/SL Management Service for CoinDCX")
    parser.add_argument(
        "--config",
        type=str,
        default=os.path.join(project_root, "configs", "shared.yaml"),
        help="Path to config file (default: configs/shared.yaml)",
    )
    parser.add_argument(
        "--test-mode",
        action="store_true",
        help="Enable test mode (overrides config: randomly adjusts TP/SL by 1 INR each cycle)",
    )

    args = parser.parse_args()

    # Create service
    service = TPSLManager(config_path=args.config)

    # Override test mode if command line flag is set
    if args.test_mode:
        service.test_mode = True
        service.logger.warning("⚠️  TEST MODE enabled via command line argument")

    asyncio.run(service.run())


if __name__ == "__main__":
    main()
