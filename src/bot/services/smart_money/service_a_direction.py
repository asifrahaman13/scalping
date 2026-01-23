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
        self.direction_ttl = redis_config.get("direction_ttl", 300)  # 5 minutes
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

            # Get the most recent swing points
            recent_swing_highs = (
                swing_highs[-3:] if len(swing_highs) >= 3 else swing_highs
            )
            recent_swing_lows = swing_lows[-3:] if len(swing_lows) >= 3 else swing_lows

            # Check for bullish market structure (breaking above previous swing high)
            # Bullish: Higher highs and higher lows
            current_price = df.iloc[-1]["close"]
            most_recent_swing_high = recent_swing_highs[-1][1]
            most_recent_swing_low = recent_swing_lows[-1][1]

            # Check for consistent trend in recent swing sequence (need at least 3 for proper structure)
            higher_highs = False
            higher_lows = False
            lower_highs = False
            lower_lows = False

            if len(recent_swing_highs) >= 3:
                recent_highs = [price for _, price in recent_swing_highs[-3:]]
                # Higher highs: each recent swing high higher than previous in sequence
                higher_highs = recent_highs[2] > recent_highs[1] > recent_highs[0]

            if len(recent_swing_lows) >= 3:
                recent_lows = [price for _, price in recent_swing_lows[-3:]]
                # Higher lows: each recent swing low higher than previous in sequence
                higher_lows = recent_lows[2] > recent_lows[1] > recent_lows[0]

            if len(recent_swing_highs) >= 3:
                recent_highs = [price for _, price in recent_swing_highs[-3:]]
                # Lower highs: each recent swing high lower than previous in sequence
                lower_highs = recent_highs[2] < recent_highs[1] < recent_highs[0]

            if len(recent_swing_lows) >= 3:
                recent_lows = [price for _, price in recent_swing_lows[-3:]]
                # Lower lows: each recent swing low lower than previous in sequence
                lower_lows = recent_lows[2] < recent_lows[1] < recent_lows[0]

            # Additional check: current price relative to recent swing levels
            bullish_break = current_price > most_recent_swing_high
            bearish_break = current_price < most_recent_swing_low

            # Determine direction based on MARKET STRUCTURE (SMC principle)
            # Structure takes precedence over individual breaks
            if higher_highs and higher_lows:
                # Clear bullish structure (higher highs + higher lows)
                self.logger.debug(
                    f"[{symbol}] Bullish structure detected (higher highs + higher lows)"
                )
                return "bullish"
            elif lower_highs and lower_lows:
                # Clear bearish structure (lower highs + lower lows)
                self.logger.debug(
                    f"[{symbol}] Bearish structure detected (lower highs + lower lows)"
                )
                return "bearish"
            else:
                # No clear structure - check for potential break-based direction
                if bullish_break:
                    self.logger.debug(
                        f"[{symbol}] Potential bullish (price broke above swing high {most_recent_swing_high:.4f})"
                    )
                    return "bullish"
                elif bearish_break:
                    self.logger.debug(
                        f"[{symbol}] Potential bearish (price broke below swing low {most_recent_swing_low:.4f})"
                    )
                    return "bearish"
                else:
                    self.logger.debug(
                        f"[{symbol}] Ranged structure detected (no clear trend or break)"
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
