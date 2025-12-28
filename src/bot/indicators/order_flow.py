"""Order flow and aggression detection for scalping strategy."""

import pandas as pd
from typing import Dict, List, Optional
import logging


class OrderFlowAnalyzer:
    """
    Analyzes order flow to detect aggression (big orders) and market imbalance.

    Based on Fabio Valentino's aggressive 5-minute scalping strategy:
    - Detects big orders (20-30 contracts for London, 30+ for New York)
    - Identifies market aggression and imbalance
    - Helps determine entry triggers
    """

    def __init__(
        self,
        london_filter: int = 20,
        new_york_filter: int = 30,
        bid_defense_multiplier: float = 2.5,
        ask_defense_multiplier: float = 2.5,
        logger: Optional[logging.Logger] = None,
    ):
        """
        Args:
            london_filter: Minimum contract size for London session (default 20)
            new_york_filter: Minimum contract size for New York session (default 30)
            bid_defense_multiplier: Threshold for strong bid defense
            ask_defense_multiplier: Threshold for strong ask defense
            logger: Optional logger instance
        """
        self.london_filter = london_filter
        self.new_york_filter = new_york_filter
        self.bid_defense_multiplier = bid_defense_multiplier
        self.ask_defense_multiplier = ask_defense_multiplier
        self.logger = logger or logging.getLogger(__name__)

        # Configuration for smart aggression detection
        self.top_levels_to_check = 3  # Focus on top 3 levels only
        self.imbalance_threshold = 0.2  # Minimum imbalance required (20%)
        self.volume_multiplier = 1.5  # Order must be 1.5x average volume

    def detect_aggression_with_order_book(
        self,
        order_book: Dict[str, List[List[float]]],
        session: str = "new_york",
        min_order_size: Optional[float] = None,
        symbol: str = "",
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect real aggression from order book data using smart dynamic thresholds.

        Improvements:
        - Dynamic thresholds based on average volume (not static min_order_size)
        - Focuses on top 3 levels only (inside market)
        - Requires order book imbalance > 20% for aggression
        - Better aggression level calculation

        Note: Full order book state is maintained in main.py, so we receive
        complete order book data here (no need for manual tracking).

        Args:
            order_book: Complete order book {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
            session: Trading session for thresholds
            min_order_size: Minimum order size to consider (overrides session defaults)
            symbol: Trading symbol (for logging purposes)

        Returns:
            Dict with real order flow analysis
        """
        if not order_book or "bids" not in order_book or "asks" not in order_book:
            return {
                "has_aggression": False,
                "buy_aggression": False,
                "sell_aggression": False,
                "aggression_level": 0,
                "big_orders": [],
                "buy_count": 0,
                "sell_count": 0,
                "order_book_imbalance": 0,
            }

        bids = order_book["bids"]  # [[price, size], ...]
        asks = order_book["asks"]  # [[price, size], ...]

        if not bids or not asks:
            return {
                "has_aggression": False,
                "buy_aggression": False,
                "sell_aggression": False,
                "aggression_level": 0,
                "big_orders": [],
                "buy_count": 0,
                "sell_count": 0,
                "order_book_imbalance": 0,
            }

        # A. Calculate dynamic thresholds based on average volume
        # Focus on top 5 levels for average calculation
        top_bid_sizes = [size for _, size in bids[:5] if size > 0]
        top_ask_sizes = [size for _, size in asks[:5] if size > 0]

        avg_bid_volume = sum(top_bid_sizes) / len(top_bid_sizes) if top_bid_sizes else 0
        avg_ask_volume = sum(top_ask_sizes) / len(top_ask_sizes) if top_ask_sizes else 0

        # Use session-specific or provided minimum order size as base
        if min_order_size is None:
            base_min_size = (
                self.london_filter if session == "london" else self.new_york_filter
            )
        else:
            base_min_size = min_order_size

        # Dynamic threshold: max of base minimum OR 1.5x average volume
        dynamic_bid_threshold = max(
            base_min_size, avg_bid_volume * self.volume_multiplier
        )
        dynamic_ask_threshold = max(
            base_min_size, avg_ask_volume * self.volume_multiplier
        )

        # B. Calculate order book imbalance
        bid_volume = sum(size for _, size in bids[:5])  # Top 5 bid levels
        ask_volume = sum(size for _, size in asks[:5])  # Top 5 ask levels
        total_volume = bid_volume + ask_volume
        order_book_imbalance = (
            (bid_volume - ask_volume) / total_volume if total_volume > 0 else 0
        )

        # C. Focus on top 3 levels only (inside market for scalping)
        big_orders = []
        buy_big_orders = 0
        sell_big_orders = 0

        # Check top 3 bid levels for buy aggression
        for price, size in bids[: self.top_levels_to_check]:
            if size >= dynamic_bid_threshold:
                big_orders.append(
                    {
                        "price": price,
                        "size": size,
                        "side": "buy",
                        "strength": min(size / dynamic_bid_threshold, 5.0),
                    }
                )
                buy_big_orders += 1

        # Check top 3 ask levels for sell aggression
        for price, size in asks[: self.top_levels_to_check]:
            if size >= dynamic_ask_threshold:
                big_orders.append(
                    {
                        "price": price,
                        "size": size,
                        "side": "sell",
                        "strength": min(size / dynamic_ask_threshold, 5.0),
                    }
                )
                sell_big_orders += 1

        # D. Smart aggression detection: Require BOTH large orders AND imbalance
        # Buy aggression: large bids + strong buying imbalance (>20%)
        buy_aggression = (
            buy_big_orders > 0 and order_book_imbalance > self.imbalance_threshold
        )

        # Sell aggression: large asks + strong selling imbalance (<-20%)
        sell_aggression = (
            sell_big_orders > 0 and order_book_imbalance < -self.imbalance_threshold
        )

        has_aggression = buy_aggression or sell_aggression

        # E. Better aggression level calculation
        # Based on order size relative to threshold and imbalance strength
        if has_aggression:
            if buy_aggression:
                # Calculate strength based on order sizes and imbalance
                total_buy_strength = sum(
                    order["strength"] for order in big_orders if order["side"] == "buy"
                )
                imbalance_strength = min(
                    abs(order_book_imbalance) / self.imbalance_threshold, 2.0
                )  # Cap at 2x threshold
                aggression_level = min(
                    (total_buy_strength * imbalance_strength * 20), 100
                )
            else:  # sell_aggression
                total_sell_strength = sum(
                    order["strength"] for order in big_orders if order["side"] == "sell"
                )
                imbalance_strength = min(
                    abs(order_book_imbalance) / self.imbalance_threshold, 2.0
                )
                aggression_level = min(
                    (total_sell_strength * imbalance_strength * 20), 100
                )
        else:
            aggression_level = 0

        return {
            "has_aggression": has_aggression,
            "buy_aggression": buy_aggression,
            "sell_aggression": sell_aggression,
            "aggression_level": int(aggression_level),
            "big_orders": big_orders[:5],  # Top 5 biggest orders
            "buy_count": buy_big_orders,
            "sell_count": sell_big_orders,
            "order_book_imbalance": order_book_imbalance,
            "bid_volume_top5": bid_volume,
            "ask_volume_top5": ask_volume,
            "dynamic_bid_threshold": dynamic_bid_threshold,
            "dynamic_ask_threshold": dynamic_ask_threshold,
        }

    def detect_liquidity_block(
        self,
        order_book: Dict[str, List[List[float]]],
        direction: str,
        symbol: str = "",
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Snapshot-safe liquidity defense detector.
        This is NOT aggression detection.

        Used ONLY as a veto:
        - Long → block if strong ASK defense
        - Short → block if strong BID defense
        """

        if not order_book or "bids" not in order_book or "asks" not in order_book:
            return {"block_trade": False, "reason": None}

        bids = order_book["bids"][:5]
        asks = order_book["asks"][:5]

        if not bids or not asks:
            return {"block_trade": False, "reason": None}

        # --- volume stats ---
        bid_sizes = [size for _, size in bids]
        ask_sizes = [size for _, size in asks]

        avg_bid = sum(bid_sizes) / len(bid_sizes)
        avg_ask = sum(ask_sizes) / len(ask_sizes)

        top_bid_size = bids[0][1]
        top_ask_size = asks[0][1]

        # --- defense thresholds (configurable) ---
        strong_bid_defense = top_bid_size >= avg_bid * self.bid_defense_multiplier
        strong_ask_defense = top_ask_size >= avg_ask * self.ask_defense_multiplier

        # --- veto logic ---
        if direction == "long" and strong_ask_defense:
            return {
                "block_trade": True,
                "reason": "Strong ask liquidity blocking upside",
            }

        if direction == "short" and strong_bid_defense:
            return {
                "block_trade": True,
                "reason": "Strong bid liquidity blocking downside",
            }

        return {"block_trade": False, "reason": None}

    def detect_imbalance(self, df: pd.DataFrame, lookback: int = 50) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect market imbalance (out of balance condition).

        Market is imbalanced when:
        - Price moves strongly in one direction
        - Volume supports the move
        - Price is outside value area

        Args:
            df: DataFrame with OHLCV data
            lookback: Number of candles to analyze

        Returns:
            Dict with imbalance detection results
        """
        if len(df) < lookback:
            return {
                "is_imbalanced": False,
                "direction": None,
                "strength": 0.0,
            }

        recent_df = df.tail(lookback).copy()

        # Calculate price movement
        start_price = recent_df.iloc[0]["close"]
        end_price = recent_df.iloc[-1]["close"]
        price_change_pct = ((end_price - start_price) / start_price) * 100

        # Calculate volume-weighted price movement
        recent_df["weighted_move"] = (
            (recent_df["close"] - recent_df["open"])
            * recent_df["volume"]
            / recent_df["volume"].sum()
        )

        # Determine imbalance
        is_imbalanced = abs(price_change_pct) > 0.5  # More than 0.5% move
        direction = None
        strength = 0.0

        if is_imbalanced:
            # For scalping: Counter-trend signals
            if price_change_pct > 0:
                direction = "short"  # Price went up strongly - sell the strength
                strength = min(abs(price_change_pct) / 2.0, 1.0)  # Normalize to 0-1
            else:
                direction = "long"  # Price went down strongly - buy the weakness
                strength = min(abs(price_change_pct) / 2.0, 1.0)

        return {
            "is_imbalanced": is_imbalanced,
            "direction": direction,
            "strength": strength,
            "price_change_pct": price_change_pct,
        }

    def find_swing_points(
        self, df: pd.DataFrame, lookback: int = 20
    ) -> Dict[str, List[float]]:
        """
        Find swing highs and lows (potential entry locations).

        Args:
            df: DataFrame with OHLCV data
            lookback: Number of candles to analyze

        Returns:
            Dict with swing highs and lows
        """
        if (
            len(df) < lookback + 2
        ):  # Need at least lookback + 2 candles for proper analysis
            return {"swing_highs": [], "swing_lows": []}

        # Use the most recent candles, but ensure we have enough for analysis
        analysis_length = max(lookback * 2, len(df))
        recent_df = df.tail(analysis_length).copy()

        swing_highs = []
        swing_lows = []

        # Simple swing detection: local maxima and minima
        # Use a smaller window for swing detection to ensure we find some points
        swing_window = min(lookback // 2, 5)  # Use smaller window, max 5 candles

        for i in range(swing_window, len(recent_df) - swing_window):
            window_high = recent_df.iloc[i - swing_window : i + swing_window + 1][
                "high"
            ].max()
            window_low = recent_df.iloc[i - swing_window : i + swing_window + 1][
                "low"
            ].min()

            current_high = recent_df.iloc[i]["high"]
            current_low = recent_df.iloc[i]["low"]

            # More lenient swing detection: within 2% of window extreme
            if current_high >= window_high * 0.98:  # Within 2% of max
                swing_highs.append(float(current_high))
            if current_low <= window_low * 1.02:  # Within 2% of min
                swing_lows.append(float(current_low))

        # Remove duplicates and sort
        swing_highs = sorted(list(set(swing_highs)), reverse=True)
        swing_lows = sorted(list(set(swing_lows)))

        # Debug logging
        if swing_highs or swing_lows:
            print(
                f"[ORDER_FLOW] Found swing points: highs={len(swing_highs)} lows={len(swing_lows)} from {len(recent_df)} candles"
            )

        return {"swing_highs": swing_highs, "swing_lows": swing_lows}
