import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import pandas as pd
import redis.asyncio as redis

from bot.exchange.coindcx_api import CoinDCXAPI


class ExecutionService:
    """
    Service C: Execution Service - Smart Money Concept

    Monitors symbols within POI zones from Service B and executes trades
    when reversal patterns form within 5-minute candles.

    Key Features:
    - Monitors symbols with active POI zones from Service B
    - Uses 5-minute candles for pattern detection
    - Places market orders with SL and TP when reversal patterns form
    - Runs every 1 minute for high-frequency execution
    """

    def __init__(self, config_path: str = "config.yaml"):
        self.config_path = config_path
        self.config = self._load_config()
        self.logger = self._setup_logger()

        # Redis configuration
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )
        self.key_prefix = redis_config.get("key_prefix", "smc")
        self.execution_ttl = 3600  # 1 hour TTL for execution data

        # Service configuration
        self.analysis_interval_seconds = 60  # Run every 1 minute

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", [])
        self.timeframe = "5m"  # 5-minute candles for execution
        self.candles_required = 10  # Last 10 candles for pattern analysis

        # Pattern detection parameters
        self.wick_ratio_threshold = 0.3  # Wick must be >30% of candle range
        self.respect_tolerance = 0.005  # 0.5% tolerance for wick respect
        self.close_above_threshold = 0.0015  # 0.15% above previous high
        self.pattern_tolerance = 0.002  # 0.2% tolerance for pattern formation

        # Risk management
        self.sl_multiplier = 1.0  # SL at candle low/high
        self.tp_multiplier = 2.0  # TP at 2x SL distance

        # API setup
        self._setup_api()

        self.logger.info("🚀 Execution Service (Service C) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.execution_ttl}s")
        self.logger.info(f"   Analysis interval: {self.analysis_interval_seconds}s")

    def _setup_logger(self) -> logging.Logger:
        """Setup logging for the execution service."""
        logger = logging.getLogger("service_c_execution")
        logger.setLevel(logging.DEBUG)

        # Create formatter
        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        return logger

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            import yaml
            with open(self.config_path, 'r') as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _setup_api(self) -> None:
        """Setup CoinDCX API with credentials from environment."""
        import os
        from dotenv import load_dotenv

        load_dotenv()  # Load environment variables

        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        # Debug: Log API key status (without revealing the actual keys)
        self.logger.debug(f"API Key loaded: {'Yes' if api_key else 'No'} ({len(api_key) if api_key else 0} chars)")
        self.logger.debug(f"API Secret loaded: {'Yes' if api_secret else 'No'} ({len(api_secret) if api_secret else 0} chars)")

        base_url = self.config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

    def _get_redis_key(self, symbol: str) -> str:
        """Generate Redis key for execution data."""
        return f"{self.key_prefix}:execution:{symbol}"

    def _get_liquidation_key(self, symbol: str) -> str:
        """Generate Redis key for liquidation zone data."""
        return f"{self.key_prefix}:liquidation:{symbol}"

    async def _get_active_symbols(self) -> List[str]:
        """
        Get symbols that currently have active POI zones from Service B.

        Returns:
            List of symbols with active liquidation zones
        """
        try:
            # Get all liquidation keys
            pattern = f"{self.key_prefix}:liquidation:*"
            keys = await self.redis_client.keys(pattern)

            active_symbols = []
            for key in keys:
                # Extract symbol from key
                symbol = key.replace(f"{self.key_prefix}:liquidation:", "")

                # Check if data exists and is valid
                data = await self.redis_client.get(key)
                if data:
                    try:
                        zone_data = json.loads(data)
                        # Check if current price is within POI zone
                        current_price = zone_data.get("last_price", 0)
                        poi_low = zone_data.get("low", 0)
                        poi_high = zone_data.get("high", 0)

                        if poi_low <= current_price <= poi_high:
                            active_symbols.append(symbol)
                            self.logger.debug(f"[{symbol}] Active POI zone: [{poi_low:.4f}, {poi_high:.4f}], Current: {current_price:.4f}")
                        else:
                            self.logger.debug(f"[{symbol}] Price {current_price:.4f} outside POI zone [{poi_low:.4f}, {poi_high:.4f}]")
                    except json.JSONDecodeError:
                        self.logger.warning(f"[{symbol}] Invalid liquidation data in Redis")

            self.logger.info(f"📊 Found {len(active_symbols)} symbols with active POI zones")
            return active_symbols

        except Exception as e:
            self.logger.error(f"Error getting active symbols: {e}")
            return []

    def _detect_reversal_pattern(self, df: pd.DataFrame, direction: str) -> Optional[Dict]:
        """
        Detect reversal pattern in 5-minute candles.

        Long Pattern:
        - Previous candle has high wick (>30% of range)
        - Current candle respects lower 50% of previous wick
        - Current candle closes above 0.15% of previous high

        Short Pattern:
        - Previous candle has low wick (>30% of range)
        - Current candle respects upper 50% of previous wick
        - Current candle closes below 0.15% of previous low

        Args:
            df: DataFrame with 5-minute candle data
            direction: "bullish" or "bearish" from Service A

        Returns:
            Dict with pattern details or None
        """
        if len(df) < 2:
            return None

        try:
            # Get last two candles
            prev_candle = df.iloc[-2]
            curr_candle = df.iloc[-1]

            # Debug: Log candle data
            self.logger.debug(f"Pattern check - Prev: O:{prev_candle['open']:.6f} H:{prev_candle['high']:.6f} L:{prev_candle['low']:.6f} C:{prev_candle['close']:.6f}")
            self.logger.debug(f"Pattern check - Curr: O:{curr_candle['open']:.6f} H:{curr_candle['high']:.6f} L:{curr_candle['low']:.6f} C:{curr_candle['close']:.6f}")

            if direction == "bullish":
                # LONG PATTERN: Look for bullish reversal in bearish direction
                # Previous candle should have high wick (bearish rejection)
                prev_range = prev_candle['high'] - prev_candle['low']
                if prev_range == 0:
                    return None

                prev_upper_wick = prev_candle['high'] - max(prev_candle['open'], prev_candle['close'])
                wick_ratio = prev_upper_wick / prev_range

                if wick_ratio < self.wick_ratio_threshold:
                    return None  # Not enough upper wick

                # Current candle should respect lower 50% of wick
                wick_50_level = prev_candle['high'] - (prev_upper_wick * 0.5)
                if curr_candle['low'] < (wick_50_level * (1 - self.respect_tolerance)):
                    return None  # Didn't respect wick

                # Current candle should close above threshold of previous high
                close_threshold = prev_candle['high'] * (1 + self.close_above_threshold)
                if curr_candle['close'] < close_threshold * (1 - self.pattern_tolerance):
                    return None  # Didn't close high enough

                # Pattern detected - LONG entry
                entry_price = curr_candle['close']
                sl_price = curr_candle['low']  # SL at current candle low (lower wick)
                sl_distance = entry_price - sl_price
                tp_price = entry_price + (sl_distance * 1.5)  # TP = 1.5x SL distance

                return {
                    "direction": "long",
                    "entry_price": entry_price,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "pattern_candle": {
                        "timestamp": str(curr_candle.name),
                        "open": float(curr_candle['open']),
                        "high": float(curr_candle['high']),
                        "low": float(curr_candle['low']),
                        "close": float(curr_candle['close']),
                        "volume": float(curr_candle['volume'])
                    }
                }

            elif direction == "bearish":
                # SHORT PATTERN: Look for bearish reversal in bullish direction
                # Previous candle should have low wick (bullish rejection)
                prev_range = prev_candle['high'] - prev_candle['low']
                if prev_range == 0:
                    return None

                prev_lower_wick = min(prev_candle['open'], prev_candle['close']) - prev_candle['low']
                wick_ratio = prev_lower_wick / prev_range

                if wick_ratio < self.wick_ratio_threshold:
                    return None  # Not enough lower wick

                # Current candle should respect upper 50% of wick
                wick_50_level = prev_candle['low'] + (prev_lower_wick * 0.5)
                if curr_candle['high'] > (wick_50_level * (1 + self.respect_tolerance)):
                    return None  # Didn't respect wick

                # Current candle should close below threshold of previous low
                close_threshold = prev_candle['low'] * (1 - self.close_above_threshold)
                if curr_candle['close'] > close_threshold * (1 + self.pattern_tolerance):
                    return None  # Didn't close low enough

                # Pattern detected - SHORT entry
                entry_price = curr_candle['close']
                sl_price = curr_candle['high']  # SL at current candle high (upper wick)
                sl_distance = sl_price - entry_price
                tp_price = entry_price - (sl_distance * 1.5)  # TP = 1.5x SL distance

                return {
                    "direction": "short",
                    "entry_price": entry_price,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "pattern_candle": {
                        "timestamp": str(curr_candle.name),
                        "open": float(curr_candle['open']),
                        "high": float(curr_candle['high']),
                        "low": float(curr_candle['low']),
                        "close": float(curr_candle['close']),
                        "volume": float(curr_candle['volume'])
                    }
                }

        except Exception as e:
            self.logger.debug(f"Error detecting reversal pattern: {e}")

        return None

    async def _execute_trade(self, symbol: str, trade_data: Dict) -> bool:
        """
        Execute market order with SL and TP.

        Args:
            symbol: Trading symbol
            trade_data: Trade details from pattern detection

        Returns:
            True if order executed successfully
        """
        try:
            direction = trade_data["direction"]
            entry_price = trade_data["entry_price"]
            sl_price = trade_data["sl_price"]
            tp_price = trade_data["tp_price"]

            self.logger.info(f"📈 [{symbol}] Executing {direction.upper()} trade")
            self.logger.info(f"   Entry: {entry_price:.4f}")
            self.logger.info(f"   SL: {sl_price:.4f}")
            self.logger.info(f"   TP: {tp_price:.4f}")

            # Calculate position size - fixed $10 per trade
            trade_value_usdt = 10.0  # Fixed $10 trade size as per config
            quantity = trade_value_usdt / entry_price  # Quantity needed for $10 value

            # Log the calculated quantity before rounding
            self.logger.debug(f"[{symbol}] Calculated quantity: {quantity:.6f} for ${trade_value_usdt:.2f} trade at {entry_price:.6f}")

            # Ensure minimum quantity to avoid rounding to zero
            if quantity < 0.001:
                quantity = 0.001  # Minimum quantity to avoid zero after rounding

            # Log the trade details before execution
            self.logger.info(f"🔄 Executing {direction.upper()} order for {symbol}: Qty={quantity:.6f}, Entry={entry_price:.6f}, SL={sl_price:.6f}, TP={tp_price:.6f}")
            

            # Get the latest price from the API for SL/TP precision calculations
            current_market_price = None
            try:
                ticker_data = await self.api.get_ticker(symbol)
                if ticker_data and "last_price" in ticker_data:
                    current_market_price = ticker_data["last_price"]
                    self.logger.debug(f"Using current market price {current_market_price:.6f} for {symbol} SL/TP precision")
                else:
                    self.logger.warning(f"Could not get current price for {symbol}")
            except Exception as e:
                self.logger.warning(f"Error getting current price for {symbol}: {e}")


            # Place market order
            order_result = await self.api.place_order(
                pair=symbol,
                price=current_market_price,  # Use current market price for SL/TP precision
                side="buy" if direction == "long" else "sell",
                order_type="MARKET",
                quantity=quantity,
                stop_loss=sl_price,
                take_profit=tp_price
            )

            if order_result:
                self.logger.info(f"✅ [{symbol}] Order executed successfully")

                # Store trade data in Redis
                execution_data = {
                    "symbol": symbol,
                    "direction": direction,
                    "entry_price": entry_price,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "quantity": quantity,
                    "timestamp": datetime.now().isoformat(),
                    "pattern_candle": trade_data["pattern_candle"],
                    "order_result": order_result
                }

                redis_key = self._get_redis_key(symbol)
                await self.redis_client.setex(
                    redis_key,
                    self.execution_ttl,
                    json.dumps(execution_data)
                )

                return True
            else:
                self.logger.error(f"❌ [{symbol}] Order execution failed")
                return False

        except Exception as e:
            self.logger.error(f"[{symbol}] Error executing trade: {e}")
            return False

    async def _analyze_symbol(self, symbol: str) -> None:
        """
        Analyze a single symbol for execution patterns.

        Args:
            symbol: Trading symbol to analyze
        """
        try:
            # Get direction from Service A via liquidation zone data
            liquidation_key = self._get_liquidation_key(symbol)
            zone_data = await self.redis_client.get(liquidation_key)

            if not zone_data:
                self.logger.debug(f"[{symbol}] No liquidation zone data found for key: {liquidation_key}")
                return

            self.logger.debug(f"[{symbol}] Retrieved zone data: {zone_data[:200]}...")

            try:
                zone_info = json.loads(zone_data)
                # Direction is nested: zone_info['direction']['direction']
                direction_data = zone_info.get("direction", {})
                if isinstance(direction_data, dict):
                    direction = direction_data.get("direction")
                else:
                    direction = direction_data

                if not direction or direction == "ranged":
                    self.logger.debug(f"[{symbol}] No clear direction ({direction})")
                    return

                # Extract POI zone coordinates
                liquidation_zone = zone_info.get("liquidation_zone", {})
                poi_low = liquidation_zone.get("low", 0)
                poi_high = liquidation_zone.get("high", 0)
                current_price = liquidation_zone.get("last_price", 0)

                # Debug: Log raw zone data
                self.logger.debug(f"[{symbol}] Raw liquidation_zone: {liquidation_zone}")
                self.logger.debug(f"[{symbol}] Active POI zone: [{poi_low:.4f}, {poi_high:.4f}], Current: {current_price:.4f}")

            except json.JSONDecodeError:
                self.logger.warning(f"[{symbol}] Invalid zone data format")
                return

            # Fetch 5-minute candle data
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.candles_required
            )

            if df is None or len(df) < self.candles_required:
                self.logger.debug(f"[{symbol}] Insufficient 5m candle data")
                return

            # Detect reversal pattern
            pattern = self._detect_reversal_pattern(df, direction)

            if pattern:
                self.logger.info(f"🎯 [{symbol}] Reversal pattern detected: {pattern['direction'].upper()}")

                # Execute trade
                success = await self._execute_trade(symbol, pattern)

                if success:
                    self.logger.info(f"💰 [{symbol}] Trade executed successfully")
                else:
                    self.logger.warning(f"⚠️ [{symbol}] Trade execution failed")
            else:
                self.logger.debug(f"[{symbol}] No reversal pattern detected")

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in execution analysis: {e}")

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all active symbols."""
        self.logger.info("🔄 Starting execution analysis cycle")

        start_time = asyncio.get_event_loop().time()

        try:
            # Get symbols with active POI zones
            active_symbols = await self._get_active_symbols()

            if not active_symbols:
                self.logger.info("ℹ️ No symbols with active POI zones")
                return

            # Analyze each active symbol concurrently
            tasks = [self._analyze_symbol(symbol) for symbol in active_symbols]
            await asyncio.gather(*tasks, return_exceptions=True)

        except Exception as e:
            self.logger.error(f"Error in execution cycle: {e}")

        cycle_time = asyncio.get_event_loop().time() - start_time
        self.logger.info(f"✅ Execution cycle completed in {cycle_time:.2f} seconds")

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the execution service continuously.

        Args:
            interval_seconds: Override default analysis interval
        """
        if interval_seconds:
            self.analysis_interval_seconds = interval_seconds

        self.logger.info("🎯 Starting Execution Service (Service C) - Pattern Execution")
        self.logger.info(f"   Analysis interval: {self.analysis_interval_seconds} seconds")
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()

                # Wait for next cycle
                await asyncio.sleep(self.analysis_interval_seconds)

            except Exception as e:
                self.logger.error(f"Error in execution service loop: {e}")
                await asyncio.sleep(60)  # Wait before retrying


async def main():
    """Main entry point for the execution service."""
    import argparse

    parser = argparse.ArgumentParser(description="Smart Money Concept - Execution Service")
    parser.add_argument("--config", default="config.yaml", help="Path to config file")
    parser.add_argument("--interval", type=int, default=60, help="Analysis interval in seconds")

    args = parser.parse_args()

    service = ExecutionService(config_path=args.config)
    await service.run_service(interval_seconds=args.interval)


if __name__ == "__main__":
    asyncio.run(main())