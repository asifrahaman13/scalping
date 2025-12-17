"""
Main bot orchestrator for aggressive 5-minute scalping strategy.
"""
import asyncio
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional
from datetime import datetime
import yaml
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

        # Load environment variables
        load_dotenv()
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError(
                "COINDCX_API_KEY and COINDCX_API_SECRET must be set in .env file"
            )

        # Initialize API
        base_url = self.config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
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

        self.logger.info("🤖 Trading bot initialized")
        self.logger.info(f"   Mode: {self.trading_config.get('mode', 'paper')}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Strategy: Aggressive 5-Minute Scalping")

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

    async def _get_klines(self, symbol: str, interval: str, limit: int = 500) -> Optional:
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
        """Get account balance."""
        try:
            wallet = await self.api.get_futures_wallet_details()
            if isinstance(wallet, dict):
                # CoinDCX returns wallet data in different formats
                # Try to extract balance
                if "data" in wallet:
                    data = wallet["data"]
                    if isinstance(data, list) and len(data) > 0:
                        # Find USDT or INR balance
                        for item in data:
                            currency = item.get("currency_short_name", "")
                            if currency in ["USDT", "INR"]:
                                balance = float(item.get("available_balance", 0))
                                if balance > 0:
                                    return balance
                elif "available_balance" in wallet:
                    return float(wallet["available_balance"])

            # Fallback: try spot balance
            balance_data = await self.api.get_account_balance()
            if isinstance(balance_data, list):
                for item in balance_data:
                    if item.get("currency") in ["USDT", "INR"]:
                        return float(item.get("available", 0))

            self.logger.warning("Could not determine account balance, using default 10000")
            return 10000.0
        except Exception as e:
            self.logger.error(f"Error fetching balance: {e}")
            return 10000.0  # Default fallback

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

            # Get profile timeframe from strategy config
            profile_timeframe = self.strategy.profile_timeframe
            df_profile = None
            
            # Fetch profile timeframe data if different from 5m
            if profile_timeframe != "5m":
                df_profile = await self._get_klines(symbol, profile_timeframe, limit=500)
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

    async def _execute_signal(self, signal: Dict) -> None:
        """Execute a trading signal."""
        symbol = signal["symbol"]
        side = signal["side"]
        entry_price = signal["entry_price"]
        stop_loss = signal["stop_loss"]
        take_profit = signal["take_profit"]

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
                symbol, price = result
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
                    symbol, df_1m = result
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

        # Process all symbols in parallel
        async def process_and_execute(symbol: str) -> None:
            """Process symbol and execute signal if valid."""
            try:
                signal = await self._process_symbol(symbol)

                if signal:
                    # Check if we can open position
                    if self.order_manager.can_open_position(symbol):
                        await self._execute_signal(signal)
                    else:
                        self.logger.debug(
                            f"[{symbol}] Cannot open position (max positions or already open)"
                        )
            except Exception as e:
                self.logger.error(f"Error in cycle for {symbol}: {e}")

        # Get max concurrent tasks from config (default: 20 to avoid API rate limits)
        max_concurrent = self.config.get("trading", {}).get("max_concurrent_symbols", 20)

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

