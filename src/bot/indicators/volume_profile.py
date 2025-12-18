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

        out = {
            "poc": poc_price,
            "value_area_low": val_low,
            "value_area_high": val_high,
            "lvns": lvns,
            "hist": hist,
            "edges": edges,
            "window": self.window,
        }
        self.logger.debug(
            f"[PROFILE] window={self.window} bins={self.bins} "
            f"poc={poc_price:.4f} va=[{val_low:.4f}, {val_high:.4f}] lvns={len(lvns)}"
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
