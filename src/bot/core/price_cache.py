"""
Price cache manager for storing real-time price data from websockets.
Reduces network usage by replacing REST API calls with cached websocket data.
"""

import time
import os
from datetime import datetime
from typing import Dict, Optional, Tuple, List, Any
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

        # Thread-safe storage for order book data
        # Format: {symbol: (order_book_data, timestamp)}
        # order_book_data: {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
        self._order_book_cache: Dict[
            str, Tuple[Dict[str, List[List[float]]], float]
        ] = {}

        # Thread-safe storage for trade data
        # Format: {symbol: [trade_data, trade_data, ...]}
        # trade_data: {'timestamp': int, 'price': float, 'quantity': float, 'is_buy': bool}
        self._trade_cache: Dict[str, List[Dict[str, Any]]] = {}

        self._lock = Lock()

        self.logger.info(f"PriceCache initialized with {cache_timeout}s timeout")

    def update_price(self, symbol: str, price: float) -> None:
        """
        Update price for a symbol and persist to CSV.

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

            # Persist price updates to CSV
            self._persist_price_to_csv(symbol, price, timestamp)

    def update_order_book(
        self, symbol: str, order_book: Dict[str, List[List[float]]]
    ) -> None:
        """
        Update order book data for a symbol and persist to CSV.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            order_book: Order book data {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
        """
        with self._lock:
            timestamp = time.time()
            self._order_book_cache[symbol] = (order_book, timestamp)

            # Persist order book updates to CSV
            self._persist_order_book_to_csv(symbol, order_book, timestamp)

            # Commented out to reduce log noise - order book updates happen frequently
            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(
            #         f"📊 Updated order book for {symbol}: "
            #         f"{len(order_book.get('bids', []))} bids, "
            #         f"{len(order_book.get('asks', []))} asks"
            #     )

    def _persist_price_to_csv(
        self, symbol: str, price: float, timestamp: float
    ) -> None:
        """
        Persist price update to CSV file with efficient updates.

        Args:
            symbol: Trading symbol
            price: Current price
            timestamp: Unix timestamp
        """
        try:
            import os

            csv_file = "logs/price_updates.csv"

            # Read existing CSV data into memory
            existing_data = {}
            if os.path.exists(csv_file):
                try:
                    with open(csv_file, "r", newline="", encoding="utf-8") as f:
                        lines = f.readlines()
                        for line in lines[1:]:  # Skip header
                            if line.strip():
                                parts = line.strip().split(",")
                                if len(parts) >= 3:
                                    existing_symbol = parts[1]
                                    existing_data[existing_symbol] = line.strip()
                except Exception as e:
                    self.logger.warning(f"Error reading existing CSV: {e}")

            # Update or add the symbol's data
            formatted_time = datetime.fromtimestamp(timestamp).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            new_line = f"{formatted_time},{symbol},{price:.6f}"

            existing_data[symbol] = new_line

            # Write all data back to CSV
            with open(csv_file, "w", newline="", encoding="utf-8") as f:
                # Write header
                f.write("time,symbol,price\n")

                # Write all symbol data (sorted for consistency)
                for sym in sorted(existing_data.keys()):
                    f.write(existing_data[sym] + "\n")

            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Persisted price update for {symbol} to CSV")

        except Exception as e:
            self.logger.error(f"Error persisting price to CSV for {symbol}: {e}")

    def _persist_order_book_to_csv(
        self, symbol: str, order_book: Dict[str, List[List[float]]], timestamp: float
    ) -> None:
        """
        Persist order book update to CSV file with efficient updates.

        Args:
            symbol: Trading symbol
            order_book: Order book data {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
            timestamp: Unix timestamp
        """
        try:
            import os

            csv_file = "logs/order_book_updates.csv"

            # Read existing CSV data into memory
            existing_data = {}
            if os.path.exists(csv_file):
                try:
                    with open(csv_file, "r", newline="", encoding="utf-8") as f:
                        lines = f.readlines()
                        for line in lines[1:]:  # Skip header
                            if line.strip():
                                parts = line.strip().split(
                                    ",", 4
                                )  # Split on first 4 commas only
                                if len(parts) >= 5:
                                    sym = parts[1]
                                    existing_data[sym] = line.strip()
                    # self.logger.debug(
                    #     f"📊 Loaded {len(existing_data)} existing order book entries from CSV"
                    # )
                except Exception as e:
                    self.logger.warning(f"Error reading existing order book CSV: {e}")
                    existing_data = {}

            # Format order book data as JSON strings
            bids_json = str(order_book.get("bids", [])).replace(
                ",", ";"
            )  # Replace commas to avoid CSV issues
            asks_json = str(order_book.get("asks", [])).replace(",", ";")

            # Create new CSV line
            formatted_time = datetime.fromtimestamp(timestamp).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            new_line = f"{formatted_time},{symbol},{len(order_book.get('bids', []))},{len(order_book.get('asks', []))},{bids_json},{asks_json}"

            # Update or add the symbol's data
            existing_data[symbol] = new_line

            # Write all data back to CSV
            with open(csv_file, "w", newline="", encoding="utf-8") as f:
                # Write header
                f.write("time,symbol,bid_count,ask_count,bids,asks\n")

                # Write all symbol data (sorted for consistency)
                for sym in sorted(existing_data.keys()):
                    f.write(existing_data[sym] + "\n")

            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"📊 Persisted order book update for {symbol} to CSV")

        except Exception as e:
            self.logger.error(f"Error persisting order book to CSV for {symbol}: {e}")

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

    def update_trade(self, symbol: str, trade_data: Dict[str, Any]) -> None:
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

            # Persist trade data to CSV
            self._persist_trade_to_csv(symbol, trade_data)

    def _persist_trade_to_csv(self, symbol: str, trade_data: Dict[str, Any]) -> None:
        """
        Persist trade data to CSV file (append mode for historical data).

        Args:
            symbol: Trading symbol
            trade_data: Trade data {'timestamp': int, 'price': float, 'quantity': float, 'symbol': str}
        """
        try:
            csv_file = "logs/trade_updates.csv"

            # Format trade data for CSV (convert milliseconds to seconds)
            timestamp_seconds = (
                trade_data["timestamp"] / 1000
                if trade_data["timestamp"] > 1e10
                else trade_data["timestamp"]
            )
            formatted_time = datetime.fromtimestamp(timestamp_seconds).strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            # Create CSV line
            csv_line = (
                f"{formatted_time},{symbol},{trade_data['price']:.6f},"
                f"{trade_data['quantity']:.6f},{trade_data['timestamp']}\n"
            )

            # Append to CSV file (create if doesn't exist)
            file_exists = os.path.exists(csv_file)
            with open(csv_file, "a", newline="", encoding="utf-8") as f:
                if not file_exists:
                    # Write header if file is new
                    f.write("time,symbol,price,quantity,timestamp\n")
                f.write(csv_line)

            # Commented out to reduce log noise - trade updates happen very frequently
            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Persisted trade for {symbol} to CSV")

        except Exception as e:
            self.logger.error(f"Error persisting trade to CSV for {symbol}: {e}")

    def get_recent_trades(self, symbol: str, limit: int = 50) -> List[Dict[str, Any]]:
        """
        Get recent trades for a symbol.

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
