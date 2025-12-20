"""
Price cache manager for storing real-time price data from websockets.
Reduces network usage by replacing REST API calls with cached websocket data.
"""

import time
from typing import Dict, Optional, Tuple
from threading import Lock
import logging


class PriceCache:
    """
    Thread-safe cache for storing real-time price data from websockets.
    """

    def __init__(
        self, cache_timeout: float = 30.0, logger: Optional[logging.Logger] = None
    ):
        """
        Initialize price cache.

        Args:
            cache_timeout: How long to keep price data before considering it stale (seconds)
            logger: Optional logger instance
        """
        self.cache_timeout = cache_timeout
        self.logger = logger or logging.getLogger(__name__)

        # Thread-safe storage for price data
        # Format: {symbol: (price, timestamp)}
        self._price_cache: Dict[str, Tuple[float, float]] = {}
        self._lock = Lock()

        self.logger.info(f"PriceCache initialized with {cache_timeout}s timeout")

    def update_price(self, symbol: str, price: float) -> None:
        """
        Update price for a symbol.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            price: Current price
        """
        with self._lock:
            timestamp = time.time()
            self._price_cache[symbol] = (price, timestamp)

            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(f"Updated price for {symbol}: {price:.6f}")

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
                self.logger.warning(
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


# Global price cache instance
_price_cache_instance: Optional[PriceCache] = None
_price_cache_timeout: float = 30.0  # Default timeout


def get_price_cache(cache_timeout: Optional[float] = None) -> PriceCache:
    """Get the global price cache instance."""
    global _price_cache_instance, _price_cache_timeout

    # If timeout is provided and different from current, recreate cache
    if cache_timeout is not None and cache_timeout != _price_cache_timeout:
        _price_cache_timeout = cache_timeout
        _price_cache_instance = PriceCache(cache_timeout=cache_timeout)
    elif _price_cache_instance is None:
        _price_cache_instance = PriceCache(cache_timeout=_price_cache_timeout)

    return _price_cache_instance


def set_price_cache(cache: PriceCache) -> None:
    """Set the global price cache instance."""
    global _price_cache_instance
    _price_cache_instance = cache
