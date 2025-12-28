import logging
import numpy as np
import pandas as pd
from typing import Dict, List, Optional, Tuple


class VolumeProfile:
    """
    Lightweight volume profile calculator for intraday scalping.

    - Uses a rolling window of recent candles (default: 240 bars).
    - Builds a volume histogram over price to extract POC, value area, LVNs.
    - Designed to be fast and dependency-free.
    """

    def __init__(
        self,
        window: int = 240,
        bins: int = 24,
        value_area_ratio: float = 0.7,
        lvn_threshold_ratio: float = 0.45,
        logger: Optional[logging.Logger] = None,
    ):
        """
        Args:
            window: number of most-recent candles to include.
            bins: number of price bins for the profile.
            value_area_ratio: fraction of total volume for value area (typically 0.7).
            lvn_threshold_ratio: LVN cutoff relative to median bin volume.
            logger: optional logger for debug/info logs.
        """
        self.window = window
        self.bins = bins
        self.value_area_ratio = value_area_ratio
        self.lvn_threshold_ratio = lvn_threshold_ratio
        self.logger = logger or logging.getLogger(__name__)

    def _build_profile(
        self, prices: np.ndarray, volumes: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Return histogram (volumes per bin) and bin edges."""
        price_min, price_max = prices.min(), prices.max()
        # Avoid degenerate range
        if price_max == price_min:
            price_max = price_min * 1.0001
        hist, edges = np.histogram(
            prices, bins=self.bins, range=(price_min, price_max), weights=volumes
        )
        return hist, edges

    def _value_area(self, hist: np.ndarray, edges: np.ndarray) -> Tuple[float, float]:
        """Compute value area high/low around POC containing target volume."""
        total_vol = hist.sum()
        if total_vol == 0:
            return float(edges[0]), float(edges[-1])

        poc_idx = int(np.argmax(hist))

        cum_vol = hist[poc_idx]
        left = right = poc_idx

        # Expand around POC until reaching desired value area ratio
        while cum_vol / total_vol < self.value_area_ratio:
            expand_left = left - 1 >= 0
            expand_right = right + 1 < len(hist)

            left_vol = hist[left - 1] if expand_left else -1
            right_vol = hist[right + 1] if expand_right else -1

            if left_vol >= right_vol:
                if expand_left:
                    left -= 1
                    cum_vol += hist[left]
                elif expand_right:
                    right += 1
                    cum_vol += hist[right]
                else:
                    break
            else:
                if expand_right:
                    right += 1
                    cum_vol += hist[right]
                elif expand_left:
                    left -= 1
                    cum_vol += hist[left]
                else:
                    break

        val_low = float(edges[left])
        val_high = float(edges[right + 1])
        return val_low, val_high

    def _lvns(self, hist: np.ndarray, edges: np.ndarray) -> List[float]:
        """Identify low-volume nodes as prices where volume is well below median."""
        if hist.size == 0:
            return []
        median_vol = np.median(hist[hist > 0]) if np.any(hist > 0) else 0
        if median_vol == 0:
            return []
        cutoff = median_vol * self.lvn_threshold_ratio
        lvns = []
        for i, vol in enumerate(hist):
            if vol > 0 and vol <= cutoff:
                price = float((edges[i] + edges[i + 1]) / 2)
                lvns.append(price)
        return lvns

    def _calculate_balance_duration(
        self, window_df: pd.DataFrame, val_low: float, val_high: float
    ) -> Tuple[int, float]:
        """
        Calculate how many consecutive candles the market has been in balance
        (close price within value area).

        Args:
            window_df: DataFrame with price data
            val_low: Value area low
            val_high: Value area high

        Returns:
            Number of consecutive candles where close was within value area
        """
        if window_df is None or len(window_df) == 0:
            return 0, 0.0

        # Count TOTAL balance candles in window (not just consecutive from end)
        # This gives a better measure of overall balance in the profile
        balance_count = 0
        total_candles = len(window_df)

        # DEBUG: Log balance calculation details for first few symbols
        debug_symbol = getattr(self, "_debug_count", 0) < 3
        if debug_symbol:
            self._debug_count = getattr(self, "_debug_count", 0) + 1

        # Count all candles in balance across the entire window
        for i in range(len(window_df)):
            close_price = window_df.iloc[i]["close"]
            is_in_balance = val_low <= close_price <= val_high
            if is_in_balance:
                balance_count += 1
                if debug_symbol and balance_count <= 5:  # Log first 5 balanced candles
                    self.logger.debug(
                        f"[BALANCE_CALC] Candle {i}: {close_price:.6f} IN balance [{val_low:.6f}, {val_high:.6f}]"
                    )

        # Calculate balance ratio (percentage of candles in balance)
        balance_ratio = balance_count / total_candles if total_candles > 0 else 0

        if debug_symbol:
            self.logger.debug(
                f"[BALANCE_CALC] FINAL: balance_count={balance_count}/{total_candles} ({balance_ratio:.1%}), val_area=[{val_low:.6f}, {val_high:.6f}]"
            )

        return balance_count, balance_ratio

    def _extract_multiple_pocs(
        self, prices: np.ndarray, volumes: np.ndarray, num_bins: int = 240
    ) -> List[float]:
        """
        Extract multiple POC levels from a fine-grained histogram.

        Args:
            prices: Array of closing prices
            volumes: Array of volumes
            num_bins: Number of bins for fine-grained histogram (default 240)

        Returns:
            List of POC price levels sorted by volume (highest first)
        """
        # Create fine-grained histogram with specified number of bins
        price_min, price_max = prices.min(), prices.max()
        if price_max == price_min:
            price_max = price_min * 1.0001

        hist, edges = np.histogram(
            prices, bins=num_bins, range=(price_min, price_max), weights=volumes
        )

        # Find all bins with significant volume (above median)
        median_volume = np.median(hist[hist > 0]) if np.any(hist > 0) else 0
        significant_threshold = median_volume * 0.7  # 70% of median as threshold

        poc_levels = []
        for i, volume in enumerate(hist):
            if volume > significant_threshold:
                poc_price = float((edges[i] + edges[i + 1]) / 2)
                poc_levels.append((poc_price, volume))

        # Sort by volume (highest first) and return just the price levels
        poc_levels.sort(key=lambda x: x[1], reverse=True)
        return [poc[0] for poc in poc_levels]

    def _extract_enhanced_lvns(
        self, prices: np.ndarray, volumes: np.ndarray, num_bins: int = 240
    ) -> List[float]:
        """
        Extract LVNs from a fine-grained histogram for better detection.

        Args:
            prices: Array of closing prices
            volumes: Array of volumes
            num_bins: Number of bins for fine-grained histogram (default 240)

        Returns:
            List of LVN price levels (low volume nodes)
        """
        # Create fine-grained histogram with specified number of bins
        price_min, price_max = prices.min(), prices.max()
        if price_max == price_min:
            price_max = price_min * 1.0001

        hist, edges = np.histogram(
            prices, bins=num_bins, range=(price_min, price_max), weights=volumes
        )

        # Use more lenient LVN detection for enhanced analysis
        if hist.size == 0:
            return []

        median_vol = np.median(hist[hist > 0]) if np.any(hist > 0) else 0
        if median_vol == 0:
            return []

        # More lenient cutoff for enhanced LVN detection
        cutoff = median_vol * self.lvn_threshold_ratio * 1.2  # Slightly more lenient

        lvns = []
        for i, vol in enumerate(hist):
            if vol > 0 and vol <= cutoff:
                price = float((edges[i] + edges[i + 1]) / 2)
                lvns.append(price)

        return lvns

    def compute(self, df: pd.DataFrame) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Compute volume profile stats for the latest window of data.

        Expects df with columns: 'close', 'volume'.
        """
        if df is None or len(df) < max(10, self.bins):
            current_len = 0 if df is None else len(df)
            required = max(10, self.bins)
            self.logger.debug(
                f"[PROFILE] insufficient data: len={current_len} required>={required}"
            )
            return None

        window_df = df.tail(self.window)
        prices = window_df["close"].to_numpy()
        volumes = window_df["volume"].to_numpy()

        hist, edges = self._build_profile(prices, volumes)
        poc_idx = int(np.argmax(hist))
        poc_price = float((edges[poc_idx] + edges[poc_idx + 1]) / 2)
        val_low, val_high = self._value_area(hist, edges)
        lvns = self._lvns(hist, edges)

        # Calculate balance duration (consecutive candles within value area)
        balance_candles, balance_ratio = self._calculate_balance_duration(
            window_df, val_low, val_high
        )

        # Extract multiple POC levels for enhanced analysis
        multiple_pocs = self._extract_multiple_pocs(prices, volumes, num_bins=240)

        # Extract enhanced LVNs from fine-grained histogram
        enhanced_lvns = self._extract_enhanced_lvns(prices, volumes, num_bins=240)

        out = {
            "poc": poc_price,
            "multiple_pocs": multiple_pocs,
            "value_area_low": val_low,
            "value_area_high": val_high,
            "lvns": lvns,
            "enhanced_lvns": enhanced_lvns,  # LVNs from 240-bin histogram
            "hist": hist,
            "edges": edges,
            "window": self.window,
            "balance_candles": balance_candles,
            "balance_ratio": balance_ratio,
        }
        self.logger.debug(
            f"[PROFILE] window={self.window} bins={self.bins} "
            f"poc={poc_price:.8f} va=[{val_low:.8f}, {val_high:.8f}] lvns={len(lvns)} "
            f"enhanced_lvns={len(enhanced_lvns)} multiple_pocs={len(multiple_pocs)} balance_candles={balance_candles}"
        )
        return out

    def is_out_of_balance(
        self,
        price: float,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        buffer: float = 0.0,
    ) -> bool:
        """Check if current price is outside value area (optionally with buffer)."""
        if not profile:
            return False
        return (
            price > profile["value_area_high"] + buffer
            or price < profile["value_area_low"] - buffer
        )

    def bias_direction(
        self,
        price: float,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        buffer: float = 0.0,
    ) -> Optional[str]:
        """Return 'long', 'short', or None based on where price sits relative to value area."""
        if not profile:
            return None
        # For scalping: Buy low (below value area), Sell high (above value area)
        if price < profile["value_area_low"] - buffer:
            return "long"  # Buy when price is below value area (support)
        if price > profile["value_area_high"] + buffer:
            return "short"  # Sell when price is above value area (resistance)
        return None
