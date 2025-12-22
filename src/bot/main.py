"""
Main bot orchestrator for aggressive 5-minute scalping strategy.
"""

import asyncio
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import yaml
import pandas as pd
import socketio
import hmac
import hashlib
import json
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from bot.core.logger import setup_logger
from bot.core.risk_manager import RiskManager
from bot.core.price_cache import get_price_cache
from bot.exchange.coindcx_api import CoinDCXAPI
from bot.exchange.order_manager import OrderManager
from bot.strategies.aggressive_scalping import AggressiveScalpingStrategy
from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.atr import ATR


class TradingBot:
    """Main trading bot orchestrator."""

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize the trading bot."""
        # Load config
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        log_config = self.config.get("logging", {})
        self.logger = setup_logger(
            name="bot",
            log_level=log_config.get("level", "INFO"),
            log_file=log_config.get("file", "logs/bot.log"),
        )

        # Load environment variables from .env file
        # This will load variables from .env file in the project root
        env_loaded = load_dotenv()
        if not env_loaded:
            self.logger.warning(
                "⚠️  .env file not found. Make sure .env file exists in project root."
            )

        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            error_msg = (
                "❌ COINDCX_API_KEY and COINDCX_API_SECRET must be set in .env file.\n"
                "Please create a .env file in the project root with:\n"
                "COINDCX_API_KEY=your_api_key_here\n"
                "COINDCX_API_SECRET=your_api_secret_here\n\n"
                "NOTE: This bot trades FUTURES only. Make sure your API keys have Futures permissions."
            )
            raise ValueError(error_msg)

        # Verify API keys are loaded (don't log the actual keys for security)
        if api_key and api_secret:
            self.logger.info(
                "✅ API credentials loaded from .env file (Futures trading)"
            )
            self.logger.debug(
                f"   API Key: {api_key[:8]}...{api_key[-4:] if len(api_key) > 12 else '***'}"
            )
            self.logger.debug(f"   API Secret: {'*' * len(api_secret)}")

        # Initialize API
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

        # Initialize risk manager
        self.risk_manager = RiskManager(self.config)

        # Initialize indicators
        self.indicators = {
            "volume_profile": VolumeProfile(logger=self.logger),
            "atr": ATR(self.config),
        }

        # Initialize order manager
        self.order_manager = OrderManager(
            api=self.api,
            risk_manager=self.risk_manager,
            config=self.config,
            logger=self.logger,
            indicators=self.indicators,
        )

        # Initialize strategy
        self.strategy = AggressiveScalpingStrategy(self.config, logger=self.logger)

        # Trading config
        self.trading_config = self.config.get("trading", {})
        self.symbols = self._get_symbols()
        self.cycle_interval = self.trading_config.get("cycle_interval", 60)  # seconds

        # Websocket configuration
        self.websocket_config = self.config.get("websocket", {})
        self.websocket_enabled = self.websocket_config.get("enabled", True)
        self.websocket_batch_size = self.websocket_config.get("batch_size", 50)
        self.websocket_max_concurrent = self.websocket_config.get(
            "max_concurrent_connections", 10
        )

        # Price logging rate limiter
        self._last_log_time = {}
        self.websocket_cache_timeout = self.websocket_config.get("cache_timeout", 30.0)

        # Strategy configuration
        self.strategy_config = self.config.get("strategy", {}).get(
            "aggressive_scalping", {}
        )
        self.historical_candles = self.strategy_config.get("historical_candles", 500)
        self.incremental_candles = self.strategy_config.get("incremental_candles", 5)

        # Candle cache for sliding window
        self.candle_cache: Dict[str, pd.DataFrame] = {}
        self.last_candle_timestamp: Dict[str, int] = {}

        # Reversal monitoring task

        # Websocket clients for real-time price data
        self.websocket_clients = {}
        self.websocket_ping_task = None
        self.websocket_reconnection_task = None
        self.websocket_reconnection_attempts = {}  # Track reconnection attempts per symbol

        # Websocket connection details
        self.websocket_endpoint = "wss://stream.coindcx.com"
        self.websocket_key = os.getenv("COINDCX_WEBSOCKET_KEY")
        self.websocket_secret = os.getenv("COINDCX_WEBSOCKET_SECRET")
        self.websocket_secret_bytes = bytes(
            self.websocket_secret or "", encoding="utf-8"
        )
        self.websocket_channel = "coindcx"
        body = {"channel": self.websocket_channel}
        json_body = json.dumps(body, separators=(",", ":"))
        self.websocket_signature = hmac.new(
            self.websocket_secret_bytes, json_body.encode(), hashlib.sha256
        ).hexdigest()

        # Check and install SSL certificates on macOS if needed
        self._ensure_ssl_certificates()

        # Initialize price cache with configured timeout
        from bot.core.price_cache import get_price_cache

        self.price_cache = get_price_cache(self.websocket_cache_timeout)

        # Initialize MongoDB storage
        self.mongodb_storage = None

        self.logger.info("🤖 Trading bot initialized (FUTURES TRADING ONLY)")
        self.logger.info(f"   Mode: {self.trading_config.get('mode', 'paper')}")
        self.logger.info("   Trading Type: Futures (not spot)")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info("   Strategy: Aggressive 5-Minute Scalping")

        if self.websocket_enabled:
            self.logger.info("   Price Data: Real-time websocket connections")
            self.logger.info(f"   Websocket Batch Size: {self.websocket_batch_size}")
            self.logger.info(
                f"   Max Concurrent Connections: {self.websocket_max_concurrent}"
            )
        else:
            self.logger.info("   Price Data: REST API only (websockets disabled)")

        # Store initial balance (will be fetched in run())
        self.initial_balance = None

    async def async_initialize(self) -> None:
        """Async initialization method called after bot creation."""
        # Initialize pivot points for all symbols (cached for 8 hours)
        await self.strategy.initialize_pivot_points(self.symbols)

        # Initialize MongoDB storage
        try:
            from bot.core.mongodb_storage import initialize_mongodb_storage

            self.logger.info("🔄 Initializing MongoDB storage...")

            self.mongodb_storage = await initialize_mongodb_storage()
            self.logger.info("✅ MongoDB storage initialized successfully")
        except Exception as e:
            self.logger.error(f"❌ MongoDB storage initialization failed: {e}")
            self.logger.warning("Signals will not be stored in database")
            self.mongodb_storage = None

        self.logger.info("✅ Async initialization completed")

    def _ensure_ssl_certificates(self):
        """
        Ensure SSL certificates are available on macOS systems.

        macOS Python installations often lack SSL certificates by default,
        which causes WebSocket connection failures. This method:
        1. Checks if SSL certificates are available
        2. Installs them automatically if missing
        3. Provides fallbacks and user guidance if installation fails

        This prevents "certificate verify failed" errors when connecting to
        WebSocket endpoints like CoinDCX.
        """
        import platform
        import subprocess
        import ssl

        # Only run on macOS
        if platform.system() != "Darwin":
            return

        # Check if SSL certificates are available
        try:
            ssl_paths = ssl.get_default_verify_paths()
            certificates_available = bool(ssl_paths.cafile or ssl_paths.capath)

            if certificates_available:
                self.logger.debug("✅ SSL certificates are available")
                return

            self.logger.warning(
                "⚠️  SSL certificates not found on macOS. Attempting to install..."
            )

            # Try to install certificates using macOS Python installer
            cert_installer_path = (
                "/Applications/Python 3.12/Install Certificates.command"
            )

            try:
                result = subprocess.run(
                    [cert_installer_path], capture_output=True, text=True, timeout=60
                )

                if result.returncode == 0:
                    self.logger.info("✅ SSL certificates installed successfully")
                    # Verify installation
                    ssl_paths = ssl.get_default_verify_paths()
                    if bool(ssl_paths.cafile or ssl_paths.capath):
                        self.logger.info("✅ SSL certificate verification: PASSED")
                    else:
                        self.logger.warning(
                            "⚠️  SSL certificates may not be properly configured"
                        )
                else:
                    self.logger.error(
                        f"❌ SSL certificate installation failed: {result.stderr}"
                    )

            except FileNotFoundError:
                self.logger.error(
                    "❌ SSL certificate installer not found at expected location"
                )
                self.logger.error(
                    "   Please run: /Applications/Python\\ 3.12/Install\\ Certificates.command"
                )
                self.logger.error(
                    "   Or install certificates manually for WebSocket connections"
                )

            except subprocess.TimeoutExpired:
                self.logger.error("❌ SSL certificate installation timed out")

            except Exception as e:
                self.logger.error(f"❌ Error during SSL certificate installation: {e}")

                # Try alternative installation method
                try:
                    self.logger.info(
                        "🔄 Trying alternative certificate installation..."
                    )
                    # Use pip to ensure certifi is installed and up to date
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "pip",
                            "install",
                            "--upgrade",
                            "certifi",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )

                    if result.returncode == 0:
                        self.logger.info("✅ certifi package updated")
                        # Try to set environment variable for SSL certificates
                        import certifi

                        os.environ["SSL_CERT_FILE"] = certifi.where()
                        os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
                        self.logger.info("✅ SSL environment variables set")
                    else:
                        self.logger.warning(
                            f"⚠️  certifi update failed: {result.stderr}"
                        )

                except Exception as e2:
                    self.logger.error(
                        f"❌ Alternative certificate installation also failed: {e2}"
                    )

        except Exception as e:
            self.logger.error(f"❌ Error checking SSL certificates: {e}")

        # Final check and warning
        try:
            ssl_paths = ssl.get_default_verify_paths()
            final_check = bool(ssl_paths.cafile or ssl_paths.capath)

            if not final_check:
                self.logger.warning("⚠️  SSL certificates may still not be available")
                self.logger.warning("   This could cause WebSocket connection failures")
                self.logger.warning(
                    "   Consider running the certificate installer manually:"
                )
                self.logger.warning(
                    "   /Applications/Python\\ 3.12/Install\\ Certificates.command"
                )
            else:
                self.logger.debug("✅ SSL certificate verification ready")

        except Exception as e:
            self.logger.error(f"❌ Final SSL check failed: {e}")

    async def _create_symbol_websocket(self, symbol: str):
        """Create a separate websocket client for a specific symbol"""
        # Use the shared price cache instance
        price_cache = self.price_cache

        # Create new client instance for this symbol
        sio = socketio.AsyncClient()

        @sio.event
        async def connect():
            try:
                # Join authenticated channel
                await sio.emit(
                    "join",
                    {
                        "channelName": "coindcx",
                        "authSignature": self.websocket_signature,
                        "apiKey": self.websocket_key,
                    },
                )

                # Convert symbol to websocket format
                websocket_symbol = symbol.replace("USDT", "_USDT")

                # Subscribe to price feeds
                channel = f"B-{websocket_symbol}@prices-futures"
                await sio.emit("join", {"channelName": channel})
                self.logger.info(f"📡 {symbol} subscribed to: {channel}")

                # Also subscribe to order book feeds for order flow analysis
                order_book_channel = f"B-{websocket_symbol}@orderbook@50-futures"
                await sio.emit("join", {"channelName": order_book_channel})
                self.logger.debug(
                    f"📊 {symbol} subscribed to order book: {order_book_channel}"
                )

                # Subscribe to trade feeds for tick-level micro-conditions
                trade_channel = f"B-{websocket_symbol}@trades-futures"
                await sio.emit("join", {"channelName": trade_channel})
                self.logger.debug(f"📈 {symbol} subscribed to trades: {trade_channel}")

            except Exception as e:
                self.logger.error(f"❌ Error subscribing {symbol}: {e}")

        @sio.event
        async def disconnect():
            self.logger.warning(
                f"❌ {symbol} websocket disconnected! Attempting reconnection..."
            )

            # Remove from active clients
            if symbol in self.websocket_clients:
                del self.websocket_clients[symbol]

            # Schedule reconnection attempt
            asyncio.create_task(self._reconnect_symbol_websocket(symbol))

        @sio.event
        async def connect_error(data):
            self.logger.error(f"❌ {symbol} connection error: {data}")

        @sio.on("price-change")  # pyright: ignore[reportOptionalCall]
        async def on_price_change(response):
            try:
                # Parse price data - we know exactly which symbol this is!
                if "data" in response:
                    data_str = response["data"]
                    if isinstance(data_str, str):
                        data = json.loads(data_str)
                    else:
                        data = data_str

                    timestamp = data.get("T")
                    price_str = data.get("p")

                    if timestamp and price_str:
                        price = float(price_str)
                        # Update cache with known symbol (no identification needed!)
                        await price_cache.update_price(symbol, price)
                        # Only log significant price changes to reduce noise
                        # Reduce logging frequency to prevent log spam
                        current_time = time.time()
                        if not hasattr(self, "_last_log_time"):
                            self._last_log_time = {}
                        if (
                            symbol not in self._last_log_time
                            or current_time - self._last_log_time[symbol] > 30
                        ):  # Log once per 30 seconds per symbol
                            # Commented out to reduce log noise - even throttled price logs are too frequent
                            # self.logger.debug(f"💰 {symbol}: ${price:.4f}")
                            self._last_log_time[symbol] = current_time

            except Exception as e:
                self.logger.error(f"❌ Error processing {symbol} price update: {e}")

        @sio.on("depth-update")  # pyright: ignore[reportOptionalCall]
        async def on_order_book_update(response):
            try:
                if "data" not in response:
                    return

                # Parse the data - it might be a string that needs JSON parsing
                data_str = response["data"]
                # self.logger.debug(
                #     f"Raw data_str type: {type(data_str)}, content: {data_str[:200]}..."
                # )

                if isinstance(data_str, str):
                    try:
                        data = json.loads(data_str)
                        # self.logger.debug(
                        #     f"Parsed data type: {type(data)}, keys: {list(data.keys()) if isinstance(data, dict) else 'not dict'}"
                        # )
                    except json.JSONDecodeError as e:
                        self.logger.error(
                            f"Failed to parse JSON: {e}, data: {data_str[:500]}"
                        )
                        return
                else:
                    data = data_str

                # CoinDCX depth-update format:
                # {"ts":1766336267607,"vs":148588009,"asks":{"0.5304":"7462",...},"bids":{"0.5303":"5764",...},"type":"depth-update","pts":1766336267607,"E":1766336267537,"pr":"futures","s":"LDOUSDT"}

                if not isinstance(data, dict):
                    self.logger.error(
                        f"Data is not a dict after parsing: {type(data)}, content: {data}"
                    )
                    return

                if "asks" not in data or "bids" not in data or "s" not in data:
                    self.logger.warning(
                        f"Missing asks/bids/symbol in depth data: {data}"
                    )
                    return

                # Extract symbol from the data
                symbol = data["s"]

                # Convert asks and bids from dict format to list of [price, size] pairs
                asks = [
                    [float(price), float(size)]
                    for price, size in data.get("asks", {}).items()
                ]
                bids = [
                    [float(price), float(size)]
                    for price, size in data.get("bids", {}).items()
                ]

                # Sort asks ascending (lowest price first), bids descending (highest price first)
                asks.sort(key=lambda x: x[0])
                bids.sort(key=lambda x: x[0], reverse=True)

                order_book = {"asks": asks, "bids": bids}

                # Cache and persist to Redis
                await price_cache.update_order_book(symbol, order_book)

                # self.logger.debug(
                #     f"📊 Order book update for {symbol}: {len(bids)} bids, {len(asks)} asks"
                # )

            except Exception as e:
                self.logger.error(f"❌ Error processing order book update: {e}")
                import traceback

                self.logger.error(f"Traceback: {traceback.format_exc()}")

        @sio.on("new-trade")  # pyright: ignore[reportOptionalCall]
        async def on_trade_update(response):
            try:
                if "data" not in response:
                    return

                # Parse the trade data
                data_str = response["data"]
                if isinstance(data_str, str):
                    data = json.loads(data_str)
                else:
                    data = data_str

                # CoinDCX trade format:
                # {"T":1705516361108,"RT":1705516416271.6133,"p":"0.3473","q":"40","m":1,"s":"B-ID_USDT","pr":"f"}

                if (
                    not isinstance(data, dict)
                    or "s" not in data
                    or "p" not in data
                    or "q" not in data
                ):
                    self.logger.warning(f"Invalid trade data: {data}")
                    return

                # Extract trade information
                symbol = (
                    data["s"].replace("B-", "").replace("_USDT", "USDT")
                )  # Convert B-BTC_USDT to BTCUSDT
                price = float(data["p"])
                quantity = float(data["q"])
                timestamp = int(data["T"])

                trade_data = {
                    "timestamp": timestamp,
                    "price": price,
                    "quantity": quantity,
                    "symbol": symbol,
                }

                # Cache the trade data
                await price_cache.update_trade(symbol, trade_data)

                # Commented out to reduce log noise - trade updates happen very frequently
                # self.logger.debug(f"📈 Trade for {symbol}: {price} x {quantity}")

            except Exception as e:
                self.logger.error(f"❌ Error processing trade update: {e}")
                import traceback

                self.logger.error(f"Traceback: {traceback.format_exc()}")

        # Connect the websocket
        try:
            await sio.connect(self.websocket_endpoint, transports="websocket")
            return sio
        except Exception as e:
            self.logger.error(f"❌ Failed to connect {symbol} websocket: {e}")
            return None

    async def _start_websocket_clients(self):
        """Start separate websocket clients for all symbols in configurable batches"""
        if not self.websocket_enabled:
            self.logger.info("🔌 Websocket connections disabled in config")
            return 0

        total_symbols = len(self.symbols)
        batch_size = self.websocket_batch_size
        max_concurrent = self.websocket_max_concurrent

        self.logger.info(
            f"🚀 Starting websocket clients for all {total_symbols} symbols in batches of {batch_size}"
        )

        successful_connections = 0

        # Process symbols in batches
        for batch_start in range(0, total_symbols, batch_size):
            batch_end = min(batch_start + batch_size, total_symbols)
            batch_symbols = self.symbols[batch_start:batch_end]

            self.logger.info(
                f"📦 Processing batch {batch_start // batch_size + 1}: symbols {batch_start + 1}-{batch_end}"
            )

            # Start clients in this batch with rate limiting
            semaphore = asyncio.Semaphore(max_concurrent)

            async def start_client_with_limit(symbol):
                async with semaphore:
                    client = await self._create_symbol_websocket(symbol)
                    if client:
                        self.websocket_clients[symbol] = client
                        return True
                    return False

            # Create tasks for this batch
            tasks = [start_client_with_limit(symbol) for symbol in batch_symbols]

            # Execute batch with small delays between groups to avoid overwhelming
            batch_results = []
            for i in range(0, len(tasks), max_concurrent):
                batch_tasks = tasks[i : i + max_concurrent]
                results = await asyncio.gather(*batch_tasks, return_exceptions=True)
                batch_results.extend(results)

                # Small delay between concurrent groups
                if i + max_concurrent < len(tasks):
                    await asyncio.sleep(0.2)

            # Process results
            batch_successful = 0
            for symbol, result in zip(batch_symbols, batch_results):
                if isinstance(result, Exception):
                    self.logger.error(
                        f"❌ Failed to create client for {symbol}: {result}"
                    )
                elif result:
                    batch_successful += 1
                    successful_connections += 1

            self.logger.info(
                f"✅ Batch completed: {batch_successful}/{len(batch_symbols)} connections"
            )

            # Delay between batches to allow system to stabilize
            if batch_end < total_symbols:
                await asyncio.sleep(1.0)

        self.logger.info(
            f"🎉 Websocket startup complete: {successful_connections}/{total_symbols} successful connections"
        )

        # Summary
        failed_connections = total_symbols - successful_connections
        if failed_connections > 0:
            self.logger.warning(
                f"⚠️ {failed_connections} symbols will use REST API for price data"
            )
        else:
            self.logger.info("🎯 All symbols now have real-time websocket price feeds!")

        return successful_connections

    async def _ping_websocket_clients(self):
        """Keep all websocket connections alive"""
        while True:
            await asyncio.sleep(25)
            for symbol, client in self.websocket_clients.items():
                try:
                    if client and client.connected:
                        await client.emit("ping", {"data": "Ping message"})
                except Exception as e:
                    self.logger.error(f"❌ Error pinging {symbol}: {e}")

    async def _reconnect_symbol_websocket(self, symbol: str, max_attempts: int = 5):
        """Attempt to reconnect a specific symbol's websocket with exponential backoff"""
        if symbol not in self.websocket_reconnection_attempts:
            self.websocket_reconnection_attempts[symbol] = 0

        attempt = self.websocket_reconnection_attempts[symbol]

        if attempt >= max_attempts:
            self.logger.error(
                f"❌ Max reconnection attempts ({max_attempts}) reached for {symbol}"
            )
            return

        attempt += 1
        self.websocket_reconnection_attempts[symbol] = attempt

        # Exponential backoff: 1s, 2s, 4s, 8s, 16s
        delay = 2 ** (attempt - 1)

        self.logger.info(
            f"🔄 Reconnecting {symbol} websocket in {delay}s (attempt {attempt}/{max_attempts})"
        )
        await asyncio.sleep(delay)

        try:
            # Try to create new connection
            client = await self._create_symbol_websocket(symbol)
            if client and client.connected:
                self.websocket_clients[symbol] = client
                self.websocket_reconnection_attempts[symbol] = 0  # Reset on success
                self.logger.info(f"✅ Successfully reconnected {symbol} websocket")
            else:
                # If connection failed, try again
                asyncio.create_task(
                    self._reconnect_symbol_websocket(symbol, max_attempts)
                )
        except Exception as e:
            self.logger.error(f"❌ Reconnection failed for {symbol}: {e}")
            # Try again
            asyncio.create_task(self._reconnect_symbol_websocket(symbol, max_attempts))

    async def _monitor_websocket_health(self):
        """Monitor websocket connections and reconnect failed ones"""
        while True:
            await asyncio.sleep(60)  # Check every minute

            disconnected_symbols = []

            # Check all expected symbols
            for symbol in self.symbols:
                client = self.websocket_clients.get(symbol)
                if not client or not client.connected:
                    if symbol not in disconnected_symbols:
                        disconnected_symbols.append(symbol)

            # Reconnect disconnected symbols
            for symbol in disconnected_symbols:
                if symbol not in self.websocket_clients:
                    self.logger.warning(
                        f"🔍 {symbol} websocket missing - initiating reconnection"
                    )
                    asyncio.create_task(self._reconnect_symbol_websocket(symbol))
                elif not self.websocket_clients[symbol].connected:
                    self.logger.warning(
                        f"🔍 {symbol} websocket disconnected - initiating reconnection"
                    )
                    asyncio.create_task(self._reconnect_symbol_websocket(symbol))

    async def _log_detailed_trade_info(
        self, signal: Dict, account_balance: float
    ) -> None:
        """Log detailed trade information to an Excel file for analysis."""
        import os

        # Prepare filename components before try block to avoid unbound variable
        trades_dir = "trades"
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{trades_dir}/trade_{signal['symbol']}_{timestamp}.xlsx"

        try:
            # Create trades directory if it doesn't exist
            os.makedirs(trades_dir, exist_ok=True)

            # Prepare data for Excel
            trade_data = {
                "Timestamp": [datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
                "Symbol": [signal["symbol"]],
                "Side": [signal["side"].upper()],
                "Entry_Price": [signal["entry_price"]],
                "Stop_Loss": [signal["stop_loss"]],
                "Take_Profit": [signal["take_profit"]],
                "Account_Balance_INR": [account_balance],
                "Confidence_Score": [signal["confidence"]],
                "Pattern_Confidence": [signal.get("pattern_confidence", "N/A")],
                "Pattern_Type": [signal.get("pattern_type", "N/A")],
                "Pattern_Reason": [signal.get("pattern_reason", "N/A")],
                "Monitoring_Duration_Minutes": [
                    signal.get("monitoring_duration_minutes", 0)
                ],
            }

            # Market State Analysis
            if "market_state" in signal:
                market_state = signal["market_state"]
                trade_data.update(
                    {
                        "Market_Direction": [market_state.get("direction", "N/A")],
                        "Market_Confidence": [market_state.get("confidence", "N/A")],
                    }
                )

                if "profile" in market_state:
                    profile = market_state["profile"]
                    trade_data.update(
                        {
                            "VA_Low": [profile.get("val_low", "N/A")],
                            "VA_High": [profile.get("val_high", "N/A")],
                            "POC": [profile.get("poc", "N/A")],
                            "Out_of_Balance": [profile.get("is_out_of_balance", "N/A")],
                        }
                    )

            # Location Analysis
            if "location" in signal:
                location = signal["location"]
                trade_data.update(
                    {
                        "Location_Entry_Price": [location.get("entry_price", "N/A")],
                        "Location_SL": [location.get("stop_loss", "N/A")],
                        "Location_TP": [location.get("take_profit", "N/A")],
                        "RR_Ratio": [location.get("rr_ratio", "N/A")],
                        "ATR_Value": [location.get("atr_value", "N/A")],
                        "Support_Level": [location.get("support_level", "N/A")],
                        "Resistance_Level": [location.get("resistance_level", "N/A")],
                    }
                )

            # Session Information
            trade_data.update(
                {
                    "Trading_Session": [signal.get("session", "N/A")],
                    "Valid_Session": [signal.get("is_valid_session", "N/A")],
                }
            )

            # Candle Confirmation Analysis
            if signal.get("pattern_reason"):
                reason = signal["pattern_reason"]
                consecutive_candles = 0
                strong_candles = 0

                # Parse the reason to extract numbers
                import re

                numbers = re.findall(r"\d+", reason)
                if len(numbers) >= 1:
                    consecutive_candles = int(numbers[0])
                if len(numbers) >= 2:
                    strong_candles = int(numbers[1])

                trade_data.update(
                    {
                        "Consecutive_Candles": [consecutive_candles],
                        "Strong_Candles": [strong_candles],
                        "Confirmation_Type": [
                            "Both"
                            if ("consecutive" in reason and "strong" in reason)
                            else "Consecutive"
                            if "consecutive" in reason
                            else "Strong"
                            if "strong" in reason
                            else "Unknown"
                        ],
                    }
                )

            # Risk Management Calculations
            risk_amount = abs(signal["entry_price"] - signal["stop_loss"])
            potential_profit = abs(signal["take_profit"] - signal["entry_price"])
            rr_ratio = potential_profit / risk_amount if risk_amount > 0 else 0

            trade_data.update(
                {
                    "Risk_Amount": [risk_amount],
                    "Potential_Profit": [potential_profit],
                    "Calculated_RR_Ratio": [rr_ratio],
                }
            )

            # Strategy Settings
            trade_data.update(
                {
                    "Strategy": [signal.get("strategy", "aggressive_scalping")],
                    "Timeframe_Analysis": [signal.get("timeframe_analysis", "5m")],
                    "Timeframe_Execution": [signal.get("timeframe_execution", "1m")],
                    "Min_Confidence_Threshold": [
                        self.config.get("strategy", {})
                        .get("aggressive_scalping", {})
                        .get("min_confidence", 0.8)
                    ],
                }
            )

            # Create DataFrame and save to Excel
            df = pd.DataFrame(trade_data)

            # Try to use ExcelWriter with openpyxl, fallback to basic Excel writing
            try:
                with pd.ExcelWriter(filename, engine="openpyxl") as writer:
                    df.to_excel(writer, sheet_name="Trade_Details", index=False)

                    # Get worksheet for formatting
                    worksheet = writer.sheets["Trade_Details"]

                    # Auto-adjust column widths
                    for column in worksheet.columns:
                        max_length = 0
                        column_letter = column[0].column_letter

                        for cell in column:
                            try:
                                if len(str(cell.value)) > max_length:
                                    max_length = len(str(cell.value))
                            except Exception:
                                pass

                        adjusted_width = min(max_length + 2, 50)  # Max width of 50
                        worksheet.column_dimensions[
                            column_letter
                        ].width = adjusted_width

                    # Add some basic formatting (if openpyxl available)
                    try:
                        from openpyxl.styles import Font, PatternFill

                        header_font = Font(bold=True, color="FFFFFF")
                        header_fill = PatternFill(
                            start_color="366092", end_color="366092", fill_type="solid"
                        )

                        for cell in worksheet[1]:
                            cell.font = header_font
                            cell.fill = header_fill
                    except ImportError:
                        # openpyxl not available, skip formatting
                        pass

            except ImportError:
                # openpyxl not available, use basic pandas to_excel
                df.to_excel(filename, sheet_name="Trade_Details", index=False)
                self.logger.warning(
                    "📊 Excel saved without formatting (openpyxl not available)"
                )

            self.logger.info(f"📊 Detailed trade log saved to Excel: {filename}")

        except Exception as e:
            self.logger.error(f"❌ Error logging detailed trade info to Excel: {e}")
            # Fallback to simple text logging if Excel fails
            try:
                txt_filename = filename.replace(".xlsx", ".txt")
                with open(txt_filename, "w", encoding="utf-8") as f:
                    f.write(
                        f"TRADE LOG - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                    )
                    f.write(f"Symbol: {signal['symbol']}\n")
                    f.write(f"Side: {signal['side'].upper()}\n")
                    f.write(f"Entry: {signal['entry_price']:.6f}\n")
                    f.write(f"Error creating Excel: {e}\n")
                self.logger.info(f"📝 Fallback text log saved to: {txt_filename}")
            except Exception:
                pass

    async def _log_confirmed_signal_info(
        self, signal: Dict, monitoring_data: Dict, account_balance: float
    ) -> None:
        """Log confirmed signal information to an Excel file for analysis."""
        import os

        # Use single cumulative file for all signals
        signals_dir = "signals"
        filename = f"{signals_dir}/all_signals.xlsx"

        try:
            # Create signals directory if it doesn't exist
            os.makedirs(signals_dir, exist_ok=True)

            # Check if file exists and read existing data
            existing_df = None
            if os.path.exists(filename):
                try:
                    existing_df = pd.read_excel(filename, sheet_name="Signal_Details")
                    self.logger.debug(
                        f"📊 Found existing signals file with {len(existing_df)} entries"
                    )
                except Exception as e:
                    self.logger.warning(f"Could not read existing signals file: {e}")
                    existing_df = None

            # Get current live price from websocket cache (more accurate than historical candle)
            current_price = None
            try:
                price_cache = get_price_cache()
                current_price = price_cache.get_price(signal["symbol"])
            except Exception as e:
                self.logger.warning(
                    f"Could not get current price for {signal['symbol']}: {e}"
                )

            # Use live price if available, otherwise fall back to signal's entry price
            actual_entry_price = (
                current_price if current_price is not None else signal["entry_price"]
            )

            if current_price is not None:
                price_diff = abs(current_price - signal["entry_price"])
                if price_diff > 0.001:  # Significant difference
                    self.logger.warning(
                        f"📊 CORRECTED entry price for {signal['symbol']}: "
                        f"{signal['entry_price']:.4f} (historical candle) → {current_price:.4f} (live websocket) "
                        f"| Difference: {price_diff:.4f}"
                    )
                else:
                    self.logger.debug(
                        f"📊 Entry price validated for {signal['symbol']}: {current_price:.4f} (live matches historical)"
                    )

            # Prepare comprehensive signal data
            signal_data = {
                "Timestamp": [datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
                "Symbol": [signal["symbol"]],
                "Side": [signal["side"].upper()],
                "Entry_Price_Historical": [
                    signal["entry_price"]
                ],  # Keep original for comparison
                "Entry_Price_Live": [actual_entry_price],  # Use live price
                "Entry_Price": [actual_entry_price],  # Primary entry price
                "Stop_Loss": [signal["stop_loss"]],
                "Take_Profit": [signal["take_profit"]],
                "Account_Balance_INR": [account_balance],
                "Confidence_Score": [signal["confidence"]],
                "Strategy": [signal.get("strategy", "aggressive_scalping")],
                "Signal_Type": [signal.get("signal_type", "reversal")],
                "Pattern_Type": [signal.get("pattern_type", "N/A")],
                "Pattern_Reason": [signal.get("pattern_reason", "N/A")],
                "Monitoring_Duration_Minutes": [
                    monitoring_data.get("monitoring_duration_minutes", 0)
                ],
                "Start_Monitoring_Time": [monitoring_data.get("start_time", "N/A")],
                "Confirmation_Time": [datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
            }

            # Volume Profile Data
            if "market_state" in signal and "profile" in signal["market_state"]:
                profile = signal["market_state"]["profile"]
                signal_data.update(
                    {
                        "VA_Low": [profile.get("value_area_low", "N/A")],
                        "VA_High": [profile.get("value_area_high", "N/A")],
                        "POC": [profile.get("poc", "N/A")],
                        "LVNs_Count": [len(profile.get("lvns", []))],
                    }
                )

            # VWAP and Technical Indicators
            if "market_state" in signal:
                market_state = signal["market_state"]
                signal_data.update(
                    {
                        "VWAP_Value": [market_state.get("vwap", "N/A")],
                        "Current_Price": [market_state.get("current_price", "N/A")],
                        "Market_Direction": [market_state.get("direction", "N/A")],
                        "Market_Confidence": [market_state.get("confidence", "N/A")],
                    }
                )

            # Risk Parameters
            risk_config = self.config.get("risk_management", {})
            signal_data.update(
                {
                    "SL_Required_Percent": [
                        risk_config.get("sl_required_percent", 0.01)
                    ],
                    "TP_Required_Percent": [
                        risk_config.get("tp_required_percent", 0.006)
                    ],
                    "SL_Max_Percent": [risk_config.get("sl_max_percent", 0.025)],
                    "TP_Max_Percent": [risk_config.get("tp_max_percent", 0.05)],
                    "Risk_Reward_Ratio": [risk_config.get("risk_reward_ratio", 0.5)],
                }
            )

            # Calculate actual percentages using live entry price
            entry_price = actual_entry_price  # Use the live price for calculations
            stop_loss = signal["stop_loss"]
            take_profit = signal["take_profit"]

            if signal["side"].lower() == "long":
                sl_pct = abs((entry_price - stop_loss) / entry_price) * 100
                tp_pct = abs((take_profit - entry_price) / entry_price) * 100
            else:  # short
                sl_pct = abs((stop_loss - entry_price) / entry_price) * 100
                tp_pct = abs((entry_price - take_profit) / entry_price) * 100

            signal_data.update(
                {
                    "Actual_SL_Percent": [sl_pct],
                    "Actual_TP_Percent": [tp_pct],
                    "Risk_Reward_Ratio_Calculated": [
                        tp_pct / sl_pct if sl_pct > 0 else 0
                    ],
                }
            )

            # Create DataFrame for new signal
            new_df = pd.DataFrame(signal_data)

            # Combine with existing data if file exists
            if existing_df is not None and not existing_df.empty:
                df = pd.concat([existing_df, new_df], ignore_index=True)
                self.logger.debug(
                    f"📊 Appended new signal to existing file (total: {len(df)} signals)"
                )
            else:
                df = new_df
                self.logger.debug("📊 Created new signals file with first signal")

            try:
                # Try with openpyxl for formatting
                with pd.ExcelWriter(filename, engine="openpyxl") as writer:
                    df.to_excel(writer, sheet_name="Signal_Details", index=False)

                    # Auto-adjust column widths
                    worksheet = writer.sheets["Signal_Details"]
                    for column in worksheet.columns:
                        max_length = 0
                        column_letter = column[0].column_letter
                        for cell in column:
                            try:
                                if len(str(cell.value)) > max_length:
                                    max_length = len(str(cell.value))
                            except Exception:
                                pass
                        adjusted_width = min(max_length + 2, 50)  # Cap at 50 chars
                        worksheet.column_dimensions[
                            column_letter
                        ].width = adjusted_width

                action = "appended to" if existing_df is not None else "saved to"
                self.logger.info(
                    f"📊 Confirmed signal log {action} Excel: {filename} (total: {len(df)} signals)"
                )

            except ImportError:
                # openpyxl not available, use basic pandas to_excel
                df.to_excel(filename, sheet_name="Signal_Details", index=False)
                action = "appended to" if existing_df is not None else "saved to"
                self.logger.warning(
                    f"📊 Signal Excel {action} without formatting (openpyxl not available): {filename}"
                )

        except Exception as e:
            self.logger.error(f"❌ Error logging confirmed signal info to Excel: {e}")
            # Fallback to simple text logging if Excel fails
            try:
                txt_filename = filename.replace(".xlsx", ".txt")
                with open(txt_filename, "w", encoding="utf-8") as f:
                    f.write(
                        f"SIGNAL LOG - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                    )
                    f.write(f"Symbol: {signal['symbol']}\n")
                    f.write(f"Side: {signal['side'].upper()}\n")
                    f.write(f"Entry Price: {signal['entry_price']:.4f}\n")
                    f.write(f"Stop Loss: {signal['stop_loss']:.4f}\n")
                    f.write(f"Take Profit: {signal['take_profit']:.4f}\n")
                    f.write(f"Confidence: {signal['confidence']:.2f}\n")
                    f.write(f"Strategy: {signal.get('strategy', 'N/A')}\n")
                    f.write(f"Pattern Type: {signal.get('pattern_type', 'N/A')}\n")
                    f.write(f"Pattern Reason: {signal.get('pattern_reason', 'N/A')}\n")
                    f.write(
                        f"Monitoring Duration: {monitoring_data.get('monitoring_duration_minutes', 0)} minutes\n"
                    )
                    f.write(f"Error creating Excel: {e}\n")
                self.logger.info(
                    f"📝 Fallback signal text log saved to: {txt_filename}"
                )
            except Exception:
                pass

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        config_path = Path(self.config_path)
        if not config_path.exists():
            # Create default config if doesn't exist
            default_config = {
                "trading": {
                    "mode": "paper",
                    "risk_per_trade": 0.01,
                    "max_open_positions": 1,
                    "cycle_interval": 60,
                },
                "risk_management": {
                    "stop_loss_percent": 0.005,
                    "take_profit_percent": 0.017,
                    "risk_reward_ratio": 2.0,
                },
                "market": {
                    "timeframe": "1m",
                    "leverage": 15,
                    "symbols": [],
                },
                "strategy": {
                    "aggressive_scalping": {
                        "enabled": True,
                        "min_confidence": 0.7,
                        "profile_window": 240,
                        "london_filter": 20,
                        "new_york_filter": 30,
                    }
                },
                "exchange": {
                    "base_url": "https://api.coindcx.com",
                },
                "logging": {
                    "level": "INFO",
                    "file": "logs/bot.log",
                },
            }
            with open(config_path, "w") as f:
                yaml.dump(default_config, f, default_flow_style=False)
            return default_config

        with open(config_path, "r") as f:
            return yaml.safe_load(f)

    def _get_symbols(self) -> List[str]:
        """Get list of symbols to trade."""
        symbols = self.config.get("market", {}).get("symbols", [])

        # If empty, try to read from coins.txt
        if not symbols:
            coins_file = Path("coins.txt")
            if coins_file.exists():
                with open(coins_file, "r") as f:
                    lines = f.readlines()
                    symbols = [
                        line.strip().replace('"', "").replace("-", "").replace(" ", "")
                        for line in lines
                        if line.strip() and not line.strip().startswith("#")
                    ]
                    symbols = [s for s in symbols if s]  # Remove empty strings

        return symbols if symbols else ["BTCUSDT"]  # Default to BTC

    async def _get_klines(
        self, symbol: str, interval: str, limit: Optional[int] = None
    ) -> Optional[pd.DataFrame]:
        """Get klines for a symbol with sliding window caching."""
        # Use configured historical_candles if limit not specified
        if limit is None:
            limit = self.historical_candles

        cache_key = f"{symbol}_{interval}"

        try:
            # Check if we have cached data
            if cache_key in self.candle_cache:
                # Incremental update: fetch only latest candles
                cached_df = self.candle_cache[cache_key]
                last_timestamp_ms = self.last_candle_timestamp.get(cache_key, 0)

                if last_timestamp_ms > 0:
                    # Fetch only the incremental candles since last update
                    new_df = await self.api.get_klines(
                        symbol,
                        interval,
                        start_time=last_timestamp_ms
                        + 1000,  # Get candles after last timestamp
                        limit=self.incremental_candles,  # Only fetch latest N candles
                    )

                    if new_df is not None and not new_df.empty:
                        # Merge with cached data: remove oldest candles, add newest
                        combined_df = pd.concat([cached_df, new_df], ignore_index=True)

                        # Maintain sliding window: keep only the most recent 'limit' candles
                        if len(combined_df) > limit:  # pyright: ignore[reportOperatorIssue]
                            combined_df = combined_df.tail(limit).reset_index(drop=True)  # pyright: ignore[reportArgumentType]

                        # Update cache
                        self.candle_cache[cache_key] = combined_df

                        # Update last timestamp from the latest candle
                        if not new_df.empty:
                            latest_timestamp_ns = new_df.index[-1].value  # pyright: ignore[reportAttributeAccessIssue]
                            latest_timestamp_ms = latest_timestamp_ns // 1000000
                            self.last_candle_timestamp[cache_key] = latest_timestamp_ms

                        # Commented out to reduce log noise - sliding window updates happen frequently
                        # self.logger.debug(
                        #     f"📊 {symbol} {interval}: Sliding window updated with {len(new_df)} new candles "
                        #     f"(total: {len(combined_df)}, removed oldest to maintain {limit})"
                        # )
                        return combined_df.copy()
                    else:
                        # No new candles, return cached data
                        self.logger.debug(
                            f"📊 {symbol} {interval}: Using cached data ({len(cached_df)} candles)"
                        )
                        return cached_df.copy()
                else:
                    # Fallback: recache if timestamp is invalid
                    self.logger.warning(
                        f"📊 {symbol} {interval}: Invalid timestamp, recaching..."
                    )
                    self.candle_cache.pop(cache_key, None)
                    self.last_candle_timestamp.pop(cache_key, None)

            # First time or cache miss: fetch full historical data
            # Commented out to reduce log noise - initial candle fetches happen for every symbol
            # self.logger.debug(
            #     f"📊 {symbol} {interval}: Initial fetch of {limit} candles"
            # )
            df = await self.api.get_klines(symbol, interval, limit=limit)  # pyright: ignore[reportArgumentType]
            if df is None or df.empty:
                return None

            # Cache the full dataset
            self.candle_cache[cache_key] = df.copy()

            # Store last timestamp for incremental updates
            if not df.empty:
                latest_timestamp_ns = df.index[-1].value  # pyright: ignore[reportAttributeAccessIssue]
                latest_timestamp_ms = latest_timestamp_ns // 1000000
                self.last_candle_timestamp[cache_key] = latest_timestamp_ms

            return df

        except Exception as e:
            self.logger.error(f"Error fetching {interval} klines for {symbol}: {e}")
            # Return cached data if available as fallback
            if cache_key in self.candle_cache:
                self.logger.warning(
                    f"⚠️ Using cached {interval} data for {symbol} due to API error"
                )
                return self.candle_cache[cache_key].copy()
            return None

    async def _get_account_balance(self) -> float:
        """Get account balance from FUTURES wallet only (not spot)."""
        try:
            # FUTURES TRADING ONLY - Use futures wallet endpoint
            self.logger.debug("🔍 Fetching balance from CoinDCX Futures wallet...")
            wallet = await self.api.get_futures_wallet_details()

            # Log raw response for debugging
            self.logger.debug(f"🔍 Futures wallet API response: {wallet}")

            # CoinDCX Futures API returns a LIST directly: [{'currency_short_name': 'INR', 'balance': '5567.70', ...}, ...]
            if isinstance(wallet, list) and len(wallet) > 0:
                self.logger.debug(
                    f"🔍 Found {len(wallet)} currencies in futures wallet (list format)"
                )
                # First pass: Look specifically for USDT
                for item in wallet:
                    if not isinstance(item, dict):
                        continue

                    currency = (
                        item.get("currency_short_name")
                        or item.get("currency")
                        or item.get("currency_code")
                        or item.get("coin")
                        or ""
                    )

                    if currency == "USDT":
                        # Calculate USDT balance - API 'balance' field contains available balance
                        available_str = item.get("balance", "0")
                        locked_str = item.get("locked_balance", "0")
                        available_balance = (
                            float(available_str) if available_str else 0.0
                        )
                        locked_balance = float(locked_str) if locked_str else 0.0
                        # Calculate total as available + locked
                        total_balance = available_balance + locked_balance

                        # Use available_balance field if present (overrides balance field)
                        available_balance_field = item.get("available_balance")
                        if available_balance_field is not None:
                            available_balance = (
                                float(available_balance_field)
                                if available_balance_field
                                else available_balance
                            )
                            total_balance = available_balance + locked_balance

                        # Final balance to use (available balance for trading)
                        balance = available_balance

                        if balance > 0:
                            available_balance = balance
                            self.logger.info(
                                f"✅ Found USDT balance in FUTURES wallet: "
                                f"Available={available_balance:.2f}, Locked={locked_balance:.2f}, Total={total_balance:.2f}"
                            )
                            return available_balance

                # Second pass: Look for INR only if no USDT found
                for item in wallet:
                    if not isinstance(item, dict):
                        continue

                    currency = (
                        item.get("currency_short_name")
                        or item.get("currency")
                        or item.get("currency_code")
                        or item.get("coin")
                        or ""
                    )

                    if currency == "INR":
                        # Calculate INR balance (will be converted to USDT later) - API 'balance' field contains available balance
                        available_str = item.get("balance", "0")
                        locked_str = item.get("locked_balance", "0")
                        available_balance = (
                            float(available_str) if available_str else 0.0
                        )
                        locked_balance = float(locked_str) if locked_str else 0.0
                        # Calculate total as available + locked
                        total_balance = available_balance + locked_balance

                        # Use available_balance field if present (overrides balance field)
                        available_balance_field = item.get("available_balance")
                        if available_balance_field is not None:
                            available_balance = (
                                float(available_balance_field)
                                if available_balance_field
                                else available_balance
                            )
                            total_balance = available_balance + locked_balance

                        # Final balance to use (available balance for trading)
                        balance = available_balance

                        if balance > 0:
                            available_balance = balance
                            self.logger.info(
                                f"✅ Found INR balance in FUTURES wallet: "
                                f"Available={available_balance:.2f}, Locked={locked_balance:.2f}, Total={total_balance:.2f} - Will convert to USDT"
                            )
                            return available_balance

                # Log all currencies found for debugging
                currencies_found = []
                for item in wallet:
                    if isinstance(item, dict):
                        currency = (
                            item.get("currency_short_name")
                            or item.get("currency")
                            or item.get("currency_code")
                            or item.get("coin")
                            or "unknown"
                        )
                        currencies_found.append(currency)
                self.logger.info(
                    f"📊 Futures wallet currencies found: {currencies_found}"
                )

            # Also handle dict format (if API changes or returns wrapped response)
            elif isinstance(wallet, dict):
                # Format 1: {"data": [{"currency_short_name": "INR", "balance": 1000}, ...]}
                if "data" in wallet:
                    data = wallet["data"]
                    if isinstance(data, list) and len(data) > 0:
                        self.logger.debug(
                            f"🔍 Found {len(data)} currencies in futures wallet data (nested format)"
                        )
                        # First: Look for USDT balance
                        for item in data:
                            if not isinstance(item, dict):
                                continue
                            currency = (
                                item.get("currency_short_name")
                                or item.get("currency")
                                or item.get("currency_code")
                                or item.get("coin")
                                or ""
                            )
                            if currency == "USDT":
                                # API 'balance' field contains available balance
                                available_balance = float(item.get("balance", 0) or 0)
                                locked_balance = float(
                                    item.get("locked_balance", 0) or 0
                                )
                                # Calculate total as available + locked
                                total_balance = available_balance + locked_balance

                                # Use available_balance field if present
                                available_field = item.get("available_balance")
                                if available_field is not None:
                                    available_balance = (
                                        float(available_field)
                                        if available_field
                                        else available_balance
                                    )
                                    total_balance = available_balance + locked_balance

                                balance = available_balance
                                if balance > 0:
                                    available_balance = balance
                                    self.logger.info(
                                        f"✅ Found USDT balance in FUTURES wallet: Available={available_balance:.2f}"
                                    )
                                    return balance

                # Format 2: Direct balance fields in dict
                for balance_field in [
                    "available_balance",
                    "availableBalance",
                    "available",
                    "balance",
                ]:
                    if balance_field in wallet:
                        balance = float(wallet[balance_field] or 0)
                        if balance > 0:
                            currency = wallet.get(
                                "currency", wallet.get("currency_short_name", "unknown")
                            )
                            available_balance = balance
                            self.logger.info(
                                f"✅ Found balance in FUTURES wallet ({balance_field}): Available={available_balance:.2f} {currency}"
                            )
                            return balance

                # Format 3: Check if wallet itself has currency info
                if "currency" in wallet or "currency_short_name" in wallet:
                    currency = wallet.get("currency") or wallet.get(
                        "currency_short_name", ""
                    )
                    if currency == "USDT":
                        # API 'balance' field contains available balance
                        available_balance = float(wallet.get("balance", 0) or 0)
                        locked_balance = float(wallet.get("locked_balance", 0) or 0)
                        # Calculate total as available + locked
                        total_balance = available_balance + locked_balance

                        # Use available_balance field if present
                        available_field = wallet.get("available_balance")
                        if available_field is not None:
                            available_balance = (
                                float(available_field)
                                if available_field
                                else available_balance
                            )
                            total_balance = available_balance + locked_balance

                        balance = available_balance
                        if balance > 0:
                            available_balance = balance
                            self.logger.info(
                                f"✅ Found USDT balance in FUTURES wallet: Available={available_balance:.2f}"
                            )
                            return balance
                    elif currency == "INR":
                        # API 'balance' field contains available balance
                        available_balance = float(wallet.get("balance", 0) or 0)
                        locked_balance = float(wallet.get("locked_balance", 0) or 0)
                        # Calculate total as available + locked
                        total_balance = available_balance + locked_balance

                        # Use available_balance field if present
                        available_field = wallet.get("available_balance")
                        if available_field is not None:
                            available_balance = (
                                float(available_field)
                                if available_field
                                else available_balance
                            )
                            total_balance = available_balance + locked_balance

                        balance = available_balance
                        if balance > 0:
                            available_balance = balance
                            self.logger.info(
                                f"✅ Found INR balance in FUTURES wallet: Available={available_balance:.2f} - Will convert to USDT"
                            )
                            return balance

            # If we get here, no balance was found in futures wallet
            self.logger.warning(
                "⚠️  Could not determine FUTURES account balance from API. "
                "This may indicate: 1) Futures account has zero balance, 2) API permissions issue, "
                "3) Balance is in a different currency, 4) Response format changed."
            )
            self.logger.warning(f"⚠️  Raw futures wallet response: {wallet}")
            self.logger.warning(
                "⚠️  NOTE: This bot trades FUTURES only. Spot balance is not used. "
                "Please ensure you have funds in your CoinDCX Futures wallet."
            )

            # Only use default if in paper mode
            if self.trading_config.get("mode", "paper") == "paper":
                self.logger.info("📝 Paper trading mode: Using default balance 10000")
                return 10000.0
            else:
                # In live mode, return 0 to prevent trading with no balance
                self.logger.error(
                    "❌ CRITICAL: FUTURES account balance is 0.00 and mode is LIVE. Trading disabled.\n"
                    "   Please deposit funds to your CoinDCX Futures wallet."
                )
                return 0.0
        except Exception as e:
            self.logger.error(f"❌ Error fetching FUTURES wallet balance: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            # Only use default if in paper mode
            if self.trading_config.get("mode", "paper") == "paper":
                self.logger.info(
                    "📝 Paper trading mode: Using default balance 10000 (error fallback)"
                )
                return 10000.0
            else:
                self.logger.error(
                    "❌ CRITICAL: Error fetching FUTURES wallet balance in LIVE mode. Trading disabled.\n"
                    "   Please check: 1) API keys have Futures permissions, 2) Futures wallet has funds"
                )
                return 0.0

    async def _process_symbol(self, symbol: str) -> Optional[Dict]:
        """Process a single symbol and generate signals."""
        try:
            # self.logger.debug(f"[{symbol}] 🔍 Starting analysis...")  # Too verbose for 536 symbols
            # Get klines for both timeframes
            df_5m = await self._get_klines(symbol, "5m")
            df_1m = await self._get_klines(symbol, "1m")

            if df_5m is None or df_1m is None:
                self.logger.debug(f"[{symbol}] Insufficient data")
                return None

            if len(df_5m) < 50 or len(df_1m) < 50:
                self.logger.debug(f"[{symbol}] Not enough historical data")
                return None

            # Calculate VWAP for 1-minute data
            df_1m = self._add_vwap(df_1m)

            # Get profile timeframe from strategy config
            profile_timeframe = self.strategy.profile_timeframe
            df_profile = None

            # Fetch profile timeframe data if different from 5m
            if profile_timeframe != "5m":
                df_profile = await self._get_klines(symbol, profile_timeframe)
                if df_profile is None or len(df_profile) < 50:
                    self.logger.debug(
                        f"[{symbol}] Insufficient profile timeframe ({profile_timeframe}) data, using 5m"
                    )
                    df_profile = None  # Fallback to df_5m

            # Generate signal using strategy
            signal = await self.strategy.generate_signal(
                symbol, df_5m, df_1m, df_profile
            )

            # Store signal in MongoDB if generated
            if signal:
                self.logger.debug(
                    f"[{symbol}] 📊 Signal generated: {signal.get('direction', 'unknown')} @ {signal.get('entry_price', 'unknown')}"
                )

                if self.mongodb_storage:
                    try:
                        self.logger.debug(
                            f"[{symbol}] 🔄 Attempting to store signal in MongoDB..."
                        )
                        stored = await self.mongodb_storage.store_fabian_signal(signal)
                        if stored:
                            self.logger.info(f"[{symbol}] ✅ Signal stored in MongoDB")
                        else:
                            self.logger.warning(
                                f"[{symbol}] ⚠️ Failed to store signal in MongoDB (returned False)"
                            )
                    except Exception as e:
                        self.logger.error(
                            f"[{symbol}] ❌ Error storing signal in MongoDB: {e}"
                        )
                else:
                    self.logger.warning(f"[{symbol}] ⚠️ MongoDB storage not available")
            else:
                self.logger.debug(f"[{symbol}] 📊 No signal generated")

            self.logger.debug(f"[{symbol}] Signal result: {signal}")

            return signal

        except Exception as e:
            self.logger.error(f"Error processing {symbol}: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            return None

    def _add_vwap(self, df: pd.DataFrame) -> pd.DataFrame:
        """Add VWAP (Volume Weighted Average Price) to the dataframe."""
        if df.empty or "volume" not in df.columns:
            return df

        # VWAP = cumulative(typical_price * volume) / cumulative(volume)
        # Typical price = (high + low + close) / 3
        df = df.copy()
        df["typical_price"] = (df["high"] + df["low"] + df["close"]) / 3
        df["price_volume"] = df["typical_price"] * df["volume"]
        df["cum_price_volume"] = df["price_volume"].cumsum()
        df["cum_volume"] = df["volume"].cumsum()
        df["vwap"] = df["cum_price_volume"] / df["cum_volume"]

        return df

    async def _execute_signal(self, signal: Dict) -> None:
        """Execute a trading signal."""
        symbol = signal["symbol"]
        side = signal["side"]
        signal_type = signal.get("signal_type", "fabian_limit")

        # Get risk management config for SL/TP percentages
        risk_config = self.config.get("risk_management", {})
        stop_loss_percent = risk_config.get("stop_loss_percent", 0.005)  # 0.5%
        take_profit_percent = risk_config.get("take_profit_percent", 0.017)  # 1.7%

        # Initialize variables
        entry_price = 0.0
        stop_loss = 0.0
        take_profit = 0.0

        if signal_type == "fabian_market":
            # MARKET ORDER: Get current price and use as entry price
            # SL/TP calculated as percentages from entry price
            ticker = await self.api.get_ticker(symbol)
            if ticker and "last_price" in ticker:
                current_price = float(ticker["last_price"])
                entry_price = current_price  # FIX: Set entry_price for validation

                # Calculate SL/TP as percentages from current price
                if side.lower() == "long":
                    calculated_stop_loss = current_price * (1 - stop_loss_percent)
                    calculated_take_profit = current_price * (1 + take_profit_percent)
                else:  # short
                    calculated_stop_loss = current_price * (1 + stop_loss_percent)
                    calculated_take_profit = current_price * (1 - take_profit_percent)

                self.logger.info(
                    f"🔥 EXECUTING MARKET SIGNAL: {symbol} {side.upper()} @ {current_price:.4f} "
                    f"(SL: {calculated_stop_loss:.4f}, TP: {calculated_take_profit:.4f})"
                )

                balance = await self._get_account_balance()

                result = await self.order_manager.execute_trade(
                    symbol=symbol,
                    side=side,
                    entry_price=current_price,  # Use current price as entry
                    stop_loss=calculated_stop_loss,  # Pre-calculated SL
                    take_profit=calculated_take_profit,  # Pre-calculated TP
                    account_balance=balance,
                    order_type="MARKET",
                )
            else:
                self.logger.warning(
                    f"❌ Could not get current price for {symbol} market order"
                )
                return

        else:
            # LIMIT ORDER: Use existing validation logic
            entry_price = signal["entry_price"]
            stop_loss = signal["stop_loss"]
            take_profit = signal["take_profit"]

            self.logger.info(
                f"🔥 EXECUTING LIMIT SIGNAL: {symbol} {side.upper()} @ {entry_price:.4f} SL={stop_loss:.4f} TP={take_profit:.4f}"
            )

        # Validate signal against current market price to prevent stale signals
        try:
            ticker = await self.api.get_ticker(symbol)
            if ticker and "last_price" in ticker:
                current_price = float(ticker["last_price"])
                self.logger.debug(
                    f"📈 Current market price for {symbol}: {current_price:.4f}"
                )

                # For SHORT signals: entry price should be below current price, stop loss should be above current price
                # For LONG signals: entry price should be above current price, stop loss should be below current price
                if side.lower() == "short":
                    if entry_price >= current_price * 0.999:  # Allow 0.1% tolerance
                        self.logger.warning(
                            f"❌ Signal invalid: SHORT entry price {entry_price:.4f} not below current price {current_price:.4f}"
                        )
                        return
                    if stop_loss <= current_price * 1.001:  # Allow 0.1% tolerance
                        self.logger.warning(
                            f"❌ Signal invalid: SHORT stop loss {stop_loss:.4f} not above current price {current_price:.4f}"
                        )
                        return
                elif side.lower() == "long":
                    if entry_price <= current_price * 1.001:  # Allow 0.1% tolerance
                        self.logger.warning(
                            f"❌ Signal invalid: LONG entry price {entry_price:.4f} not above current price {current_price:.4f}"
                        )
                        return
                    if stop_loss >= current_price * 0.999:  # Allow 0.1% tolerance
                        self.logger.warning(
                            f"❌ Signal invalid: LONG stop loss {stop_loss:.4f} not below current price {current_price:.4f}"
                        )
                        return

                self.logger.info(
                    f"✅ Signal validated - {side.upper()} @ {entry_price:.4f} vs market {current_price:.4f}"
                )
            else:
                self.logger.warning(
                    f"❌ Could not fetch current price for {symbol}, skipping signal validation"
                )
                return
        except Exception as e:
            self.logger.error(f"❌ Error validating signal for {symbol}: {e}")
            return

        # Get account balance
        balance = await self._get_account_balance()

        # Execute trade
        result = await self.order_manager.execute_trade(
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            account_balance=balance,
        )

        if result:
            self.logger.info(
                f"🚀🚀🚀 ✅ Trade executed: {symbol} {side.upper()} @ {entry_price:.4f}"
            )
        else:
            self.logger.warning(f"❌ Trade execution failed for {symbol}")

    async def _check_positions(self) -> None:
        """Check and manage open positions."""
        try:
            # Get current prices for all symbols with positions
            positions = self.order_manager.get_open_positions()
            if not positions:
                return

            # Fetch all tickers in parallel
            async def get_ticker_data(symbol: str) -> tuple:
                ticker = await self.api.get_ticker(symbol)
                if ticker and "last_price" in ticker:
                    return symbol, float(ticker["last_price"])
                return symbol, None

            # Fetch all tickers concurrently
            ticker_tasks = [get_ticker_data(symbol) for symbol in positions.keys()]
            ticker_results = await asyncio.gather(*ticker_tasks, return_exceptions=True)

            current_prices = {}
            for result in ticker_results:
                if isinstance(result, Exception):
                    continue
                symbol, price = result  # pyright: ignore[reportGeneralTypeIssues]
                if price is not None:
                    current_prices[symbol] = price

            if current_prices:
                # Get market data for trailing stop in parallel
                async def get_market_data(symbol: str) -> tuple:
                    df_1m = await self._get_klines(symbol, "1m", limit=100)
                    return symbol, df_1m

                market_data_tasks = [
                    get_market_data(symbol) for symbol in positions.keys()
                ]
                market_data_results = await asyncio.gather(
                    *market_data_tasks, return_exceptions=True
                )

                market_data = {}
                for result in market_data_results:
                    if isinstance(result, Exception):
                        continue
                    symbol, df_1m = result  # pyright: ignore[reportGeneralTypeIssues]
                    if df_1m is not None:
                        market_data[symbol] = df_1m

                # Check positions
                closed = await self.order_manager.check_positions(
                    current_prices, market_data
                )

                for pos in closed:
                    self.logger.info(
                        f"📊 Position closed: {pos['symbol']} {pos['side'].upper()} "
                        f"P&L: {pos.get('pnl', 0):.2f} USDT ({pos.get('pnl_percent', 0):.2f}%)"
                    )

        except Exception as e:
            self.logger.error(f"Error checking positions: {e}")

    async def run_cycle(self) -> None:
        """Run one trading cycle."""
        self.logger.info(
            f"🔄 Starting trading cycle for {len(self.symbols)} symbols..."
        )

        # Load positions from API
        await self.order_manager._load_state()

        # Check existing positions
        await self._check_positions()

        # Process all symbols in parallel batches
        max_concurrent = self.config.get("trading", {}).get(
            "max_concurrent_symbols", 20
        )

        async def process_and_execute(symbol: str) -> None:
            """Process symbol and execute signal if valid."""
            try:
                signal = await self._process_symbol(symbol)

                if signal:
                    # Check if we need to reverse position
                    existing_position = self.order_manager.open_positions.get(symbol)
                    if existing_position:
                        existing_side = existing_position.get("side", "").lower()
                        signal_side = signal["side"].lower()

                        if existing_side != signal_side:
                            # Position reversal needed
                            self.logger.info(
                                f"🔄 [{symbol}] POSITION REVERSAL: Existing {existing_side.upper()} → New {signal_side.upper()} signal"
                            )

                            # Get current market price for closing
                            pair = await self.api._convert_symbol_to_pair(symbol)
                            if not pair:
                                self.logger.error(
                                    f"❌ [{symbol}] Cannot convert symbol to pair for position reversal"
                                )
                                return

                            ticker_data = await self.api.get_ticker(pair)
                            if not ticker_data or "price" not in ticker_data:
                                self.logger.error(
                                    f"❌ [{symbol}] Cannot get current price for position reversal"
                                )
                                return

                            # current_price = float(ticker_data["price"])

                            # Close existing position first
                            # close_result = await self.order_manager._close_position(
                            #     symbol,
                            #     current_price,  # pyright: ignore[reportArgumentType]
                            #     "Position reversal - closing existing position",  # pyright: ignore[reportArgumentType]
                            # )

                            # if close_result:
                            #     self.logger.info(
                            #         f"✅ [{symbol}] Successfully closed existing {existing_side.upper()} position for reversal"
                            #     )

                            #     # Now open new position in opposite direction
                            #     balance = await self._get_account_balance()
                            #     result = await self.order_manager.execute_trade(
                            #         symbol=symbol,
                            #         side=signal["side"],
                            #         entry_price=signal["entry_price"],
                            #         stop_loss=signal["stop_loss"],
                            #         take_profit=signal["take_profit"],
                            #         account_balance=balance,
                            #     )

                            #     if result:
                            #         self.logger.info(
                            #             f"✅ [{symbol}] Position reversal completed: {existing_side.upper()} → {signal_side.upper()}"
                            #         )
                            #     else:
                            #         self.logger.error(
                            #             f"❌ [{symbol}] Failed to open new position after reversal"
                            #         )
                            # else:
                            #     self.logger.error(
                            #         f"❌ [{symbol}] Failed to close existing position for reversal"
                            #     )
                            #     return  # Don't proceed with new position
                        else:
                            # Same direction - skip signal
                            self.logger.debug(
                                f"⏭️ [{symbol}] Skipping signal - already have {existing_side.upper()} position"
                            )
                            return
                    else:
                        # No existing position, check if we can open new position
                        can_open = self.order_manager.can_open_position(symbol)
                        self.logger.debug(
                            f"[{symbol}] Position check: can_open={can_open}, current_positions={len(self.order_manager.open_positions)}/{self.order_manager.max_positions}"
                        )
                        if can_open:
                            await self._execute_signal(signal)
                        else:
                            if (
                                len(self.order_manager.open_positions)
                                >= self.order_manager.max_positions
                            ):
                                open_symbols = list(
                                    self.order_manager.open_positions.keys()
                                )
                                self.logger.debug(
                                    f"[{symbol}] Cannot open position: Max positions ({self.order_manager.max_positions}) reached. "
                                    f"Currently have {len(self.order_manager.open_positions)} open position(s): {', '.join(open_symbols)}"
                                )
            except Exception as e:
                self.logger.error(f"Error in cycle for {symbol}: {e}")

        # Process symbols in batches to avoid overwhelming the API
        total_symbols = len(self.symbols)
        total_batches = (total_symbols + max_concurrent - 1) // max_concurrent

        for i in range(0, len(self.symbols), max_concurrent):
            batch = self.symbols[i : i + max_concurrent]
            batch_num = i // max_concurrent + 1
            self.logger.info(
                f"🔄 Processing batch {batch_num}/{total_batches}: {len(batch)} symbols "
                f"({i + 1}-{min(i + max_concurrent, total_symbols)} of {total_symbols})"
            )

            # Time the batch processing
            import time

            batch_start_time = time.time()

            # Process batch in parallel
            results = await asyncio.gather(
                *[process_and_execute(symbol) for symbol in batch],
                return_exceptions=True,
            )

            batch_duration = time.time() - batch_start_time

            # Count successful signals in this batch
            signals_in_batch = sum(
                1
                for result in results
                if result is not None and not isinstance(result, Exception)
            )
            self.logger.info(
                f"✅ Batch {batch_num}/{total_batches} completed in {batch_duration:.1f}s: "
                f"{signals_in_batch} signals from {len(batch)} symbols ({signals_in_batch / len(batch) * 100:.1f}% success rate)"
            )

            # Small delay between batches to respect API rate limits
            if i + max_concurrent < len(self.symbols):
                await asyncio.sleep(0.5)

        self.logger.info(
            f"✅ Trading cycle completed - processed {total_symbols} symbols in {total_batches} batches"
        )

    async def run(self) -> None:
        """Main bot loop."""
        self.logger.info("🚀 Starting trading bot...")

        # Fetch and display account balance at startup
        try:
            self.logger.info("📊 Fetching account balance...")
            balance = await self._get_account_balance()
            self.initial_balance = balance

            currency = "USDT"  # Default, will be shown in balance fetch
            mode = self.trading_config.get("mode", "paper")

            if balance > 0:
                self.logger.info(f"💰 Account Balance: {balance:.2f} {currency}")
                if mode == "live":
                    self.logger.info(
                        f"✅ Live trading mode - Ready to trade with {balance:.2f} {currency}"
                    )
                else:
                    self.logger.info(
                        f"📝 Paper trading mode - Using balance {balance:.2f} {currency} for simulation"
                    )
            else:
                if mode == "live":
                    self.logger.error(
                        "❌ CRITICAL: Account balance is 0.00 in LIVE mode!\n"
                        "   Trading is DISABLED. Please deposit funds to your account."
                    )
                    return  # Exit if no balance in live mode
                else:
                    self.logger.warning(
                        "⚠️  Account balance is 0.00. Using default 10000 for paper trading."
                    )
        except Exception as e:
            self.logger.error(f"❌ Error fetching account balance at startup: {e}")
            if self.trading_config.get("mode", "paper") == "live":
                self.logger.error(
                    "❌ Cannot start in LIVE mode without balance. Exiting."
                )
                return
            else:
                self.logger.warning("📝 Continuing in paper mode with default balance")

        # Start websocket clients for real-time price data
        self.logger.info("🔌 Initializing websocket price feeds...")
        successful_ws_connections = await self._start_websocket_clients()

        if successful_ws_connections > 0:
            # Wait for websockets to establish connections and receive initial data
            self.logger.info("⏳ Waiting for websocket connections to stabilize...")
            await asyncio.sleep(10)  # Give websockets time to connect and subscribe

            # Check how many symbols have fresh price data
            price_cache = get_price_cache()
            cache_stats = price_cache.get_cache_stats()
            symbols_with_price = cache_stats.get("fresh_entries", 0)

            self.logger.info(
                f"📊 Price cache status: {symbols_with_price}/{len(self.symbols)} symbols have fresh data"
            )

            # Start ping task to keep websocket connections alive
            self.websocket_ping_task = asyncio.create_task(
                self._ping_websocket_clients()
            )

            # Start health monitoring task for automatic reconnection
            self.websocket_reconnection_task = asyncio.create_task(
                self._monitor_websocket_health()
            )
            self.logger.info(
                "🔄 Started websocket connection maintenance & health monitoring"
            )
        else:
            self.logger.warning(
                "⚠️  No websocket connections established - falling back to REST API only"
            )

        try:
            while True:
                await self.run_cycle()
                self.logger.debug(
                    f"⏰ Waiting {self.cycle_interval}s until next cycle..."
                )
                await asyncio.sleep(self.cycle_interval)

        except KeyboardInterrupt:
            self.logger.info("⏹️  Bot stopped by user")
        except Exception as e:
            self.logger.error(f"❌ Bot error: {e}")
            import traceback

            self.logger.error(traceback.format_exc())
        finally:
            # Cancel websocket ping task
            if self.websocket_ping_task and not self.websocket_ping_task.done():
                self.websocket_ping_task.cancel()
                try:
                    await self.websocket_ping_task
                except asyncio.CancelledError:
                    pass
                self.logger.info("🔌 Websocket ping task cancelled")

            # Cancel websocket health monitoring task
            if (
                self.websocket_reconnection_task
                and not self.websocket_reconnection_task.done()
            ):
                self.websocket_reconnection_task.cancel()
                try:
                    await self.websocket_reconnection_task
                except asyncio.CancelledError:
                    pass
                self.logger.info("🔌 Websocket health monitoring task cancelled")

            # Disconnect all websocket clients
            if self.websocket_clients:
                self.logger.info("🔌 Disconnecting websocket clients...")
                disconnect_tasks = []
                for symbol, client in self.websocket_clients.items():
                    if client:
                        disconnect_tasks.append(client.disconnect())

                if disconnect_tasks:
                    await asyncio.gather(*disconnect_tasks, return_exceptions=True)
                    self.logger.info(
                        f"🔌 Disconnected {len(self.websocket_clients)} websocket clients"
                    )

            await self.api.close()
            self.logger.info("👋 Bot shutdown complete")


async def main():
    """Main entry point."""
    config_path = "config.yaml"
    if len(sys.argv) > 1:
        config_path = sys.argv[1]

    bot = TradingBot(config_path=config_path)
    await bot.async_initialize()  # Initialize pivot points and other async components
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
