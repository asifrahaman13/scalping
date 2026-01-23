"""
Service A: Direction Determination Service
Smart Money Concept - Step 1

Analyzes 1-hour candles to determine market structure direction.
Returns: bullish, bearish, or ranged

This service continuously monitors market structure and publishes direction
data to Redis for Service B to consume.
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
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

    Analyzes 1-hour candles to determine market structure:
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
            decode_responses=True,
        )

        # Service configuration
        self.key_prefix = redis_config.get("key_prefix", "smc")
        self.direction_ttl = redis_config.get("direction_ttl", 1200)  # 20 minutes
        self.analysis_interval_seconds = redis_config.get(
            "analysis_interval_seconds", 600
        )  # 10 minutes

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", ["BTCUSDT"])
        self.timeframe = "30m"  # 30-minute candles for market structure

        # Direction determination parameters
        self.candles_required = (
            250  # Minimum candles needed for analysis (need enough for swing detection)
        )
        self.structure_lookback = 20  # Candles to check for structure breaks

        # API setup (for data fetching)
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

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

        self.logger.info("🚀 Direction Service (Service A) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.direction_ttl}s")
        self.logger.info(
            f"   Analysis interval: {self.analysis_interval_seconds}s ({self.analysis_interval_seconds // 60}min)"
        )

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _get_redis_key(self, symbol: str) -> str:
        """Generate Redis key for direction data."""
        return f"{self.key_prefix}:direction:{symbol}"

    def _find_swing_points(self, df: pd.DataFrame, lookback: int = 3) -> tuple:
        """Find swing highs and swing lows in the dataframe for market structure analysis."""
        swing_highs = []
        swing_lows = []

        # Need at least lookback*2 + 1 candles for swing detection
        if len(df) < lookback * 2 + 1:
            return swing_highs, swing_lows

        for i in range(lookback, len(df) - lookback):
            # Check for swing high (higher than candles on both sides)
            is_swing_high = True
            for j in range(-lookback, lookback + 1):
                if j != 0 and df.iloc[i]["high"] < df.iloc[i + j]["high"]:
                    is_swing_high = False
                    break
            if is_swing_high:
                swing_highs.append((i, df.iloc[i]["high"]))

            # Check for swing low (lower than candles on both sides)
            is_swing_low = True
            for j in range(-lookback, lookback + 1):
                if j != 0 and df.iloc[i]["low"] > df.iloc[i + j]["low"]:
                    is_swing_low = False
                    break
            if is_swing_low:
                swing_lows.append((i, df.iloc[i]["low"]))

        return swing_highs, swing_lows

    def _analyze_market_structure(self, df: pd.DataFrame, symbol: str) -> str:
        """
        Analyze market structure from 1-hour candles using swing point analysis.

        Logic:
        - Find swing highs and swing lows across 150 candles
        - Check for structure breaks (price above/below swing levels)
        - Bullish: Price breaks above recent swing high
        - Bearish: Price breaks below swing low OR shows lower highs + lower lows
        - Ranged: No clear structure break or trend

        Args:
            df: DataFrame with OHLCV data (1h candles)
            symbol: Trading symbol

        Returns:
            "bullish", "bearish", or "ranged"
        """
        if len(df) < self.candles_required:
            self.logger.warning(
                f"[{symbol}] Insufficient data: {len(df)} < {self.candles_required}"
            )
            return "ranged"

        try:
            # Find swing highs and swing lows for proper market structure analysis
            swing_highs, swing_lows = self._find_swing_points(df)

            if len(swing_highs) < 2 or len(swing_lows) < 2:
                self.logger.debug(
                    f"[{symbol}] Insufficient swing points for structure analysis"
                )
                return "ranged"

            # Step 1: Find swing points (same as liquidation service)
            swing_highs, swing_lows = self._find_swing_points(df)

            # Step 2: Check both bullish and bearish structure patterns
            # Bullish pattern: Higher highs + Unbroken lows
            bullish_highs = []
            bullish_lows = []

            # Bearish pattern: Unbroken highs + Lower lows
            bearish_highs = []
            bearish_lows = []

            # Check bullish pattern
            for idx, low_price in swing_lows:
                # Unbroken lows for bullish
                unbroken = True
                for check_idx in range(idx + 1, len(df)):
                    if df.iloc[check_idx]["close"] < low_price:
                        unbroken = False
                        break
                if unbroken:
                    bullish_lows.append((idx, low_price))

            for i, (idx, high_price) in enumerate(swing_highs):
                # Higher highs for bullish
                if not bullish_highs or high_price > bullish_highs[-1][1]:
                    bullish_highs.append((idx, high_price))

            # Check bearish pattern
            for idx, high_price in swing_highs:
                # Unbroken highs for bearish
                unbroken = True
                for check_idx in range(idx + 1, len(df)):
                    if df.iloc[check_idx]["close"] > high_price:
                        unbroken = False
                        break
                if unbroken:
                    bearish_highs.append((idx, high_price))

            for i, (idx, low_price) in enumerate(swing_lows):
                # Lower lows for bearish
                if not bearish_lows or low_price < bearish_lows[-1][1]:
                    bearish_lows.append((idx, low_price))

            # Count valid levels for each pattern
            bullish_score = len(bullish_highs) + len(bullish_lows)
            bearish_score = len(bearish_highs) + len(bearish_lows)

            self.logger.debug(
                f"[{symbol}] Pattern scores: bullish={bullish_score}, bearish={bearish_score}"
            )

            # Determine direction based on which pattern has more valid levels
            if bullish_score > bearish_score and bullish_score >= 3:
                valid_highs = bullish_highs
                valid_lows = bullish_lows
                direction = "bullish"
                self.logger.debug(
                    f"[{symbol}] Bullish structure detected (score: {bullish_score} vs {bearish_score})"
                )
            elif bearish_score > bullish_score and bearish_score >= 3:
                valid_highs = bearish_highs
                valid_lows = bearish_lows
                direction = "bearish"
                self.logger.debug(
                    f"[{symbol}] Bearish structure detected (score: {bearish_score} vs {bullish_score})"
                )
            else:
                valid_highs = []
                valid_lows = []
                direction = "ranged"
                self.logger.debug(
                    f"[{symbol}] Ranged structure detected (scores: {bullish_score} vs {bearish_score})"
                )

            # Count valid points
            num_valid_highs = len(valid_highs)
            num_valid_lows = len(valid_lows)

            self.logger.debug(
                f"[{symbol}] Structure analysis: {num_valid_highs} valid highs, {num_valid_lows} valid lows"
            )

            # Determine market structure based on valid swing point counts
            if num_valid_lows > num_valid_highs and num_valid_lows >= 2:
                # More valid lows than highs = bullish structure
                self.logger.debug(
                    f"[{symbol}] Bullish structure detected (more unbroken lows: {num_valid_lows} vs {num_valid_highs})"
                )
                return "bullish"
            elif num_valid_highs > num_valid_lows and num_valid_highs >= 2:
                # More valid highs than lows = bearish structure
                self.logger.debug(
                    f"[{symbol}] Bearish structure detected (more unbroken highs: {num_valid_highs} vs {num_valid_lows})"
                )
                return "bearish"
            else:
                # Equal counts or insufficient data = ranged
                self.logger.debug(
                    f"[{symbol}] Ranged structure detected (balanced or insufficient valid swings)"
                )
                return "ranged"

        except Exception as e:
            self.logger.error(f"[{symbol}] Error analyzing market structure: {e}")
            return "ranged"

    async def _publish_direction_data(
        self, symbol: str, direction: str, df: pd.DataFrame
    ) -> None:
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
                    "open": float(df.iloc[-1]["open"]),
                    "high": float(df.iloc[-1]["high"]),
                    "low": float(df.iloc[-1]["low"]),
                    "close": float(df.iloc[-1]["close"]),
                    "volume": float(df.iloc[-1]["volume"]),
                },
            }

            # Publish to Redis
            redis_key = self._get_redis_key(symbol)
            await self.redis_client.setex(
                redis_key, self.direction_ttl, json.dumps(direction_data)
            )

            self.logger.info(
                f"📤 [{symbol}] Published direction: {direction.upper()} (TTL: {self.direction_ttl}s)"
            )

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

            # Fetch 1-hour candle data
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.candles_required * 2,  # Fetch extra for analysis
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
        self.logger.info(
            f"🔄 Starting direction analysis cycle for {len(self.symbols)} symbols"
        )

        start_time = time.time()

        # Analyze all symbols concurrently
        tasks = [self._analyze_symbol(symbol) for symbol in self.symbols]
        await asyncio.gather(*tasks, return_exceptions=True)

        cycle_time = time.time() - start_time
        self.logger.info(
            f"✅ Direction analysis cycle completed in {cycle_time:.2f} seconds"
        )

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
            interval_seconds = (
                int(interval_seconds) if interval_seconds is not None else 600
            )
        except (ValueError, TypeError):
            interval_seconds = 600
            self.logger.warning(
                "⚠️  Invalid interval value, using fallback: 600 seconds (10 minutes)"
            )

        self.logger.info(
            "🎯 Starting Direction Service (Service A) - Market Structure Analysis"
        )
        self.logger.info(
            f"   Analysis interval: {interval_seconds} seconds ({interval_seconds // 60} minutes)"
        )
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
