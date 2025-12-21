"""
CoinDCX API integration for REST and WebSocket (Async).

NOTE: The API endpoints in this module are based on standard REST API patterns.
Please review the official CoinDCX API documentation at https://docs.coindcx.com/
and update the endpoints accordingly. The actual endpoint structure may differ.

Key areas that may need adjustment:
- Market data endpoints (/exchange/v1/markets_details, /exchange/v1/kline)
- Order endpoints (/exchange/v1/orders)
- Account endpoints (/exchange/v1/users/balances)
- WebSocket connection URL and message format
"""

import httpx
import asyncio
import hmac
import hashlib
import time
import json
import websockets
import os
from typing import List, Optional, Callable, Dict, Any
import pandas as pd
from ..core.price_cache import get_price_cache


class CoinDCXAPI:
    """CoinDCX API client for REST and WebSocket (Async)."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str,
        logger,
        use_futures: bool = True,
        config: Optional[dict] = None,
    ):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self.logger = logger
        self.use_futures = use_futures
        self.config = config or {}  # Store config for leverage access
        self._market_details_cache: Optional[List[Dict[str, Any]]] = None
        self.client: Optional[httpx.AsyncClient] = None
        self.public_client: Optional[httpx.AsyncClient] = (
            None  # Separate client for public API (no auth)
        )
        self.ws = None
        self.ws_task = None
        self.ws_callbacks = {}
        self.is_connected = False

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create ultra-fast httpx async client for authenticated requests."""
        if self.client is None or self.client.is_closed:
            # Ultra-fast configuration with connection pooling
            limits = httpx.Limits(
                max_keepalive_connections=50,  # Keep connections alive
                max_connections=100,           # Total concurrent connections
                keepalive_expiry=30.0         # Keep alive duration
            )
            self.client = httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0),  # Faster timeouts
                limits=limits,
                follow_redirects=True
            )
        return self.client

    async def _get_public_client(self) -> httpx.AsyncClient:
        """Get or create ultra-fast httpx async client for public API (no auth)."""
        if self.public_client is None or self.public_client.is_closed:
            # Ultra-fast configuration for public endpoints
            limits = httpx.Limits(
                max_keepalive_connections=100,  # Higher for public data
                max_connections=200,            # Higher concurrency for public
                keepalive_expiry=60.0          # Longer keep-alive for public
            )
            self.public_client = httpx.AsyncClient(
                timeout=httpx.Timeout(5.0, connect=2.0),   # Even faster for public
                limits=limits,
                follow_redirects=True
            )
        return self.public_client

    async def close(self):
        """Close all connections."""
        if self.client and not self.client.is_closed:
            await self.client.aclose()
        if self.public_client and not self.public_client.is_closed:
            await self.public_client.aclose()
        if self.ws:
            await self.ws.close()  # pyright: ignore[reportGeneralTypeIssues]
        if self.ws_task:
            self.ws_task.cancel()

    def _load_market_details(self) -> List[Dict[str, Any]]:
        """Load market details from JSON file and cache it."""
        if self._market_details_cache is not None:
            return self._market_details_cache

        try:
            # Get the path to the markets_details.json file
            current_dir = os.path.dirname(os.path.abspath(__file__))
            json_path = os.path.join(
                current_dir, "..", "static", "markets_details.json"
            )

            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._market_details_cache = data if isinstance(data, list) else []
                self.logger.debug(
                    f"Loaded market details for {len(self._market_details_cache)} symbols"
                )
                return self._market_details_cache
        except Exception as e:
            self.logger.error(f"Error loading market details: {e}")
            self._market_details_cache = []
            return self._market_details_cache

    def get_market_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Get market information for a specific symbol."""
        market_details = self._load_market_details()

        for market in market_details:
            if market.get("symbol") == symbol:
                return market

        return None

    def _generate_signature(self, payload: dict) -> str:
        """Generate HMAC signature for authenticated requests (legacy method)."""
        payload_str = json.dumps(payload, separators=(",", ":"))
        return self._generate_signature_from_string(payload_str)

    def _generate_signature_from_string(self, json_body: str) -> str:
        """
        Generate HMAC signature from JSON body string.
        Matches CoinDCX official documentation format.
        """
        secret_bytes = bytes(self.api_secret, encoding="utf-8")
        signature = hmac.new(
            secret_bytes, json_body.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return signature

    async def _make_request(
        self,
        method: str,
        endpoint: str,
        params: Optional[dict] = None,
        authenticated: bool = False,
    ) -> dict:
        """Make async HTTP request to CoinDCX API using httpx."""
        url = f"{self.base_url}{endpoint}"
        headers = {"Content-Type": "application/json"}

        client = await self._get_client()

        if authenticated:
            # Generate timestamp
            timestamp = int(round(time.time() * 1000))

            # Build body with timestamp and any additional params
            body: dict = {"timestamp": timestamp}
            if params:
                body.update(params)

            # Convert body to JSON string (matching CoinDCX docs format)
            json_body = json.dumps(body, separators=(",", ":"))

            # Generate signature from JSON body string (NOT including signature)
            signature = self._generate_signature_from_string(json_body)

            # Set headers according to CoinDCX docs
            headers["X-AUTH-APIKEY"] = self.api_key
            headers["X-AUTH-SIGNATURE"] = signature

            # Send request with JSON body as data (not in json parameter)
            # This matches the docs: requests.post(url, data=json_body, headers=headers)
            response = await client.request(
                method, url, content=json_body, headers=headers
            )
            response.raise_for_status()
            return response.json()
        else:
            response = await client.request(method, url, params=params, headers=headers)
            response.raise_for_status()
            return response.json()

    async def get_markets(self) -> List[dict]:
        """Get all available markets."""
        try:
            response = await self._make_request("GET", "/exchange/v1/markets_details")
            return response if isinstance(response, list) else []
        except Exception as e:
            # Log full exception details including type and message
            error_msg = str(e) if str(e) else f"{type(e).__name__}"
            self.logger.error(f"Error fetching markets: {error_msg}")
            import traceback

            self.logger.debug(
                f"Markets fetch error traceback: {traceback.format_exc()}"
            )
            return []

    async def get_futures_markets(self) -> List[str]:
        """Get all futures trading pairs."""
        markets = await self.get_markets()
        futures_pairs = []

        for market in markets:
            # CoinDCX uses pair format like "KC-PYTH_USDT" or "KC-BTC_USDT"
            pair = market.get("pair", "")

            # Filter for futures markets (CoinDCX futures typically have specific naming)
            if (
                "futures" in market.get("market", "").lower()
                or "perpetual" in market.get("market", "").lower()
            ):
                futures_pairs.append(pair)
            # For now, include all USDT pairs that are active
            elif market.get("status") == "active" and "USDT" in pair:
                futures_pairs.append(pair)

        return list(set(futures_pairs))

    async def _convert_symbol_to_pair(self, symbol: str) -> Optional[str]:
        """
        Convert symbol format (e.g., 'BTCUSDT') to CoinDCX pair format.
        For futures trading, ALWAYS uses 'B-' format (futures contracts).
        For spot trading, uses 'KC-' format.

        Args:
            symbol: Symbol in format like 'BTCUSDT' or 'ETHUSDT'

        Returns:
            Pair format like 'B-BTC_USDT' (futures) or 'KC-BTC_USDT' (spot), or None if not found
        """
        # If already in pair format, return as-is
        if symbol.startswith(("KC-", "B-", "I-")):
            return symbol

        # For futures trading, ALWAYS use B- format (futures contracts use B- prefix)
        if self.use_futures and symbol.endswith("USDT"):
            base = symbol[:-4]  # Remove USDT
            # For futures, always construct B- format (this is the standard for CoinDCX futures)
            b_pair = f"B-{base}_USDT"

            # Try to verify it exists in markets (optional check)
            try:
                markets = await self.get_markets()
                for market in markets:
                    pair = market.get("pair")
                    if pair == b_pair:
                        # Found in markets, return it
                        return b_pair
            except Exception as e:
                self.logger.error(f"Error fetching markets: {e}")
                # If market fetch fails, still return B- format for futures
                # (CoinDCX futures always use B- format)
                pass

            # For futures, always return B- format even if not found in markets
            # (CoinDCX futures contracts use B- prefix by convention)
            return b_pair

        # For spot trading or fallback, use KC- format
        markets = await self.get_markets()

        # Try direct match first
        for market in markets:
            if market.get("symbol") == symbol:
                pair = market.get("pair")
                if pair:
                    return pair

        # Try to construct: BTCUSDT -> KC-BTC_USDT
        if symbol.endswith("USDT"):
            base = symbol[:-4]  # Remove USDT
            constructed = f"KC-{base}_USDT"
            # Verify it exists
            for market in markets:
                if market.get("pair") == constructed:
                    return constructed

        return None

    def _convert_pair_to_symbol(self, pair: str) -> Optional[str]:
        """
        Convert pair format (e.g., 'B-BTC_USDT') back to symbol format (e.g., 'BTCUSDT').

        Args:
            pair: Pair in format like 'B-BTC_USDT', 'KC-ETH_USDT', etc.

        Returns:
            Symbol format like 'BTCUSDT' or None if conversion fails
        """
        # If already in symbol format (no prefix), return as-is
        if not pair.startswith(("KC-", "B-", "I-")):
            return pair.upper()

        # Remove prefix (B-, KC-, I-)
        if pair.startswith("B-"):
            remaining = pair[2:]  # Remove "B-"
        elif pair.startswith("KC-"):
            remaining = pair[3:]  # Remove "KC-"
        elif pair.startswith("I-"):
            remaining = pair[2:]  # Remove "I-"
        else:
            return None

        # Replace "_USDT" with "USDT"
        if remaining.endswith("_USDT"):
            symbol = remaining[:-5] + "USDT"  # Remove "_USDT", add "USDT"
            return symbol.upper()

        return None

    def _get_quantity_step_size(
        self, symbol: str, price: Optional[float] = None
    ) -> float:
        """
        Get the quantity step size for a symbol from futures market details JSON.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT", "ICPUSDT")
            price: Optional current price (not used, kept for compatibility)

        Returns:
            Step size from futures market details, or 0.1 as fallback
        """
        # Get market info from futures data
        market_info = self.get_market_info(symbol)
        if market_info:
            instrument = market_info.get("instrument", {})
            if "quantity_increment" in instrument:
                step_size = float(instrument["quantity_increment"])
                self.logger.debug(
                    f"Using futures quantity_increment {step_size} for {symbol}"
                )
                return step_size

        # Fallback if market details not found
        self.logger.warning(
            f"Futures market details not found for {symbol}, using default step size 0.1"
        )
        return 0.1

    def _get_price_precision(
        self,
        price: float,
        reference_price: Optional[float] = None,
        symbol: Optional[str] = None,
    ) -> int:
        """
        Get price precision from market details JSON or fallback to price-based logic.

        Args:
            price: Current price to determine precision
            reference_price: Optional reference price (e.g., entry_price) to match precision
            symbol: Optional symbol to look up in market details

        Returns:
            Number of decimal places from market details, or fallback calculation
        """
        # If symbol is provided, try to get precision from futures market details
        if symbol:
            market_info = self.get_market_info(symbol)
            if market_info:
                instrument = market_info.get("instrument", {})
                if "price_increment" in instrument:
                    price_increment = float(instrument["price_increment"])
                    # Convert price_increment to decimal places
                    # e.g., 0.001 = 3 decimal places, 0.0001 = 4 decimal places
                    if price_increment >= 1.0:
                        precision = 0
                    else:
                        precision = len(str(price_increment).split(".")[-1].rstrip("0"))
                    self.logger.debug(
                        f"Using futures price_increment {price_increment} -> precision {precision} for {symbol}"
                    )
                    return precision

        # Fallback to reference price precision detection
        if reference_price is not None:
            # Convert to string to detect decimal places
            price_str = f"{reference_price:.10f}".rstrip("0").rstrip(".")
            if "." in price_str:
                decimal_places = len(price_str.split(".")[1])
                # Clamp to reasonable range (1-5 decimals)
                return max(1, min(5, decimal_places))

        # Final fallback to price-based logic
        if price < 0.01:
            return 5  # Very low prices: 0.00001
        elif price < 0.1:
            return 4  # Low prices: 0.0001
        elif price < 1.0:
            return 4  # Sub-dollar prices: 0.0001
        elif price < 10.0:
            return 3  # Single digit prices: 0.001 (CoinDCX requirement)
        elif price < 100.0:
            return 3  # Double digit prices: 0.001
        else:
            return 2  # High prices: 0.01

    async def get_ticker(self, pair: str) -> Optional[dict]:
        """
        Get ticker data for a pair (real-time last price).
        Uses websocket price cache only - no REST API fallbacks.

        Returns cached price from websocket if available, otherwise None.
        """
        try:
            # Convert symbol to pair format if needed
            original_pair = pair
            if not pair.startswith(("KC-", "B-", "I-")):
                converted_pair = await self._convert_symbol_to_pair(pair)
                if converted_pair:
                    pair = converted_pair
                else:
                    self.logger.warning(
                        f"Could not convert symbol '{original_pair}' to pair format for ticker"
                    )
                    return None

            # Extract symbol from pair for cache lookup
            # Remove prefix (B-, I-, KC-) and suffix (@prices-futures) if present
            symbol = pair
            if symbol.startswith(("B-", "I-", "KC-")):
                symbol = symbol.split("-", 1)[1]
            if "@" in symbol:
                symbol = symbol.split("@")[0]

            # Get price from websocket cache only
            price_cache = get_price_cache()
            cached_price = price_cache.get_price(symbol)

            if cached_price is not None:
                self.logger.debug(
                    f"Using cached price for {symbol}: {cached_price:.6f} (from websocket)"
                )
                return {
                    "last_price": cached_price,
                    "pair": pair,
                    "source": "websocket_cache",
                }
            else:
                self.logger.debug(
                    f"No cached price available for {symbol} - websocket not connected or no data"
                )
                # Fallback to REST API
                self.logger.warning(
                    f"No cached price available for {symbol} - falling back to REST API"
                )

                # Format the symbol for the REST API. The _get_ticker_rest takes raw symbol format like BTCUSDT
                symbol = symbol.replace("_USDT", "USDT")
                return await self._get_ticker_rest(symbol)

        except Exception as e:
            self.logger.warning(f"Error fetching ticker for {pair}: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            return None

    async def _get_ticker_rest(self, symbol: str) -> Optional[dict]:
        """
        Get fresh price data from recent trades API (fallback for confirmed signals).
        Uses the most recent trade price as current market price.
        """
        try:
            # Convert symbol to pair format
            if not symbol.endswith("USDT"):
                symbol = symbol + "USDT"

            # Format for futures API (use underscore instead of dash)
            api_symbol = symbol.replace("USDT", "_USDT")
            pair = f"B-{api_symbol}"

            # Use the public client for unauthenticated requests
            public_client = await self._get_public_client()

            # Use trades API - latest price is current market price
            url = f"{self.base_url}/exchange/v1/derivatives/futures/data/trades"
            params = {"pair": pair}

            response = await public_client.get(url, params=params)

            if response.status_code == 200:
                data = response.json()

                # Response is an array of recent trades
                if isinstance(data, list) and len(data) > 0:
                    # Get the most recent trade (first in array)
                    latest_trade = data[0]
                    latest_price = latest_trade.get("price")

                    if latest_price is not None:
                        try:
                            price = float(latest_price)
                            self.logger.info(
                                f"Got latest trade price for {symbol}: {price} (from {len(data)} trades)"
                            )
                            return {
                                "last_price": price,
                                "pair": pair,
                                "source": "trades_api_fresh",
                            }
                        except (ValueError, TypeError):
                            self.logger.warning(
                                f"Invalid price format in trade data: {latest_price}"
                            )
                            return None
                    else:
                        self.logger.warning(
                            f"No price found in latest trade for {symbol}"
                        )
                        return None
                else:
                    self.logger.warning(
                        f"Trades API returned empty or invalid data for {symbol}: {type(data)}"
                    )
                    return None
            else:
                self.logger.warning(
                    f"Trades API returned status {response.status_code} for {symbol}"
                )
                return None

        except Exception as e:
            self.logger.warning(f"Error fetching fresh trades data for {symbol}: {e}")
            return None

    async def get_klines(
        self,
        pair: str,
        interval: str = "1m",
        limit: int = 1000,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> pd.DataFrame:
        """
        Get historical kline/candlestick data (async).

        Uses the candlesticks endpoint: GET https://public.coindcx.com/market_data/candlesticks
        NOTE: Uses public.coindcx.com, not api.coindcx.com!

        Args:
            pair: Trading pair in CoinDCX format (e.g., 'B-BTC_USDT') or symbol format (e.g., 'BTCUSDT')
            interval: Time interval (1m, 5m, 15m, 30m, 1h, 4h, 1d)
            limit: Number of candles to fetch (not used directly, calculated from time range)
            start_time: Start time in milliseconds (epoch timestamp) - will be converted to seconds
            end_time: End time in milliseconds (epoch timestamp) - will be converted to seconds

        Returns:
            DataFrame with OHLCV data
        """
        try:
            # Convert symbol format to pair format if needed
            original_pair = pair
            if not pair.startswith(("KC-", "B-", "I-")):
                converted_pair = await self._convert_symbol_to_pair(pair)
                if converted_pair:
                    # self.logger.debug(
                    #     f"Converted symbol '{original_pair}' to pair format '{converted_pair}'"
                    # )
                    pair = converted_pair
                else:
                    self.logger.warning(
                        f"Could not convert symbol '{original_pair}' to pair format, trying as-is"
                    )

            # Map interval to resolution format for candlesticks endpoint
            # Resolution: '1' OR '5' OR '60' OR '1D' for 1min, 5min, 1hour, 1day respectively
            resolution_map = {
                "1m": "1",
                "5m": "5",
                "15m": "15",  # Note: API docs show '1', '5', '60', '1D', but 15m might work
                "30m": "30",  # Note: API docs show '1', '5', '60', '1D', but 30m might work
                "1h": "60",
                "4h": "240",  # Note: API docs show '1', '5', '60', '1D', but 4h might work
                "1d": "1D",
            }
            resolution = resolution_map.get(interval, "1")

            # Convert timestamps from milliseconds to seconds (API requires seconds)
            if start_time is None or end_time is None:
                # If no time range provided, use current time and go back based on limit
                import time as time_module

                end_time_sec = int(time_module.time())
                # Estimate start time based on interval and limit
                interval_minutes = {
                    "1m": 1,
                    "5m": 5,
                    "15m": 15,
                    "30m": 30,
                    "1h": 60,
                    "4h": 240,
                    "1d": 1440,
                }
                minutes = interval_minutes.get(interval, 1)
                start_time_sec = end_time_sec - (limit * minutes * 60)
            else:
                # Convert from milliseconds to seconds
                start_time_sec = int(start_time / 1000)
                end_time_sec = int(end_time / 1000)

            # Build query parameters for candlesticks endpoint
            query_params = {
                "pair": pair,
                "from": start_time_sec,
                "to": end_time_sec,
                "resolution": resolution,
                "pcode": "f",  # Static value "f" for futures
            }

            # Use public.coindcx.com for candlesticks endpoint
            url = "https://public.coindcx.com/market_data/candlesticks"

            # Make request to public endpoint (no auth needed) - use separate public client
            public_client = await self._get_public_client()
            # self.logger.debug(
            #     f"Requesting candlesticks: {url} with params {query_params}"
            # )
            response = await public_client.get(url, params=query_params, timeout=30.0)

            # Log response status for debugging
            # if response.status_code != 200:
            #     self.logger.warning(
            #         f"API returned status {response.status_code} for {url} with params {query_params}"
            #     )
            #     self.logger.warning(f"Response text: {response.text[:500]}")

            response.raise_for_status()
            response_json = response.json()

            # Handle new response format: {"s": "ok", "data": [...]}
            if not response_json or response_json.get("s") != "ok":
                # self.logger.warning(
                #     f"API returned error or unexpected format for pair={pair}, interval={interval}, "
                #     f"from={start_time_sec}, to={end_time_sec}. Response: {response_json}"
                # )
                return pd.DataFrame()

            response_data = response_json.get("data", [])

            if not response_data or len(response_data) == 0:
                self.logger.warning(
                    f"Empty data in API response for pair={pair}, interval={interval}, "
                    f"from={start_time_sec}, to={end_time_sec}"
                )
                return pd.DataFrame()

            # Convert to DataFrame
            # Format: [{'open': ..., 'high': ..., 'low': ..., 'volume': ..., 'close': ..., 'time': ...}, ...]
            df = pd.DataFrame(response_data)

            # Ensure timestamp column exists (candlesticks endpoint uses 'time' in milliseconds)
            if "time" in df.columns:
                df["time"] = pd.to_datetime(df["time"], unit="ms", errors="coerce")
                df.set_index("time", inplace=True)
            else:
                self.logger.warning(
                    f"No 'time' column found in response: {df.columns.tolist()}"
                )
                return pd.DataFrame()

            # Convert to float
            for col in ["open", "high", "low", "close", "volume"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")

            # Remove any rows with NaN values
            df = df.dropna()

            # Sort by timestamp (ascending order, oldest first) for easier processing
            df = df.sort_index(ascending=True)

            return df
        except Exception as e:
            self.logger.error(f"Error fetching klines for {pair}: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            return pd.DataFrame()

    async def get_account_balance(self) -> dict:
        """
        Get account balance (spot trading).
        This endpoint works with 'Funds Balance' API permission.
        """
        try:
            # CoinDCX uses POST method for balance endpoint
            # No additional params needed, just timestamp and signature
            response = await self._make_request(
                "POST", "/exchange/v1/users/balances", authenticated=True
            )
            return response
        except Exception as e:
            # Log more details for debugging
            error_msg = str(e)
            if "401" in error_msg or "Unauthorized" in error_msg:
                self.logger.error(
                    "Authentication failed (401). Please verify: "
                    "1. API keys are correct, 2. API keys have 'Funds Balance' permission, "
                    "3. API keys are not restricted by IP whitelist"
                )
            else:
                self.logger.error(f"Error fetching balance: {e}")
            return {}

    async def get_order_book(
        self, symbol: str, depth: int = 20
    ) -> Optional[Dict[str, List[List[float]]]]:
        """
        Get order book (depth) data for a symbol via REST API.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            depth: Number of price levels to retrieve (default 20)

        Returns:
            Order book data with 'bids' and 'asks' as [[price, size], ...]
            or None if failed
        """
        try:
            # Convert symbol to CoinDCX pair format
            pair = await self._convert_symbol_to_pair(symbol)
            if not pair:
                self.logger.warning(
                    f"Could not convert symbol {symbol} to pair for order book"
                )
                return None

            # CoinDCX order book endpoint
            url = f"{self.base_url}/market_data/orderbook"
            params = {"pair": pair, "limit": depth}

            client = await self._get_client()
            response = await client.get(url, params=params)
            response.raise_for_status()
            data = response.json()

            if not data or "bids" not in data or "asks" not in data:
                self.logger.warning(f"Invalid order book response for {symbol}: {data}")
                return None

            # Convert CoinDCX format to standard format
            # CoinDCX returns: {"bids": [["price", "size"], ...], "asks": [["price", "size"], ...]}
            bids = [[float(price), float(size)] for price, size in data["bids"]]
            asks = [[float(price), float(size)] for price, size in data["asks"]]

            # Sort properly (asks ascending, bids descending)
            asks.sort(key=lambda x: x[0])
            bids.sort(key=lambda x: x[0], reverse=True)

            order_book = {"bids": bids, "asks": asks}

            self.logger.debug(
                f"📊 Fetched order book for {symbol}: {len(bids)} bids, {len(asks)} asks"
            )
            return order_book

        except Exception as e:
            self.logger.error(f"❌ Error fetching order book for {symbol}: {e}")
            return None

    async def get_futures_wallet_details(self) -> dict:
        """
        Get futures wallet details.
        According to CoinDCX Futures API: GET /exchange/v1/derivatives/futures/wallets
        This matches the official CoinDCX example code.
        """
        try:
            # CoinDCX Futures API uses GET method with JSON body in data parameter
            # Endpoint: /exchange/v1/derivatives/futures/wallets
            # Reference: Official CoinDCX example code

            # Generate timestamp
            timestamp = int(round(time.time() * 1000))
            body = {"timestamp": timestamp}
            json_body = json.dumps(body, separators=(",", ":"))

            # Generate signature
            signature = self._generate_signature_from_string(json_body)

            # Build URL
            url = f"{self.base_url}/exchange/v1/derivatives/futures/wallets"

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make GET request with JSON body as data (matching CoinDCX example)
            client = await self._get_client()
            response = await client.request(
                "GET", url, content=json_body, headers=headers
            )
            response.raise_for_status()
            result = response.json()

            # Log response for debugging
            self.logger.debug(
                f"🔍 Futures wallet API response status: {response.status_code}"
            )
            self.logger.debug(f"🔍 Futures wallet API response body: {result}")

            return result
        except Exception as e:
            # FUTURES TRADING ONLY - Do not fallback to spot balance
            # Log full exception details including type and message
            error_msg = str(e) if str(e) else f"{type(e).__name__}"
            self.logger.error(
                f"❌ Futures wallet endpoint failed ({error_msg}). "
                f"This bot trades FUTURES only - spot balance is not used."
            )
            import traceback

            self.logger.debug(
                f"Futures wallet error traceback: {traceback.format_exc()}"
            )
            # Return empty dict - let caller handle the error
            # Do NOT fallback to spot balance for futures trading
            return {}

    async def get_usdt_inr_rate(self) -> Optional[float]:
        """
        Get the current USDT to INR conversion rate from CoinDCX API.

        This is a PUBLIC API endpoint (no authentication required):
        Endpoint: GET https://api.coindcx.com/api/v1/derivatives/futures/data/conversions
        Response: Array with conversion objects containing "conversion_price" field

        Reference: https://api.coindcx.com/api/v1/derivatives/futures/data/conversions

        Returns:
            USDT/INR rate (e.g., 96.0 means 1 USDT = 96 INR), or None if error
        """
        try:
            # Build URL - This is a PUBLIC API endpoint (no authentication needed)
            # Reference: https://api.coindcx.com/api/v1/derivatives/futures/data/conversions
            url = f"{self.base_url}/api/v1/derivatives/futures/data/conversions"

            # Make GET request (public API, no auth headers needed)
            client = await self._get_client()
            response = await client.request(
                "GET", url, headers={"Content-Type": "application/json"}
            )

            # Log response for debugging
            if response.status_code != 200:
                # self.logger.debug(
                #     f"API returned status {response.status_code} for conversions endpoint. "
                #     f"Response: {response.text[:200]}"
                # )
                pass

            response.raise_for_status()
            data = response.json()

            # Response is an array of conversion objects
            # Example: [{"symbol":"USDTINR","margin_currency_short_name":"INR",...}]
            if isinstance(data, list):
                for conversion in data:
                    if conversion.get("symbol") == "USDTINR":
                        conversion_price = conversion.get("conversion_price")
                        if conversion_price:
                            rate = float(conversion_price)
                            self.logger.info(
                                f"✅ Fetched USDT/INR rate from CoinDCX API: {rate:.4f}"
                            )
                            return rate

                # If USDTINR not found, log warning
                self.logger.warning(f"USDTINR conversion not found in response: {data}")
                return None
            else:
                self.logger.warning(
                    f"Unexpected response format (expected array): {data}"
                )
                return None

        except httpx.HTTPStatusError as e:
            # Handle HTTP errors
            if e.response.status_code == 404:
                self.logger.debug(
                    "Conversions endpoint not found (404). Using fallback rate."
                )
            else:
                try:
                    error_body = e.response.json()
                    self.logger.error(
                        f"Error fetching USDT/INR rate: Status {e.response.status_code}, "
                        f"Response: {error_body}"
                    )
                except Exception as e:
                    self.logger.error(f"Error fetching USDT/INR rate: {e}")
                    self.logger.error(
                        f"Error fetching USDT/INR rate: Status {e}, Response: {e}"
                    )
            return None
        except Exception as e:
            # Only log unexpected errors
            self.logger.debug(f"Error fetching USDT/INR rate from API: {e}")
            return None

    async def get_currency_conversion(
        self, from_currency: str, to_currency: str, amount: float
    ) -> Optional[dict]:
        """
        Get currency conversion rate and converted amount.
        According to CoinDCX Futures API docs: https://docs.coindcx.com/?python#get-currency-conversion
        Endpoint: POST /exchange/v1/futures/currency_conversion

        Args:
            from_currency: Source currency (e.g., "INR")
            to_currency: Target currency (e.g., "USDT")
            amount: Amount to convert

        Returns:
            Conversion response with converted amount and rate, or None if error
        """
        try:
            params = {
                "from_currency": from_currency.upper(),
                "to_currency": to_currency.upper(),
                "amount": amount,
            }
            response = await self._make_request(
                "POST",
                "/exchange/v1/futures/currency_conversion",
                params=params,
                authenticated=True,
            )
            return response
        except Exception as e:
            self.logger.error(
                f"Error converting currency {from_currency} to {to_currency}: {e}"
            )
            return None

    async def place_order(
        self,
        pair: str,
        side: str,
        order_type: str,
        quantity: float,
        price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
    ) -> dict:
        """
        Place a futures order (async).
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/orders/create
        Reference: https://docs.coindcx.com/?python#futures-end-points

        Request format:
        {
            "timestamp": timeStamp,
            "order": {
                "side": "sell",
                "pair": "B-ID_USDT",
                "order_type": "market_order",
                "price": "0.2962",
                "total_quantity": 33,
                "leverage": 10,
                "take_profit_price": 64000.0,
                "stop_loss_price": 61000.0,
                ...
            }
        }

        Args:
            pair: Trading pair (e.g., 'B-BTC_USDT' or 'KC-BTC_USDT')
            side: 'buy' or 'sell'
            order_type: 'LIMIT' or 'MARKET' (will be converted to 'limit_order' or 'market_order')
            quantity: Order quantity
            price: Limit price (required for LIMIT orders)
            stop_loss: Stop loss price
            take_profit: Take profit price

        Returns:
            Order response
        """
        body = None  # Initialize to avoid linter error
        instrument_pair = pair  # Initialize to avoid linter error
        try:
            # Convert symbol to pair format if needed
            if (
                not pair.startswith("KC-")
                and not pair.startswith("B-")
                and not pair.startswith("I-")
            ):
                converted_pair = await self._convert_symbol_to_pair(pair)
                if not converted_pair:
                    raise ValueError(f"Could not convert symbol to pair format: {pair}")
                instrument_pair = converted_pair

            # Get leverage from config (default 15)
            leverage = self.config.get("market", {}).get("leverage", 15)

            # Convert order_type to CoinDCX format
            if order_type.upper() == "LIMIT":
                api_order_type = "limit_order"
            elif order_type.upper() == "MARKET":
                api_order_type = "market_order"
            else:
                api_order_type = order_type.lower() + "_order"

            # Validate quantity for limit orders (max 9500.0 per documentation)
            if api_order_type == "limit_order" and quantity >= 9500.0:
                raise ValueError(
                    f"Quantity {quantity} exceeds maximum allowed limit of 9500.0 for limit orders"
                )

            # Get symbol from pair to determine step size
            symbol = self._convert_pair_to_symbol(instrument_pair)
            if not symbol:
                # Fallback: try to extract from pair format (B-BTC_USDT -> BTCUSDT)
                if instrument_pair.startswith("B-") and instrument_pair.endswith(
                    "_USDT"
                ):
                    base = instrument_pair[2:-5]  # Remove "B-" and "_USDT"
                    symbol = f"{base}USDT"
                else:
                    symbol = instrument_pair  # Use pair as fallback

            # Get step size for this symbol (use price if available for low-price logic)
            step_size = self._get_quantity_step_size(symbol, price)

            # Round quantity based on step size to avoid floating point precision issues
            if step_size == 0.01:
                rounded_quantity = round(quantity * 100) / 100.0
            elif step_size == 0.1:
                rounded_quantity = round(quantity * 10) / 10.0
            elif step_size == 1.0:
                rounded_quantity = round(quantity)
            else:
                # For other step sizes, use general formula
                rounded_quantity = round(quantity / step_size) * step_size

            # Validate that rounded quantity is still valid (not zero or negative)
            if rounded_quantity <= 0:
                raise ValueError(
                    f"Rounded quantity {rounded_quantity} is invalid. Original quantity: {quantity}"
                )

            # Log if rounding changed the quantity (helps debug precision issues)
            if abs(rounded_quantity - quantity) > 0.0001:
                self.logger.debug(
                    f"Quantity rounded from {quantity:.10f} to {rounded_quantity:.{int(-1 if step_size >= 1 else (2 if step_size == 0.01 else 1))}f} for {instrument_pair} (step_size: {step_size})"
                )

            # Build order object according to CoinDCX Futures API format
            order_obj = {
                "side": side.lower(),  # "buy" or "sell" (lowercase)
                "pair": instrument_pair,  # e.g., "B-BTC_USDT" or "KC-BTC_USDT"
                "order_type": api_order_type,  # "market_order" or "limit_order"
                "total_quantity": rounded_quantity,  # Order quantity (properly rounded)
                "leverage": leverage,  # Leverage (from config)
                "notification": "no_notification",  # Default: no notification
                "hidden": False,
                "post_only": False,
            }

            # For USDT accounts, specify margin currency as USDT
            # This tells the exchange to use USDT for margin calculations
            if leverage == 1:
                # With 1x leverage and USDT balance, specify USDT as margin currency
                order_obj["margin_currency_short_name"] = "USDT"

            # Add price and stop_price for LIMIT orders only
            # For market orders, price should be NULL/omitted per documentation
            if api_order_type == "limit_order":
                if not price:
                    raise ValueError("Price is required for LIMIT orders")
                # Get price precision based on price range (use price as reference for itself)
                price_precision = self._get_price_precision(
                    float(price), reference_price=float(price), symbol=pair
                )
                rounded_price = round(float(price), price_precision)
                # Ensure price is divisible by 0.001 (CoinDCX requirement)
                # Round to exactly 3 decimal places to be safe
                rounded_price = round(rounded_price, 3)
                order_obj["price"] = str(rounded_price)  # CoinDCX expects string
                order_obj["stop_price"] = str(
                    rounded_price
                )  # stop_price same as price for limit orders
                # time_in_force is only for limit orders
                order_obj["time_in_force"] = "good_till_cancel"
            # For market orders: Do NOT include time_in_force, price, or stop_price per documentation

            # Add stop loss and take profit if provided
            # These are only accepted for market_order and limit_order per documentation
            # Use entry price (price) as reference for TP/SL precision
            entry_price = float(price) if price is not None else None
            if stop_loss is not None:
                sl_precision = self._get_price_precision(
                    float(stop_loss), reference_price=entry_price, symbol=pair
                )
                sl_price = round(float(stop_loss), sl_precision)
                # Ensure SL price is divisible by 0.001 (CoinDCX requirement)
                sl_price = round(sl_price, 3)
                order_obj["stop_loss_price"] = sl_price
            if take_profit is not None:
                tp_precision = self._get_price_precision(
                    float(take_profit), reference_price=entry_price, symbol=pair
                )
                tp_price = round(float(take_profit), tp_precision)
                # Ensure TP price is divisible by 0.001 (CoinDCX requirement)
                tp_price = round(tp_price, 3)
                order_obj["take_profit_price"] = tp_price

            # Build request body with nested "order" object
            body = {
                "timestamp": int(round(time.time() * 1000)),
                "order": order_obj,
            }

            # Generate signature from JSON body string
            json_body = json.dumps(body, separators=(",", ":"))
            signature = self._generate_signature_from_string(json_body)

            # Build URL
            url = f"{self.base_url}/exchange/v1/derivatives/futures/orders/create"

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make POST request with JSON body as data (matching CoinDCX example)
            client = await self._get_client()
            response = await client.request(
                "POST", url, content=json_body, headers=headers
            )

            # Log response for debugging if error
            if response.status_code != 200:
                try:
                    error_body = response.json()
                    error_message = error_body.get("message", "")
                    self.logger.error(
                        f"API Error Response: {json.dumps(error_body, indent=2)}"
                    )

                    # Raise specific ValueError for known errors to handle gracefully
                    if "Instrument is not active" in error_message:
                        raise ValueError(f"Instrument is not active: {instrument_pair}")
                    elif "Insufficient funds" in error_message:
                        raise ValueError(f"Insufficient funds for {instrument_pair}")
                    elif "Quantity" in error_message and (
                        "exceeds" in error_message or "should be less" in error_message
                    ):
                        raise ValueError(error_message)
                    elif (
                        "Please enter a value higher than" in error_message
                        or "Please enter a value lower than" in error_message
                    ):
                        # Price range restriction - suggest using market order instead
                        raise ValueError(
                            f"Price out of range for limit order: {error_message}. Consider using market order."
                        )
                except ValueError:
                    # Re-raise ValueError (handled above)
                    raise
                except Exception as e:
                    self.logger.error(f"API Error Response (raw): {e}")
                    self.logger.error(f"API Error Response (raw): {response.text}")

            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            # Handle HTTP errors and convert to ValueError for known cases
            if e.response.status_code == 422:
                try:
                    error_body = e.response.json()
                    error_message = error_body.get("message", "")
                    if "Instrument is not active" in error_message:
                        raise ValueError(f"Instrument is not active: {instrument_pair}")
                    elif "Quantity" in error_message and (
                        "exceeds" in error_message or "should be less" in error_message
                    ):
                        raise ValueError(error_message)
                except ValueError:
                    raise
            # Re-raise if not handled
            raise
        except Exception as e:
            self.logger.error(f"Error placing order: {e}")
            # Log the request body for debugging if available
            if body:
                try:
                    self.logger.error(
                        f"Request body that failed: {json.dumps(body, indent=2)}"
                    )
                except Exception:
                    pass
            raise

    async def create_stop_loss_take_profit(
        self,
        position_id: str,
        stop_loss_price: Optional[float] = None,
        take_profit_price: Optional[float] = None,
    ) -> dict:
        """
        Create Take Profit and Stop Loss orders for a futures position.
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/positions/create_tpsl
        Reference: https://docs.coindcx.com/?python#futures-end-points

        Body format:
        {
            "timestamp": timeStamp,
            "id": "position_id",
            "take_profit": {
                "stop_price": "1",
                "limit_price": "0.9",  # Optional, not supported yet
                "order_type": "take_profit_market"  # Only take_profit_market supported
            },
            "stop_loss": {
                "stop_price": "0.271",
                "limit_price": "0.270",  # Optional, not supported yet
                "order_type": "stop_market"  # Only stop_market supported
            }
        }

        Args:
            position_id: The position ID (uses "id" in body, not "position_id")
            stop_loss_price: Stop loss trigger price (optional)
            take_profit_price: Take profit trigger price (optional)

        Returns:
            API response with stop_loss and take_profit objects
        """
        try:
            body = {
                "id": position_id,  # CoinDCX uses "id" not "position_id"
                "timestamp": int(round(time.time() * 1000)),
            }

            # Build nested take_profit and stop_loss objects
            # Use dynamic price precision based on price range (keep full precision internally, round only for API)
            # For TP/SL, use the TP/SL price itself as reference (fallback to price-based logic if no reference)
            if take_profit_price is not None:
                tp_precision = self._get_price_precision(
                    float(take_profit_price), reference_price=float(take_profit_price)
                )
                rounded_tp = round(float(take_profit_price), tp_precision)
                body["take_profit"] = {
                    "stop_price": str(
                        rounded_tp
                    ),  # String format, rounded to appropriate precision
                    "order_type": "take_profit_market",  # Only take_profit_market supported
                }

            if stop_loss_price is not None:
                sl_precision = self._get_price_precision(
                    float(stop_loss_price), reference_price=float(stop_loss_price)
                )
                rounded_sl = round(float(stop_loss_price), sl_precision)
                body["stop_loss"] = {
                    "stop_price": str(
                        rounded_sl
                    ),  # String format, rounded to appropriate precision
                    "order_type": "stop_market",  # Only stop_market supported
                }

            if not body.get("take_profit") and not body.get("stop_loss"):
                raise ValueError(
                    "At least one of stop_loss_price or take_profit_price must be provided"
                )

            # Generate signature from JSON body string
            json_body = json.dumps(body, separators=(",", ":"))
            signature = self._generate_signature_from_string(json_body)

            # Build URL (note: /positions/create_tpsl not /position/tpsl)
            url = (
                f"{self.base_url}/exchange/v1/derivatives/futures/positions/create_tpsl"
            )

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make POST request with JSON body as data
            client = await self._get_client()
            response = await client.request(
                "POST", url, content=json_body, headers=headers
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error(f"Error creating stop loss/take profit: {e}")
            raise

    async def edit_order(
        self,
        order_id: str,
        total_quantity: float,
        price: float,
        take_profit_price: Optional[float] = None,
        stop_loss_price: Optional[float] = None,
    ) -> dict:
        """
        Edit an open futures order.
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/orders/edit
        Reference: https://docs.coindcx.com/?python#futures-end-points

        Body format:
        {
            "timestamp": timeStamp,
            "id": "order_id",
            "total_quantity": 12,
            "price": 0.999501,
            "take_profit_price": 64000.0,  # Optional
            "stop_loss_price": 61000.0  # Optional
        }

        Args:
            order_id: Order ID to edit
            total_quantity: New total quantity
            price: New price
            take_profit_price: Take profit price (optional)
            stop_loss_price: Stop loss price (optional)

        Returns:
            API response with updated order
        """
        try:
            body = {
                "id": order_id,  # CoinDCX uses "id" not "order_id"
                "timestamp": int(round(time.time() * 1000)),
                "total_quantity": total_quantity,
                "price": price,
            }

            # Use dynamic price precision based on price range (keep full precision internally, round only for API)
            # Use limit price as reference for TP/SL precision
            limit_price = float(price) if price is not None else None
            if take_profit_price is not None:
                tp_precision = self._get_price_precision(
                    float(take_profit_price), reference_price=limit_price
                )
                body["take_profit_price"] = round(
                    float(take_profit_price), tp_precision
                )
            if stop_loss_price is not None:
                sl_precision = self._get_price_precision(
                    float(stop_loss_price), reference_price=limit_price
                )
                body["stop_loss_price"] = round(float(stop_loss_price), sl_precision)

            # Generate signature from JSON body string
            json_body = json.dumps(body, separators=(",", ":"))
            signature = self._generate_signature_from_string(json_body)

            # Build URL
            url = f"{self.base_url}/exchange/v1/derivatives/futures/orders/edit"

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make POST request with JSON body as data
            client = await self._get_client()
            response = await client.request(
                "POST", url, content=json_body, headers=headers
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error(f"Error editing order: {e}")
            raise

    async def cancel_order(self, order_id: str) -> dict:
        """
        Cancel a futures order.
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/orders/cancel
        Reference: https://docs.coindcx.com/?python#futures-end-points

        Body format:
        {
            "timestamp": timeStamp,
            "id": "order_id"  # Note: uses "id" not "order_id"
        }
        """
        try:
            body = {
                "id": order_id,  # CoinDCX uses "id" not "order_id"
                "timestamp": int(round(time.time() * 1000)),
            }

            # Generate signature from JSON body string
            json_body = json.dumps(body, separators=(",", ":"))
            signature = self._generate_signature_from_string(json_body)

            # Build URL
            url = f"{self.base_url}/exchange/v1/derivatives/futures/orders/cancel"

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make POST request with JSON body as data
            client = await self._get_client()
            response = await client.request(
                "POST", url, content=json_body, headers=headers
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            self.logger.error(f"Error canceling order: {e}")
            raise

    async def exit_position(self, position_id: str) -> dict:
        """
        Exit/close a futures position (FULL CLOSE ONLY).
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/positions/exit
        Reference: CoinDCX API documentation

        NOTE: This endpoint closes the ENTIRE position. For partial exits (partial profit taking),
        use place_order() with opposite side and reduced quantity instead.

        Args:
            position_id: Position ID to exit (from position.id field)

        Returns:
            API response with exit confirmation (contains group_id)
        """
        try:
            body = {
                "timestamp": int(round(time.time() * 1000)),
                "id": position_id,  # CoinDCX uses "id" not "position_id"
            }

            # Generate signature from JSON body string
            json_body = json.dumps(body, separators=(",", ":"))
            signature = self._generate_signature_from_string(json_body)

            # Build URL
            url = f"{self.base_url}/exchange/v1/derivatives/futures/positions/exit"

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make POST request with JSON body as data
            client = await self._get_client()
            response = await client.request(
                "POST", url, content=json_body, headers=headers
            )
            response.raise_for_status()
            result = response.json()
            self.logger.info(
                f"✅ Position {position_id} exited successfully: {result.get('data', {}).get('group_id', 'N/A')}"
            )
            return result
        except Exception as e:
            self.logger.error(f"Error exiting position {position_id}: {e}")
            raise

    async def get_open_positions(self) -> List[dict]:
        """
        Get open futures positions.
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/positions
        Reference: https://docs.coindcx.com/?python#futures-end-points
        """
        try:
            body = {
                "timestamp": int(time.time() * 1000),
                "margin_currency_short_name": ["USDT"],  # Positions are in USDT
            }
            response = await self._make_request(
                "POST",
                "/exchange/v1/derivatives/futures/positions",
                params=body,
                authenticated=True,
            )
            # Handle different response formats
            if isinstance(response, list):
                return response
            elif isinstance(response, dict):
                # Some APIs return positions in a 'data' or 'positions' field
                return (
                    response.get("data", [])
                    or response.get("positions", [])
                    or response.get("result", [])
                    or []
                )
            return []
        except Exception as e:
            self.logger.error(f"Error fetching open positions: {e}")
            return []

    async def get_order_status(self, order_id: str) -> dict:
        """
        Get futures order status.
        According to CoinDCX Futures API: POST /exchange/v1/derivatives/futures/orders/list
        Reference: https://docs.coindcx.com/?python#futures-end-points

        Note: This endpoint likely uses "id" instead of "order_id" based on other endpoints.
        If it fails, we may need to check the actual API documentation.
        """
        try:
            # Try with "id" first (consistent with other endpoints)
            body = {
                "id": order_id,  # CoinDCX typically uses "id" not "order_id"
                "timestamp": int(round(time.time() * 1000)),
            }

            # Generate signature from JSON body string
            json_body = json.dumps(body, separators=(",", ":"))
            signature = self._generate_signature_from_string(json_body)

            # Build URL
            url = f"{self.base_url}/exchange/v1/derivatives/futures/orders/list"

            # Set headers
            headers = {
                "Content-Type": "application/json",
                "X-AUTH-APIKEY": self.api_key,
                "X-AUTH-SIGNATURE": signature,
            }

            # Make POST request with JSON body as data
            client = await self._get_client()
            response = await client.request(
                "POST", url, content=json_body, headers=headers
            )
            response.raise_for_status()
            result = response.json()

            # Response might be a list, return first item if list, otherwise return as-is
            if isinstance(result, list) and len(result) > 0:
                return result[0]
            return result if isinstance(result, dict) else {}
        except Exception as e:
            self.logger.error(f"Error fetching order status: {e}")
            return {}

    # WebSocket methods (async)
    async def connect_websocket(
        self,
        on_message: Optional[Callable] = None,
        on_error: Optional[Callable] = None,
        on_close: Optional[Callable] = None,
    ):
        """Connect to CoinDCX WebSocket for real-time data (async)."""
        ws_url = "wss://api.coindcx.com/ws"

        async def websocket_handler():
            try:
                async with websockets.connect(ws_url) as ws:
                    self.ws = ws
                    self.is_connected = True
                    self.logger.info("WebSocket connected")

                    # Subscribe to ticker updates (adjust based on actual API)
                    # await ws.send(json.dumps({"event": "subscribe", "channel": "ticker"}))

                    while True:
                        try:
                            message = await ws.recv()
                            data = json.loads(message)
                            if on_message:
                                await on_message(data) if asyncio.iscoroutinefunction(
                                    on_message
                                ) else on_message(data)
                        except websockets.exceptions.ConnectionClosed:
                            self.is_connected = False
                            self.logger.warning("WebSocket connection closed")
                            if on_close:
                                await on_close() if asyncio.iscoroutinefunction(
                                    on_close
                                ) else on_close()
                            break
                        except Exception as e:
                            self.logger.error(
                                f"Error processing WebSocket message: {e}"
                            )
                            if on_error:
                                await on_error(e) if asyncio.iscoroutinefunction(
                                    on_error
                                ) else on_error(e)
            except Exception as e:
                self.is_connected = False
                self.logger.error(f"WebSocket connection error: {e}")
                if on_error:
                    await on_error(e) if asyncio.iscoroutinefunction(
                        on_error
                    ) else on_error(e)

        self.ws_task = asyncio.create_task(websocket_handler())

    async def subscribe_ticker(self, pairs: List[str]):
        """Subscribe to ticker updates for pairs."""
        if not self.is_connected or not self.ws:
            self.logger.warning("WebSocket not connected")
            return

        subscribe_msg = {"event": "subscribe", "channel": "ticker", "pairs": pairs}
        await self.ws.send(json.dumps(subscribe_msg))  # pyright: ignore[reportGeneralTypeIssues]

    async def disconnect_websocket(self):
        """Disconnect WebSocket."""
        if self.ws:
            await self.ws.close()  # pyright: ignore[reportGeneralTypeIssues]
            self.is_connected = False
            self.logger.info("WebSocket disconnected")
