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
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables from project root .env file
# When running from src/, project root is two levels up from the script
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

# Import after path setup
from bot.core.logger import setup_logger  # noqa: E402
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402

# Import core analysis modules (shared logic)
from bot.core.swing_analysis import (  # noqa: E402
    find_swing_points,
    analyze_market_structure,
    apply_bullish_criteria,
    apply_bearish_criteria,
)
from bot.core.redis_keys import get_direction_key  # noqa: E402


class DirectionService:
    """
    Service A: Market Direction Determination

    Analyzes 1-hour candles to determine market structure:
    - bullish: Higher highs and higher lows
    - bearish: Lower highs and lower lows
    - ranged: Mixed structure, no clear trend
    """

    def __init__(self, config_path: str = "../config.yaml"):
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
        # Get analysis timeframe from config (used for direction analysis)
        self.timeframe = redis_config.get("analysis_timeframe", "4h")

        # Direction determination parameters
        self.candles_required = self.config["redis"]["validation_candles"]
        self.logger.info(f"    Candles required: {self.candles_required}")
        self.structure_lookback = 20  # Candles to check for structure breaks

        # Swing Subsequence algorithm parameters for market direction
        self.swing_point_lookback = redis_config.get(
            "swing_point_lookback", 3
        )  # Candles to check on each side for swing detection
        self.min_swings_required = redis_config.get(
            "min_swings_required", 3
        )  # Min swing highs AND lows required for direction analysis
        self.subsequence_threshold_pct = redis_config.get(
            "subsequence_threshold_pct", 50.0
        )  # Min % of swings that must form increasing/decreasing subsequence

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
        return get_direction_key(symbol, self.key_prefix)

    async def _analyze_market_structure(self, df: pd.DataFrame, symbol: str) -> str:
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
            swing_highs, swing_lows = find_swing_points(df, lookback=self.swing_point_lookback)

            if len(swing_highs) < 2 or len(swing_lows) < 2:
                self.logger.debug(
                    f"[{symbol}] Insufficient swing points for structure analysis"
                )
                return "ranged"

            # Analyze market direction using direction-specific swing filtering
            direction, filtered_highs, filtered_lows = (
                self._analyze_market_direction_from_filtered_swings(df, symbol)
            )

            # Debug: Check variables immediately after analysis
            self.logger.debug(
                f"[{symbol}] Analysis complete: direction={direction}, highs={len(filtered_highs)}, lows={len(filtered_lows)}"
            )
            self.logger.debug(
                f"[{symbol}] filtered_highs type: {type(filtered_highs)}, content: {filtered_highs}"
            )
            self.logger.debug(
                f"[{symbol}] filtered_lows type: {type(filtered_lows)}, content: {filtered_lows}"
            )

            # Debug: Check variables before publishing
            self.logger.debug(
                f"[{symbol}] About to publish: direction={direction}, highs={len(filtered_highs)}, lows={len(filtered_lows)}"
            )
            if filtered_highs:
                self.logger.debug(f"[{symbol}] First high: {filtered_highs[0]}")
            if filtered_lows:
                self.logger.debug(f"[{symbol}] First low: {filtered_lows[0]}")

            # Publish direction data with filtered swings to Redis
            import time

            call_id = f"{symbol}_{int(time.time() * 1000)}"
            self.logger.debug(
                f"[{symbol}] Publishing filtered swings: {len(filtered_highs)} highs, {len(filtered_lows)} lows (call_id: {call_id})"
            )
            await self._publish_direction_data(
                symbol, direction, df, filtered_highs, filtered_lows, call_id
            )

            return direction

        except Exception as e:
            self.logger.error(f"[{symbol}] Error analyzing market structure: {e}")
            return "ranged"

    def _filter_swings_by_structure(
        self, df: pd.DataFrame, symbol: str, direction: str = "bullish"
    ) -> tuple:
        """Filter swings using direction-specific logic (uses core modules)."""
        swing_highs, swing_lows = find_swing_points(df, lookback=self.swing_point_lookback)

        if direction == "bullish":
            filtered_highs, filtered_lows = apply_bullish_criteria(
                df, swing_highs, swing_lows
            )
        elif direction == "bearish":
            filtered_highs, filtered_lows = apply_bearish_criteria(
                df, swing_highs, swing_lows
            )
        else:
            filtered_highs, filtered_lows = swing_highs, swing_lows

        self.logger.debug(
            f"[{symbol}] Filtered swings ({direction}): "
            f"{len(filtered_highs)} highs, {len(filtered_lows)} lows"
        )
        return filtered_highs, filtered_lows

    def _analyze_market_direction_from_filtered_swings(
        self, df: pd.DataFrame, symbol: str
    ) -> tuple:
        """
        Analyze market direction using Swing Subsequence algorithm.

        Algorithm:
        1. Detect raw swing highs and lows
        2. Find Longest Increasing Subsequence (LIS) and Longest Decreasing Subsequence (LDS)
        3. Calculate threshold based on % of total swings
        4. Determine direction:
           - BULLISH: LIS(highs) >= threshold AND LIS(lows) >= threshold (HH + HL)
           - BEARISH: LDS(highs) >= threshold AND LDS(lows) >= threshold (LH + LL)
           - RANGED: Otherwise
        """
        # Use core module for market structure analysis with Swing Subsequence algorithm
        result = analyze_market_structure(
            df,
            lookback=self.swing_point_lookback,
            subsequence_threshold_pct=self.subsequence_threshold_pct,
            min_swings_required=self.min_swings_required,
        )

        swing_highs = result["swing_highs"]
        swing_lows = result["swing_lows"]
        direction = result["direction"]
        reason = result.get("reason", "")

        # Log swing detection
        self.logger.info(
            f"[{symbol}] Swing counts - Total highs: {len(swing_highs)}, Total lows: {len(swing_lows)}"
        )

        # Log Swing Subsequence analysis
        self.logger.info(f"[{symbol}] SWING SUBSEQUENCE ANALYSIS:")
        self.logger.info(f"   LIS(highs): {result.get('lis_highs_length', 0)} (threshold: {result.get('highs_threshold', 0)})")
        self.logger.info(f"   LDS(highs): {result.get('lds_highs_length', 0)} (threshold: {result.get('highs_threshold', 0)})")
        self.logger.info(f"   LIS(lows): {result.get('lis_lows_length', 0)} (threshold: {result.get('lows_threshold', 0)})")
        self.logger.info(f"   LDS(lows): {result.get('lds_lows_length', 0)} (threshold: {result.get('lows_threshold', 0)})")
        self.logger.info(f"   Subsequence threshold: {self.subsequence_threshold_pct}%")
        
        # Log tiebreaker info if used
        if result.get("used_tiebreaker", False):
            self.logger.info(f"   🔄 TIEBREAKER USED: delta_highs={result.get('delta_highs', 0):+.6f}, delta_lows={result.get('delta_lows', 0):+.6f}")

        # Log classification and filter swings based on direction
        if direction == "bullish":
            self.logger.info(
                f"[{symbol}] MARKET CLASSIFICATION: BULLISH ✅ ({reason})"
            )
            # Filter swings using bullish criteria
            filtered_highs, filtered_lows = apply_bullish_criteria(
                df, swing_highs, swing_lows
            )
            self.logger.info(
                f"[{symbol}] Filtered swings (bullish): "
                f"{len(filtered_highs)} HH, {len(filtered_lows)} HL"
            )

        elif direction == "bearish":
            self.logger.info(
                f"[{symbol}] MARKET CLASSIFICATION: BEARISH ✅ ({reason})"
            )
            # Filter swings using bearish criteria
            filtered_highs, filtered_lows = apply_bearish_criteria(
                df, swing_highs, swing_lows
            )
            self.logger.info(
                f"[{symbol}] Filtered swings (bearish): "
                f"{len(filtered_highs)} LH, {len(filtered_lows)} LL"
            )

        else:  # ranged
            self.logger.info(
                f"[{symbol}] MARKET CLASSIFICATION: RANGED ⚠️ ({reason})"
            )
            # For ranged markets, use raw swings
            filtered_highs = swing_highs
            filtered_lows = swing_lows

        self.logger.debug(
            f"[{symbol}] Returning direction={direction}, "
            f"highs={len(filtered_highs)}, lows={len(filtered_lows)}"
        )
        return direction, filtered_highs, filtered_lows

    async def _publish_direction_data(
        self,
        symbol: str,
        direction: str,
        df: pd.DataFrame,
        filtered_highs: list,
        filtered_lows: list,
        call_id: str | None = None,
    ) -> None:
        """
        Publish direction data and filtered swings to Redis for Service B to consume.

        Args:
            symbol: Trading symbol
            direction: Market direction ("bullish", "bearish", "ranged")
            df: DataFrame with candle data
            filtered_highs: List of (index, price) tuples for valid swing highs
            filtered_lows: List of (index, price) tuples for valid swing lows
        """
        try:
            # Prepare direction data with filtered swings
            debug_msg = f"[{symbol}] Converting {len(filtered_highs)} highs and {len(filtered_lows)} lows to dict"
            if call_id:
                debug_msg += f" (call_id: {call_id})"
            self.logger.debug(debug_msg)

            # Convert tuples to dicts
            highs_dict = [
                {"index": idx, "price": float(price)} for idx, price in filtered_highs
            ]
            lows_dict = [
                {"index": idx, "price": float(price)} for idx, price in filtered_lows
            ]

            self.logger.debug(f"[{symbol}] Converted highs_dict: {highs_dict}")
            self.logger.debug(f"[{symbol}] Converted lows_dict: {lows_dict}")

            direction_data = {
                "symbol": symbol,
                "direction": direction,
                "timestamp": datetime.now().isoformat(),
                "timeframe": self.timeframe,
                "candles_analyzed": len(df),
                "filtered_highs": highs_dict,
                "filtered_lows": lows_dict,
                "last_candle": {
                    "timestamp": str(df.index[-1]),
                    "open": float(df.iloc[-1]["open"]),
                    "high": float(df.iloc[-1]["high"]),
                    "low": float(df.iloc[-1]["low"]),
                    "close": float(df.iloc[-1]["close"]),
                    "volume": float(df.iloc[-1]["volume"]),
                },
            }

            self.logger.info(
                f"[{symbol}] Direction data preparing is: {direction_data}"
            )

            debug_msg = f"[{symbol}] Direction data prepared: highs={len(direction_data['filtered_highs'])}, lows={len(direction_data['filtered_lows'])}"
            if call_id:
                debug_msg += f" (call_id: {call_id})"
            self.logger.debug(debug_msg)

            # Double-check before storing
            self.logger.debug(
                f"[{symbol}] Final check - direction_data highs: {len(direction_data['filtered_highs'])}, lows: {len(direction_data['filtered_lows'])}"
            )
            if direction_data["filtered_highs"]:
                self.logger.debug(
                    f"[{symbol}] Sample final high: {direction_data['filtered_highs'][0]}"
                )

            # Publish to Redis - only if we have better swing data than existing
            redis_key = self._get_redis_key(symbol)
            new_highs = len(direction_data["filtered_highs"])
            new_lows = len(direction_data["filtered_lows"])

            # Always update with latest direction data - no comparison logic
            should_update = True
            self.logger.debug(f"[{symbol}] Updating Redis with latest direction data")

            if should_update:
                json_data = json.dumps(direction_data)
                self.logger.debug(
                    f"[{symbol}] Storing JSON data: filtered_highs={new_highs}, json_length={len(json_data)}, call_id={call_id} and new lows={new_lows}"
                )
                await self.redis_client.setex(redis_key, self.direction_ttl, json_data)
            else:
                self.logger.debug(
                    f"[{symbol}] Skipping Redis update - existing data is better"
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
        self.logger.debug(f"[{symbol}] Analysis task started")
        try:
            self.logger.debug(f"[{symbol}] Fetching {self.timeframe} candle data")

            # Fetch candle data (configured number of candles)
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.candles_required,
            )

            if df is None or len(df) < self.candles_required:
                self.logger.warning(f"[{symbol}] No/insufficient candle data received")
                return

            # Analyze market structure (this already publishes to Redis)
            _ = await self._analyze_market_structure(df, symbol)

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in symbol analysis: {e}")

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        cycle_id = int(time.time())
        self.logger.info(
            f"🔄 Starting direction analysis cycle {cycle_id} for {len(self.symbols)} symbols"
        )

        start_time = time.time()

        # Analyze symbols in batches to avoid concurrency issues
        batch_size = 20
        exceptions = []

        for i in range(0, len(self.symbols), batch_size):
            batch = self.symbols[i : i + batch_size]
            self.logger.debug(
                f"Processing batch {i // batch_size + 1}: {len(batch)} symbols"
            )

            tasks = [self._analyze_symbol(symbol) for symbol in batch]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Collect exceptions
            batch_exceptions = [r for r in results if isinstance(r, Exception)]
            exceptions.extend(batch_exceptions)

            if batch_exceptions:
                self.logger.warning(
                    f"⚠️  {len(batch_exceptions)} exceptions in batch {i // batch_size + 1}"
                )

        if exceptions:
            self.logger.warning(
                f"⚠️  {len(exceptions)} total exceptions during analysis cycle"
            )

        cycle_time = time.time() - start_time
        self.logger.info(
            f"✅ Direction analysis cycle {cycle_id} completed in {cycle_time:.2f} seconds"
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
