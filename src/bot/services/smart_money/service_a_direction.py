"""
Service A: Direction Determination Service
Smart Money Concept - Step 1

Analyzes 30-minute candles to determine market structure direction.
Returns: bullish, bearish, or ranged

This service continuously monitors market structure and publishes direction
data to Redis for Service B to consume.
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import pandas as pd
import redis.asyncio as redis
import yaml

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from bot.core.logger import setup_logger
from bot.exchange.coindcx_api import CoinDCXAPI


class DirectionService:
    """
    Service A: Market Direction Determination

    Analyzes 30-minute candles to determine market structure:
    - bullish: Higher highs and higher lows
    - bearish: Lower highs and lower lows
    - ranged: Mixed structure, no clear trend
    """

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize the Direction Service."""
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        log_config = self.config.get("logging", {})
        self.logger = setup_logger(
            name="service_a_direction",
            log_level=log_config.get("level", "INFO"),
            log_file="logs/service_a_direction.log",
        )

        # Redis configuration
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True
        )

        # Service configuration
        self.key_prefix = redis_config.get("key_prefix", "smc")
        self.direction_ttl = redis_config.get("direction_ttl", 300)  # 5 minutes
        self.analysis_interval_seconds = redis_config.get("analysis_interval_seconds", 600)  # 10 minutes

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", ["BTCUSDT"])
        self.timeframe = "30m"  # 30-minute candles for market structure

        # Direction determination parameters
        self.candles_required = 20  # Minimum candles needed for analysis
        self.structure_lookback = 5  # Candles to check for structure breaks

        # API setup (for data fetching)
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        base_url = self.config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

        self.logger.info("🚀 Direction Service (Service A) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.direction_ttl}s")
        self.logger.info(f"   Analysis interval: {self.analysis_interval_seconds}s ({self.analysis_interval_seconds//60}min)")

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, 'r') as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _get_redis_key(self, symbol: str) -> str:
        """Generate Redis key for direction data."""
        return f"{self.key_prefix}:direction:{symbol}"

    def _analyze_market_structure(self, df: pd.DataFrame, symbol: str) -> str:
        """
        Analyze market structure from 30-minute candles.

        Logic:
        - Find recent swing highs and swing lows
        - Check if structure is broken (higher highs/higher lows = bullish,
          lower highs/lower lows = bearish, mixed = ranged)

        Args:
            df: DataFrame with OHLCV data (30m candles)
            symbol: Trading symbol

        Returns:
            "bullish", "bearish", or "ranged"
        """
        if len(df) < self.candles_required:
            self.logger.debug(f"[{symbol}] Insufficient data: {len(df)} < {self.candles_required}")
            return "ranged"

        try:
            highs = df['high'].values
            lows = df['low'].values

            # Get recent candles for structure analysis
            recent_highs = highs[-self.structure_lookback:]
            recent_lows = lows[-self.structure_lookback:]

            # Check for bullish structure (higher highs and higher lows)
            higher_highs = recent_highs[-1] > recent_highs[0]
            higher_lows = recent_lows[-1] > recent_lows[0]

            # Check for bearish structure (lower highs and lower lows)
            lower_highs = recent_highs[-1] < recent_highs[0]
            lower_lows = recent_lows[-1] < recent_lows[0]

            if higher_highs and higher_lows:
                self.logger.debug(f"[{symbol}] Bullish structure detected")
                return "bullish"
            elif lower_highs and lower_lows:
                self.logger.debug(f"[{symbol}] Bearish structure detected")
                return "bearish"
            else:
                self.logger.debug(f"[{symbol}] Ranged structure detected")
                return "ranged"

        except Exception as e:
            self.logger.error(f"[{symbol}] Error analyzing market structure: {e}")
            return "ranged"

    async def _publish_direction_data(self, symbol: str, direction: str, df: pd.DataFrame) -> None:
        """
        Publish direction data to Redis for Service B to consume.

        Args:
            symbol: Trading symbol
            direction: Market direction ("bullish", "bearish", "ranged")
            df: DataFrame with candle data for context
        """
        try:
            # Prepare direction data
            direction_data = {
                "symbol": symbol,
                "direction": direction,
                "timestamp": datetime.now().isoformat(),
                "timeframe": self.timeframe,
                "candles_analyzed": len(df),
                "last_candle": {
                    "timestamp": str(df.index[-1]),
                    "open": float(df.iloc[-1]['open']),
                    "high": float(df.iloc[-1]['high']),
                    "low": float(df.iloc[-1]['low']),
                    "close": float(df.iloc[-1]['close']),
                    "volume": float(df.iloc[-1]['volume'])
                }
            }

            # Publish to Redis
            redis_key = self._get_redis_key(symbol)
            await self.redis_client.setex(
                redis_key,
                self.direction_ttl,
                json.dumps(direction_data)
            )

            self.logger.info(f"📤 [{symbol}] Published direction: {direction.upper()} (TTL: {self.direction_ttl}s)")

        except Exception as e:
            self.logger.error(f"[{symbol}] Error publishing direction data: {e}")

    async def _analyze_symbol(self, symbol: str) -> None:
        """
        Analyze market structure for a single symbol.

        Args:
            symbol: Trading symbol to analyze
        """
        try:
            self.logger.debug(f"[{symbol}] Fetching {self.timeframe} candle data")

            # Fetch 30-minute candle data
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.candles_required * 2  # Fetch extra for analysis
            )

            if df is None or len(df) < self.candles_required:
                self.logger.warning(f"[{symbol}] No/insufficient candle data received")
                return

            # Analyze market structure
            direction = self._analyze_market_structure(df, symbol)

            # Publish direction data to Redis
            await self._publish_direction_data(symbol, direction, df)

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in symbol analysis: {e}")

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        self.logger.info(f"🔄 Starting direction analysis cycle for {len(self.symbols)} symbols")

        start_time = time.time()

        # Analyze all symbols concurrently
        tasks = [self._analyze_symbol(symbol) for symbol in self.symbols]
        await asyncio.gather(*tasks, return_exceptions=True)

        cycle_time = time.time() - start_time
        self.logger.info(f"✅ Direction analysis cycle completed in {cycle_time:.2f} seconds")
    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the direction service continuously.

        Args:
            interval_seconds: Seconds between analysis cycles (uses config if None)
        """
        # Use configured interval if none provided
        if interval_seconds is None:
            interval_seconds = self.analysis_interval_seconds

        # Ensure interval_seconds is a valid integer
        try:
            interval_seconds = int(interval_seconds) if interval_seconds is not None else 600
        except (ValueError, TypeError):
            interval_seconds = 600
            self.logger.warning("⚠️  Invalid interval value, using fallback: 600 seconds (10 minutes)")

        self.logger.info("🎯 Starting Direction Service (Service A) - Market Structure Analysis")
        self.logger.info(f"   Analysis interval: {interval_seconds} seconds ({interval_seconds//60} minutes)")
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()
                await asyncio.sleep(interval_seconds)

            except KeyboardInterrupt:
                self.logger.info("🛑 Direction Service stopped by user")
                break
            except Exception as e:
                self.logger.error(f"❌ Direction Service error: {e}")
                await asyncio.sleep(10)  # Brief pause before retry


async def main():
    """Main entry point for Service A."""
    try:
        service = DirectionService()
        await service.run_service()  # Use configured interval
    except Exception as e:
        print(f"Failed to start Direction Service: {e}")
        sys.exit(1)


if __name__ == "__main__":
    # Setup asyncio and run the service
    asyncio.run(main())