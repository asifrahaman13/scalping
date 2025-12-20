"""
Main bot orchestrator for aggressive 5-minute scalping strategy.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional
import yaml
import pandas as pd
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from bot.core.logger import setup_logger
from bot.core.risk_manager import RiskManager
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

        # Set up data fetcher callback for async reversal monitoring
        self.strategy.set_data_fetcher(self._fetch_1m_data_for_symbol)

        # Trading config
        self.trading_config = self.config.get("trading", {})
        self.symbols = self._get_symbols()
        self.cycle_interval = self.trading_config.get("cycle_interval", 60)  # seconds

        # Reversal monitoring task
        self.reversal_monitoring_task = None

        self.logger.info("🤖 Trading bot initialized (FUTURES TRADING ONLY)")
        self.logger.info(f"   Mode: {self.trading_config.get('mode', 'paper')}")
        self.logger.info("   Trading Type: Futures (not spot)")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info("   Strategy: Aggressive 5-Minute Scalping")

        # Store initial balance (will be fetched in run())
        self.initial_balance = None

    async def _fetch_1m_data_for_symbol(self, symbol: str) -> Optional[pd.DataFrame]:
        """
        Fetch 1-minute candle data for a specific symbol.
        Used by the strategy for async reversal monitoring.
        """
        try:
            # Convert symbol to pair format (e.g., BTCUSDT -> B-BTC_USDT)
            pair = await self.api._convert_symbol_to_pair(symbol)
            if not pair:
                self.logger.debug(f"Could not convert symbol {symbol} to pair format")
                return None

            df_1m = await self.api.get_klines(
                pair=pair,
                interval="1m",
                limit=50,  # Get enough data for analysis
            )
            return df_1m
        except Exception as e:
            self.logger.debug(f"Error fetching 1m data for {symbol}: {e}")
            return None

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
        self, symbol: str, interval: str, limit: int = 500
    ) -> Optional[pd.DataFrame]:
        """Get klines for a symbol."""
        try:
            df = await self.api.get_klines(symbol, interval, limit=limit)
            if df is None or df.empty:
                return None
            return df
        except Exception as e:
            self.logger.error(f"Error fetching {interval} klines for {symbol}: {e}")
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
                # Process each currency in the list
                for item in wallet:
                    if not isinstance(item, dict):
                        continue

                    # Get currency name
                    currency = (
                        item.get("currency_short_name")
                        or item.get("currency")
                        or item.get("currency_code")
                        or item.get("coin")
                        or ""
                    )

                    # Get balance - CoinDCX Futures uses 'balance' field (total balance)
                    # For available balance, use balance - locked_balance
                    # Handle string values from API
                    balance_str = item.get("balance", "0")
                    locked_str = item.get("locked_balance", "0")

                    total_balance = float(balance_str) if balance_str else 0.0
                    locked_balance = float(locked_str) if locked_str else 0.0
                    available_balance = total_balance - locked_balance

                    # Use available_balance field if present, otherwise calculate from balance - locked_balance
                    available_balance_field = item.get("available_balance")
                    if available_balance_field is not None:
                        available_balance = (
                            float(available_balance_field)
                            if available_balance_field
                            else available_balance
                        )

                    # Final balance to use (prefer available, fallback to total)
                    balance = (
                        available_balance if available_balance > 0 else total_balance
                    )

                    self.logger.debug(
                        f"🔍 Currency: {currency}, "
                        f"balance: {item.get('balance')}, "
                        f"locked_balance: {item.get('locked_balance')}, "
                        f"available_balance: {item.get('available_balance')}, "
                        f"calculated available: {available_balance:.2f}"
                    )

                    if currency in ["USDT", "INR"] and balance > 0:
                        self.logger.info(
                            f"✅ Found {currency} balance in FUTURES wallet: {balance:.2f} (Total: {total_balance:.2f}, Locked: {locked_balance:.2f})"
                        )
                        return balance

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
                        # Find USDT or INR balance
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
                            # Get balance - prefer available_balance, fallback to balance
                            total_balance = float(item.get("balance", 0) or 0)
                            locked_balance = float(item.get("locked_balance", 0) or 0)
                            available_balance = total_balance - locked_balance

                            balance = (
                                float(item.get("available_balance", 0) or 0)
                                or available_balance
                                or total_balance
                                or float(item.get("available", 0) or 0)
                                or 0.0
                            )

                            if currency in ["USDT", "INR"] and balance > 0:
                                self.logger.info(
                                    f"✅ Found {currency} balance in FUTURES wallet: {balance:.2f}"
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
                            self.logger.info(
                                f"✅ Found balance in FUTURES wallet ({balance_field}): {balance:.2f} {currency}"
                            )
                            return balance

                # Format 3: Check if wallet itself has currency info
                if "currency" in wallet or "currency_short_name" in wallet:
                    currency = wallet.get("currency") or wallet.get(
                        "currency_short_name", ""
                    )
                    if currency in ["USDT", "INR"]:
                        total_balance = float(wallet.get("balance", 0) or 0)
                        locked_balance = float(wallet.get("locked_balance", 0) or 0)
                        available_balance = total_balance - locked_balance
                        balance = float(
                            wallet.get("available_balance", available_balance)
                            or available_balance
                            or 0
                        )
                        if balance > 0:
                            self.logger.info(
                                f"✅ Found {currency} balance in FUTURES wallet: {balance:.2f}"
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
            # Get klines for both timeframes
            df_5m = await self._get_klines(symbol, "5m", limit=500)
            df_1m = await self._get_klines(symbol, "1m", limit=500)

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
                df_profile = await self._get_klines(
                    symbol, profile_timeframe, limit=500
                )
                if df_profile is None or len(df_profile) < 50:
                    self.logger.debug(
                        f"[{symbol}] Insufficient profile timeframe ({profile_timeframe}) data, using 5m"
                    )
                    df_profile = None  # Fallback to df_5m

            # Generate signal using strategy
            signal = self.strategy.generate_signal(symbol, df_5m, df_1m, df_profile)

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
        entry_price = signal["entry_price"]
        stop_loss = signal["stop_loss"]
        take_profit = signal["take_profit"]

        self.logger.info(
            f"🔥 EXECUTING SIGNAL: {symbol} {side.upper()} @ {entry_price:.4f} SL={stop_loss:.4f} TP={take_profit:.4f}"
        )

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
        self.logger.info("🔄 Starting trading cycle...")

        # Load positions from API
        await self.order_manager._load_state()

        # Check existing positions
        await self._check_positions()

        # Check for confirmed signals from async reversal monitoring
        confirmed_signals = await self.strategy.check_monitored_symbols_async()
        if confirmed_signals:
            self.logger.info(
                f"🎯 MAIN LOOP: Processing {len(confirmed_signals)} confirmed signals from async monitoring"
            )

        for signal in confirmed_signals:
            try:
                self.logger.info(
                    f"🎯🎯🎯🎯🎯🎯🎯🎯 CONFIRMED SIGNAL from async monitoring: {signal['symbol']} {signal['side'].upper()} "
                    f"@ {signal['entry_price']:.4f} (confidence: {signal['confidence']:.2f})"
                )

                # Extract signal details
                symbol = signal["symbol"]
                side = signal["side"]
                entry_price = signal["entry_price"]
                stop_loss = signal["stop_loss"]
                take_profit = signal["take_profit"]

                # Get account balance
                balance = await self._get_account_balance()
                self.logger.info(f"💰 Account balance for trade: {balance:.2f}")

                # Log trade details
                self.logger.info(
                    f"📋 Executing ASYNC signal: {symbol} {side.upper()} "
                    f"@ {entry_price:.4f} SL={stop_loss:.4f} TP={take_profit:.4f}"
                )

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
                    self.logger.info(f"✅ ASYNC trade executed successfully: {result}")
                else:
                    self.logger.warning(
                        "⚠️ ASYNC trade execution returned None/empty result"
                    )
            except Exception as e:
                self.logger.error(
                    f"❌ Error executing confirmed signal for {signal['symbol']}: {e}"
                )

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
        for i in range(0, len(self.symbols), max_concurrent):
            batch = self.symbols[i : i + max_concurrent]
            self.logger.debug(
                f"Processing batch {i // max_concurrent + 1}: {len(batch)} symbols"
            )

            # Process batch in parallel
            await asyncio.gather(
                *[process_and_execute(symbol) for symbol in batch],
                return_exceptions=True,
            )

            # Small delay between batches to respect API rate limits
            if i + max_concurrent < len(self.symbols):
                await asyncio.sleep(0.5)

        self.logger.info("✅ Trading cycle completed")

    async def run(self) -> None:
        """Main bot loop."""
        self.logger.info("🚀 Starting trading bot...")

        # Fetch and display account balance at startup
        try:
            self.logger.info("📊 Fetching account balance...")
            balance = await self._get_account_balance()
            self.initial_balance = balance

            currency = "INR"  # Default, will be shown in balance fetch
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

        # Start reversal monitoring task
        reversal_config = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("reversal_confirmation", {})
        )
        if reversal_config.get("enable_reversal_monitoring", True):
            self.reversal_monitoring_task = asyncio.create_task(
                self.strategy.run_async_monitoring()
            )
            self.logger.info("🔄 Started background reversal monitoring task")

        try:
            while True:
                await self.run_cycle()
                await asyncio.sleep(self.cycle_interval)

        except KeyboardInterrupt:
            self.logger.info("⏹️  Bot stopped by user")
        except Exception as e:
            self.logger.error(f"❌ Bot error: {e}")
            import traceback

            self.logger.error(traceback.format_exc())
        finally:
            # Cancel reversal monitoring task
            if (
                self.reversal_monitoring_task
                and not self.reversal_monitoring_task.done()
            ):
                self.reversal_monitoring_task.cancel()
                try:
                    await self.reversal_monitoring_task
                except asyncio.CancelledError:
                    pass
                self.logger.info("🔄 Reversal monitoring task cancelled")

            await self.api.close()
            self.logger.info("👋 Bot shutdown complete")


async def main():
    """Main entry point."""
    config_path = "config.yaml"
    if len(sys.argv) > 1:
        config_path = sys.argv[1]

    bot = TradingBot(config_path=config_path)
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
