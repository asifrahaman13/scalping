"""
Price cache manager for storing real-time price data from websockets.
Reduces network usage by replacing REST API calls with cached websocket data.
Uses Redis for persistent storage instead of CSV files.
"""

import time
import asyncio
from datetime import datetime
from typing import Dict, Optional, Tuple, List, Any
from threading import Lock
import logging
import json

try:
    from redis.asyncio import Redis  # type: ignore

    redis_available = True
except ImportError:
    Redis = None  # type: ignore
    redis_available = False


class PriceCache:
    """
    Thread-safe cache for storing real-time price data from websockets.
    Uses Redis for persistent storage.
    """

    def __init__(
        self,
        cache_timeout: float = 30.0,
        redis_host: str = "localhost",
        redis_port: int = 6379,
        redis_db: int = 0,
        redis_password: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
    ):
        """
        Initialize price cache with Redis backend.

        Args:
            cache_timeout: How long to keep price data before considering it stale (seconds)
            redis_host: Redis server hostname
            redis_port: Redis server port
            redis_db: Redis database number
            redis_password: Redis password (optional)
            logger: Optional logger instance
        """
        if not redis_available or Redis is None:
            raise ImportError(
                "redis package is required. Install with: pip install redis"
            )

        self.cache_timeout = cache_timeout
        self.logger = logger or logging.getLogger(__name__)

        # Redis connection
        self.redis_client = Redis(
            host=redis_host,
            port=redis_port,
            db=redis_db,
            password=redis_password,
            decode_responses=True,
        )

        # Thread-safe storage for price data (memory cache)
        # Format: {symbol: (price, timestamp)}
        self._price_cache: Dict[str, Tuple[float, float]] = {}

        # Thread-safe storage for order book data (memory cache)
        # Format: {symbol: (order_book_data, timestamp)}
        # order_book_data: {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
        self._order_book_cache: Dict[
            str, Tuple[Dict[str, List[List[float]]], float]
        ] = {}

        # Thread-safe storage for trade data (memory cache)
        # Format: {symbol: [trade_data, trade_data, ...]}
        # trade_data: {'timestamp': int, 'price': float, 'quantity': float, 'is_buy': bool}
        self._trade_cache: Dict[str, List[Dict[str, Any]]] = {}

        self._lock = Lock()

        # Redis keys
        self._redis_keys = {
            "prices": "price_cache:prices",
            "order_books": "price_cache:order_books",
            "trades": "price_cache:trades",
        }

        self.logger.info(
            f"PriceCache initialized with {cache_timeout}s timeout and Redis backend"
        )

    async def update_price(self, symbol: str, price: float) -> None:
        """
        Update price for a symbol and persist to Redis.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            price: Current price
        """
        with self._lock:
            timestamp = time.time()
            self._price_cache[symbol] = (price, timestamp)

            # Commented out to reduce log noise - price updates happen very frequently
            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Updated price for {symbol}: {price:.6f}")

            # Persist price updates to Redis asynchronously
            asyncio.create_task(self._persist_price_to_redis(symbol, price, timestamp))

    async def update_order_book(
        self, symbol: str, order_book: Dict[str, List[List[float]]]
    ) -> None:
        """
        Update order book data for a symbol and persist to Redis.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            order_book: Order book data {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
        """
        with self._lock:
            timestamp = time.time()
            self._order_book_cache[symbol] = (order_book, timestamp)

            # Persist order book updates to Redis asynchronously
            asyncio.create_task(
                self._persist_order_book_to_redis(symbol, order_book, timestamp)
            )

            # Commented out to reduce log noise - order book updates happen frequently
            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(
            #         f"📊 Updated order book for {symbol}: "
            #         f"{len(order_book.get('bids', []))} bids, "
            #         f"{len(order_book.get('asks', []))} asks"
            #     )

    async def _persist_price_to_redis(
        self, symbol: str, price: float, timestamp: float
    ) -> None:
        """
        Persist price update to Redis with TTL (60 seconds for scalping).

        Args:
            symbol: Trading symbol
            price: Current price
            timestamp: Unix timestamp
        """
        try:
            # Prepare price data for Redis
            price_data = {
                "price": price,
                "timestamp": timestamp,
                "formatted_time": datetime.fromtimestamp(timestamp).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }

            # Store in Redis hash with TTL (60 seconds for scalping)
            await self.redis_client.hset(  # type: ignore
                self._redis_keys["prices"], symbol, json.dumps(price_data)
            )

            # Set TTL on the hash key (60 seconds for scalping)
            await self.redis_client.expire(self._redis_keys["prices"], 60)  # type: ignore

            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Persisted price update for {symbol} to Redis")

        except Exception as e:
            self.logger.error(f"Error persisting price to Redis for {symbol}: {e}")

    async def _persist_order_book_to_redis(
        self, symbol: str, order_book: Dict[str, List[List[float]]], timestamp: float
    ) -> None:
        """
        Persist order book update to Redis with TTL (60 seconds for scalping).

        Args:
            symbol: Trading symbol
            order_book: Order book data {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
            timestamp: Unix timestamp
        """
        try:
            # Prepare order book data for Redis
            order_book_data = {
                "order_book": order_book,
                "timestamp": timestamp,
                "formatted_time": datetime.fromtimestamp(timestamp).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                "bid_count": len(order_book.get("bids", [])),
                "ask_count": len(order_book.get("asks", [])),
            }

            # Store in Redis hash with TTL (60 seconds for scalping)
            await self.redis_client.hset(  # type: ignore
                self._redis_keys["order_books"], symbol, json.dumps(order_book_data)
            )

            # Set TTL on the hash key (60 seconds for scalping)
            await self.redis_client.expire(self._redis_keys["order_books"], 60)  # type: ignore

            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(
            #         f"📊 Persisted order book update for {symbol} to Redis: "
            #         f"{order_book_data['bid_count']} bids, {order_book_data['ask_count']} asks"
            #     )

        except Exception as e:
            self.logger.error(f"Error persisting order book to Redis for {symbol}: {e}")

    def get_price(self, symbol: str) -> Optional[float]:
        """
        Get current price for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Current price if available and not stale, None otherwise
        """
        with self._lock:
            if symbol not in self._price_cache:
                return None

            price, timestamp = self._price_cache[symbol]

            # Check if data is stale
            if time.time() - timestamp > self.cache_timeout:
                self.logger.debug(
                    f"Stale price data for {symbol}, age: {time.time() - timestamp:.1f}s"
                )
                # Remove stale data
                del self._price_cache[symbol]
                return None

            return price

    def get_price_with_timestamp(self, symbol: str) -> Optional[Tuple[float, float]]:
        """
        Get price and timestamp for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Tuple of (price, timestamp) if available and not stale, None otherwise
        """
        with self._lock:
            if symbol not in self._price_cache:
                return None

            price, timestamp = self._price_cache[symbol]

            # Check if data is stale
            if time.time() - timestamp > self.cache_timeout:
                self.logger.warning(
                    f"Stale price data for {symbol}, age: {time.time() - timestamp:.1f}s"
                )
                del self._price_cache[symbol]
                return None

            return price, timestamp

    def has_fresh_price(self, symbol: str) -> bool:
        """
        Check if we have fresh price data for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            True if fresh price data is available
        """
        with self._lock:
            if symbol not in self._price_cache:
                return False

            _, timestamp = self._price_cache[symbol]
            return time.time() - timestamp <= self.cache_timeout

    def get_all_prices(self) -> Dict[str, float]:
        """
        Get all fresh prices.

        Returns:
            Dictionary of symbol -> price for all fresh data
        """
        with self._lock:
            current_time = time.time()
            fresh_prices = {}

            # Clean up stale data while iterating
            stale_symbols = []
            for symbol, (price, timestamp) in self._price_cache.items():
                if current_time - timestamp <= self.cache_timeout:
                    fresh_prices[symbol] = price
                else:
                    stale_symbols.append(symbol)

            # Remove stale data
            for symbol in stale_symbols:
                del self._price_cache[symbol]

            if stale_symbols:
                self.logger.debug(
                    f"Cleaned up {len(stale_symbols)} stale price entries"
                )

            return fresh_prices

    def clear(self) -> None:
        """Clear all cached price data."""
        with self._lock:
            cleared_count = len(self._price_cache)
            self._price_cache.clear()
            self.logger.info(f"Cleared {cleared_count} price cache entries")

    def get_cache_stats(self) -> Dict:
        """
        Get cache statistics.

        Returns:
            Dictionary with cache statistics
        """
        with self._lock:
            current_time = time.time()
            fresh_count = 0
            stale_count = 0

            for _, (_, timestamp) in self._price_cache.items():
                if current_time - timestamp <= self.cache_timeout:
                    fresh_count += 1
                else:
                    stale_count += 1

            return {
                "total_entries": len(self._price_cache),
                "fresh_entries": fresh_count,
                "stale_entries": stale_count,
                "cache_timeout": self.cache_timeout,
            }

    def get_order_book(self, symbol: str) -> Optional[Dict[str, List[List[float]]]]:
        """
        Get cached order book data for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Order book data if available and fresh, otherwise None
        """
        with self._lock:
            if symbol not in self._order_book_cache:
                return None

            order_book, timestamp = self._order_book_cache[symbol]

            # Check if data is still fresh
            if time.time() - timestamp > self.cache_timeout:
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug(
                        f"📊 Stale order book data for {symbol} - removing"
                    )
                del self._order_book_cache[symbol]
                return None

            return order_book

    def get_order_book_stats(self) -> Dict[str, Any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Get statistics about cached order book data.

        Returns:
            Dict with cache statistics
        """
        with self._lock:
            current_time = time.time()
            total_symbols = len(self._order_book_cache)
            fresh_symbols = 0
            stale_symbols = 0

            for symbol, (_, timestamp) in self._order_book_cache.items():
                if current_time - timestamp <= self.cache_timeout:
                    fresh_symbols += 1
                else:
                    stale_symbols += 1

            fresh_percentage = (
                (fresh_symbols / total_symbols * 100) if total_symbols > 0 else 0
            )

        return {
            "total_symbols": total_symbols,
            "fresh_symbols": fresh_symbols,
            "stale_symbols": stale_symbols,
            "fresh_percentage": fresh_percentage,
        }

    async def update_trade(self, symbol: str, trade_data: Dict[str, Any]) -> None:
        """
        Update trade data for a symbol.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            trade_data: Trade data {'timestamp': int, 'price': float, 'quantity': float, 'is_buy': bool}
        """
        with self._lock:
            if symbol not in self._trade_cache:
                self._trade_cache[symbol] = []

            # Add new trade to the list
            self._trade_cache[symbol].append(trade_data)

            # Keep only last 100 trades per symbol to prevent memory issues
            if len(self._trade_cache[symbol]) > 100:
                self._trade_cache[symbol] = self._trade_cache[symbol][-100:]

            # Commented out to reduce log noise - trade updates happen frequently
            # self.logger.debug(f"📈 Trade update for {symbol}: {trade_data}")

            # Persist trade data to Redis asynchronously
            asyncio.create_task(self._persist_trade_to_redis(symbol, trade_data))

    async def _persist_trade_to_redis(
        self, symbol: str, trade_data: Dict[str, Any]
    ) -> None:
        """
        Persist trade data to Redis list (maintains chronological order) with TTL (60 seconds for scalping).

        Args:
            symbol: Trading symbol
            trade_data: Trade data {'timestamp': int, 'price': float, 'quantity': float, 'symbol': str}
        """
        try:
            # Format trade data for Redis
            timestamp_seconds = (
                trade_data["timestamp"] / 1000
                if trade_data["timestamp"] > 1e10
                else trade_data["timestamp"]
            )

            formatted_trade = {
                "timestamp": trade_data["timestamp"],
                "price": trade_data["price"],
                "quantity": trade_data["quantity"],
                "symbol": symbol,
                "formatted_time": datetime.fromtimestamp(timestamp_seconds).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }

            # Add to Redis list (left push to maintain chronological order)
            trade_key = f"{self._redis_keys['trades']}:{symbol}"
            await self.redis_client.lpush(trade_key, json.dumps(formatted_trade))  # type: ignore

            # Trim list to keep only last 1000 trades per symbol
            await self.redis_client.ltrim(trade_key, 0, 999)  # type: ignore

            # Set TTL on the list key (60 seconds for scalping)
            await self.redis_client.expire(trade_key, 60)  # type: ignore

            # Commented out to reduce log noise - trade updates happen very frequently
            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Persisted trade for {symbol} to Redis")

        except Exception as e:
            self.logger.error(f"Error persisting trade to Redis for {symbol}: {e}")

    def get_recent_trades(self, symbol: str, limit: int = 50) -> List[Dict[str, Any]]:
        """
        Get recent trades for a symbol from memory cache.

        Args:
            symbol: Trading symbol
            limit: Maximum number of recent trades to return

        Returns:
            List of recent trade data
        """
        with self._lock:
            if symbol in self._trade_cache:
                return self._trade_cache[symbol][-limit:]
            return []

    async def get_recent_trades_from_redis(
        self, symbol: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """
        Get recent trades for a symbol from Redis.

        Args:
            symbol: Trading symbol
            limit: Maximum number of recent trades to return

        Returns:
            List of recent trade data from Redis
        """
        try:
            trade_key = f"{self._redis_keys['trades']}:{symbol}"
            # Get trades from Redis list (most recent first due to LPUSH)
            raw_trades = await self.redis_client.lrange(trade_key, 0, limit - 1)  # type: ignore

            trades = []
            for raw_trade in raw_trades:
                try:
                    trade_data = json.loads(raw_trade)
                    trades.append(trade_data)
                except json.JSONDecodeError:
                    continue

            return trades[::-1]  # Reverse to get chronological order (oldest first)

        except Exception as e:
            self.logger.error(f"Error retrieving trades from Redis for {symbol}: {e}")
            return []

    async def load_cached_data_from_redis(self) -> None:
        """
        Load cached data from Redis into memory on startup.
        """
        try:
            # Load price data
            price_data = await self.redis_client.hgetall(self._redis_keys["prices"])  # type: ignore
            for symbol, raw_data in price_data.items():
                try:
                    data = json.loads(raw_data)
                    price = data["price"]
                    timestamp = data["timestamp"]

                    # Only load if data is not stale
                    if time.time() - timestamp <= self.cache_timeout:
                        self._price_cache[symbol] = (price, timestamp)
                except (json.JSONDecodeError, KeyError):
                    continue

            # Load order book data
            order_book_data = await self.redis_client.hgetall(
                self._redis_keys["order_books"]
            )  # type: ignore
            for symbol, raw_data in order_book_data.items():
                try:
                    data = json.loads(raw_data)
                    order_book = data["order_book"]
                    timestamp = data["timestamp"]

                    # Only load if data is not stale
                    if time.time() - timestamp <= self.cache_timeout:
                        self._order_book_cache[symbol] = (order_book, timestamp)
                except (json.JSONDecodeError, KeyError):
                    continue

            # Load trade data
            # Note: We only load recent trades to avoid memory issues
            for symbol in await self.redis_client.keys(
                f"{self._redis_keys['trades']}:*"
            ):  # type: ignore
                symbol_name = symbol.split(":")[-1]  # Extract symbol from key
                trades = await self.get_recent_trades_from_redis(symbol_name, limit=100)
                if trades:
                    self._trade_cache[symbol_name] = trades

            self.logger.info(
                f"Loaded cached data from Redis: {len(self._price_cache)} prices, "
                f"{len(self._order_book_cache)} order books, {len(self._trade_cache)} trade symbols"
            )

        except Exception as e:
            self.logger.error(f"Error loading cached data from Redis: {e}")

    async def clear_redis_cache(self) -> None:
        """
        Clear all cached data from Redis.
        """
        try:
            # Get all keys related to price cache
            keys_to_delete = [
                self._redis_keys["prices"],
                self._redis_keys["order_books"],
            ]

            # Add trade keys
            trade_keys = await self.redis_client.keys(f"{self._redis_keys['trades']}:*")
            keys_to_delete.extend(trade_keys)

            if keys_to_delete:
                await self.redis_client.delete(*keys_to_delete)  # type: ignore

            self.logger.info(f"Cleared {len(keys_to_delete)} Redis cache keys")

        except Exception as e:
            self.logger.error(f"Error clearing Redis cache: {e}")

    async def get_redis_stats(self) -> Dict[str, Any]:
        """
        Get Redis cache statistics.

        Returns:
            Dictionary with Redis cache statistics
        """
        try:
            stats = {}

            # Price data stats
            price_count = await self.redis_client.hlen(self._redis_keys["prices"])  # type: ignore
            stats["redis_prices"] = price_count

            # Order book stats
            order_book_count = await self.redis_client.hlen(
                self._redis_keys["order_books"]
            )  # type: ignore
            stats["redis_order_books"] = order_book_count

            # Trade stats
            trade_keys = await self.redis_client.keys(f"{self._redis_keys['trades']}:*")  # type: ignore
            stats["redis_trade_symbols"] = len(trade_keys)

            # Total trade count
            total_trades = 0
            for key in trade_keys:
                trade_count = await self.redis_client.llen(key)  # type: ignore
                total_trades += trade_count
            stats["redis_total_trades"] = total_trades

            return stats

        except Exception as e:
            self.logger.error(f"Error getting Redis stats: {e}")
            return {}

    async def verify_order_book_in_redis(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Verify if order book data exists in Redis for a symbol.

        Args:
            symbol: Trading symbol to check

        Returns:
            Order book data from Redis if available, None otherwise
        """
        try:
            raw_data = await self.redis_client.hget(
                self._redis_keys["order_books"], symbol
            )  # type: ignore

            if not raw_data:
                return None

            data = json.loads(raw_data)
            age_seconds = time.time() - data["timestamp"]

            return {
                "symbol": symbol,
                "exists": True,
                "age_seconds": age_seconds,
                "fresh": age_seconds <= self.cache_timeout,
                "bid_count": data.get("bid_count", 0),
                "ask_count": data.get("ask_count", 0),
                "timestamp": data.get("timestamp"),
                "formatted_time": data.get("formatted_time"),
            }

        except Exception as e:
            self.logger.error(f"Error verifying order book in Redis for {symbol}: {e}")
            return None


# Global price cache instance
_price_cache_instance: Optional[PriceCache] = None
_price_cache_timeout: float = 30.0  # Default timeout
_price_cache_redis_config: Dict[str, Any] = {
    "redis_host": "localhost",
    "redis_port": 6379,
    "redis_db": 0,
    "redis_password": None,
}


def get_price_cache(
    cache_timeout: Optional[float] = None, **redis_config
) -> PriceCache:
    """
    Get the global price cache instance with Redis support.

    Args:
        cache_timeout: Optional cache timeout in seconds
        **redis_config: Redis configuration (redis_host, redis_port, redis_db, redis_password)

    Returns:
        PriceCache instance
    """
    global _price_cache_instance, _price_cache_timeout, _price_cache_redis_config

    # Update Redis config if provided
    if redis_config:
        _price_cache_redis_config.update(redis_config)

    # If timeout is provided and different from current, recreate cache
    if cache_timeout is not None and cache_timeout != _price_cache_timeout:
        _price_cache_timeout = cache_timeout
        _price_cache_instance = PriceCache(
            cache_timeout=cache_timeout, **_price_cache_redis_config
        )
    elif _price_cache_instance is None:
        _price_cache_instance = PriceCache(
            cache_timeout=_price_cache_timeout, **_price_cache_redis_config
        )

    return _price_cache_instance


def set_price_cache(cache: PriceCache) -> None:
    """Set the global price cache instance."""
    global _price_cache_instance
    _price_cache_instance = cache


async def initialize_price_cache_from_redis(
    cache_timeout: Optional[float] = None, **redis_config
) -> PriceCache:
    """
    Initialize price cache and load data from Redis.

    Args:
        cache_timeout: Optional cache timeout in seconds
        **redis_config: Redis configuration

    Returns:
        Initialized PriceCache instance with data loaded from Redis
    """
    cache = get_price_cache(cache_timeout=cache_timeout, **redis_config)

    # Load cached data from Redis
    await cache.load_cached_data_from_redis()

    return cache
