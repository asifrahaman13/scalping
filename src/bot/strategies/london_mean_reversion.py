"""
London Mean Reversion Strategy

This model trades consolidation breakouts by fading them back to the POC.
- Market goes into consolidation (balance)
- Market breaks out of consolidation
- Fade the breakout (go opposite) back to POC
- No overnight trades - close by market close
"""

import pandas as pd
from typing import Dict, Optional
from datetime import datetime, timezone
import logging

from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.order_flow import OrderFlowAnalyzer


class FabianMeanReversionStrategy:
    """
    PURE Fabian Mean Reversion Strategy

    Trades FAILED auctions from value extremes back to POC.
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        strat = config["strategy"]["aggressive_scalping"]

        self.profile = VolumeProfile(
            window=strat["profile_window"],
            bins=strat["profile_bins"],
            value_area_ratio=strat["value_area_ratio"],
            lvn_threshold_ratio=strat.get("lvn_threshold_ratio", 0.45),
            logger=self.logger,
        )

        self.min_confidence = strat["min_confidence"]
        self.structural_tolerance = strat["structural_level_tolerance_pct"]
        self.micro_trades_window = strat["micro_trades_window"]
        self.absorption_min_trades = strat["absorption_min_trades"]
        self.min_balance_candles = strat.get("min_balance_candles", 25)
        self.max_va_width_pct = (
            strat.get("max_va_width_pct", 0.9) / 100.0
        )  # Convert to decimal

        # Order flow for liquidity defense detection
        self.orderflow = OrderFlowAnalyzer(
            london_filter=strat.get("london_filter", 18),
            new_york_filter=strat.get("new_york_filter", 28),
            bid_defense_multiplier=strat.get("bid_defense_multiplier", 2.5),
            ask_defense_multiplier=strat.get("ask_defense_multiplier", 2.5),
            logger=self.logger,
        )

    # ---------------------------------------------------------
    async def generate_signal(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        current_price: Optional[float] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        # 1️⃣ Build profile
        if len(df_5m) < 30:
            return None

        if not current_price:
            return None

        profile = self.profile.compute(df_5m)
        if not profile:
            return None

        poc = profile["poc"]
        vah = profile["value_area_high"]
        val = profile["value_area_low"]

        # 2️⃣ Market MUST be balanced
        if not self._is_balanced(profile, df_5m, symbol):
            self.logger.debug(
                f"[{symbol}] Market is not balanced current price: {current_price}"
            )
            return None
        self.logger.debug(
            f"[{symbol}] Market is balanced current price: {current_price}"
        )

        # 3️⃣ Detect FAILED auction
        direction = self._detect_failed_auction(df_1m, vah, val)
        if not direction:
            self.logger.debug(f"[{symbol}] No failed auction detected")
            return None
        self.logger.debug(f"[{symbol}] Failed auction detected: {direction}")
        # 4️⃣ Absorption check (order flow)
        if not await self._detect_absorption(symbol, direction, current_price):
            self.logger.debug(f"[{symbol}] No absorption detected")
            return None
        self.logger.debug(f"[{symbol}] Absorption detected: {direction}")
        # 5️⃣ Entry AFTER rejection
        last_candle = df_1m.iloc[-1]
        entry_price = last_candle["close"]

        # 6️⃣ Structural stop
        if direction == "short":
            stop_loss = last_candle["high"]
        else:
            stop_loss = last_candle["low"]

        # 7️⃣ Target = POC
        take_profit = poc
        self.logger.debug(f"[{symbol}] Take profit: {take_profit}")
        # 8️⃣ Risk validation
        risk = abs(entry_price - stop_loss)
        reward = abs(entry_price - take_profit)
        if risk <= 0 or reward / risk < 1.0:
            return None

        # 9️⃣ Orderbook liquidity defense check
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        current_order_book = await price_cache.get_order_book(symbol)

        if current_order_book:
            ob = self.orderflow.detect_liquidity_block(
                order_book=current_order_book,
                direction=direction,
                symbol=symbol,
            )

            if ob["block_trade"]:
                self.logger.debug(
                    f"[{symbol}] Trade blocked by order-book defense: {ob['reason']} but skipping for now.."
                )
                # return None

        return {
            "symbol": symbol,
            "side": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "confidence": 0.85,
            "signal_type": "fabian_mean_reversion",
            "timestamp": datetime.now(timezone.utc),
            "context": {
                "poc": poc,
                "vah": vah,
                "val": val,
                "balanced": True,
            },
        }

    # ---------------------------------------------------------
    def _is_balanced(self, profile: dict, df_5m: pd.DataFrame, symbol: str) -> bool:
        value_range = profile["value_area_high"] - profile["value_area_low"]
        avg_range = (df_5m["high"] - df_5m["low"]).mean()
        current_price = df_5m.iloc[-1]["close"]  # Use latest close as reference price

        self.logger.debug(
            f"[{symbol}] Value range: {value_range} Avg range: {avg_range}"
        )

        # Check value area tightness (absolute comparison)
        va_tight = value_range <= avg_range * 1.3
        if not va_tight:
            self.logger.debug(
                f"[{symbol}] Value area not tight enough (absolute check)"
            )
            return False

        # Check value area width as percentage of price
        va_width_pct = (value_range / current_price) * 100
        va_width_valid = (
            va_width_pct <= self.max_va_width_pct * 100
        )  # Convert back to percentage for comparison
        if not va_width_valid:
            self.logger.debug(
                f"[{symbol}] Value area too wide: {va_width_pct:.2f}% > {self.max_va_width_pct * 100:.2f}%"
            )
            return False

        # Check balance duration - count consecutive candles within value area
        vah = profile["value_area_high"]
        val = profile["value_area_low"]

        balance_count = 0
        for i in range(len(df_5m) - 1, -1, -1):  # Check from most recent backwards
            candle = df_5m.iloc[i]
            if val <= candle["high"] and candle["low"] <= vah:
                balance_count += 1
            else:
                break  # Stop at first candle outside value area

        self.logger.debug(
            f"[{symbol}] Balance duration: {balance_count} candles (required: {self.min_balance_candles})"
        )

        if balance_count < self.min_balance_candles:
            self.logger.debug(f"[{symbol}] Insufficient balance duration")
            return False

        return True

    # ---------------------------------------------------------
    def _detect_failed_auction(
        self,
        df_1m: pd.DataFrame,
        vah: float,
        val: float,
    ) -> Optional[str]:
        if len(df_1m) < 5:
            return None

        c1 = df_1m.iloc[-3]  # breakout
        c2 = df_1m.iloc[-2]  # failure
        c3 = df_1m.iloc[-1]  # re-entry

        # ----- FAILED DOWNSIDE AUCTION → LONG -----
        if (
            c1["close"] < val  # acceptance below value
            and c2["low"] < c1["low"]  # attempted continuation
            and c3["close"] > val  # re-entry into value
        ):
            return "long"

        # ----- FAILED UPSIDE AUCTION → SHORT -----
        if c1["close"] > vah and c2["high"] > c1["high"] and c3["close"] < vah:
            return "short"

        return None

    async def _detect_absorption(
        self,
        symbol: str,
        direction: str,
        current_price: float,
    ) -> bool:
        """
        Fabian-style absorption detection using order book to determine aggressor.

        Absorption = aggressive orders WITHOUT price continuation.
        """

        from ..core.price_cache import get_price_cache

        cache = get_price_cache()
        trades = await cache.get_recent_trades(
            symbol,
            limit=self.micro_trades_window,
        )

        self.logger.debug(f"[{symbol}] Trade data is as follows: {trades}")

        # --- Basic sanity check ---
        if not trades or len(trades) < self.absorption_min_trades:
            return False

        aggressive_trades = []
        prices = []

        # --- Get current order book ---
        price_cache = get_price_cache()
        current_order_book = await price_cache.get_order_book(symbol)
        self.logger.debug(f"[{symbol}] Current order book: {current_order_book}")

        if (
            not current_order_book
            or "bids" not in current_order_book
            or "asks" not in current_order_book
        ):
            return False

        best_bid = current_order_book["bids"][0][0] if current_order_book["bids"] else 0
        best_ask = current_order_book["asks"][0][0] if current_order_book["asks"] else 0

        for t in trades:
            qty = float(t.get("quantity", 0))
            price = float(t.get("price", 0))
            if qty <= 0 or price <= 0:
                continue

            prices.append(price)

            # Determine aggressor from order book
            is_buy = price >= best_ask  # trade lifted ask → aggressive buy
            is_sell = price <= best_bid  # trade hit bid → aggressive sell

            # Aggressive trades logic
            if direction == "long" and is_sell:
                aggressive_trades.append((price, qty))

            if direction == "short" and is_buy:
                aggressive_trades.append((price, qty))

        if len(aggressive_trades) < self.absorption_min_trades:
            self.logger.debug(
                f"[{symbol}] Absorption not detected in aggressive trades < absorption min trades: "
                f"{len(aggressive_trades)} < {self.absorption_min_trades}"
            )
            return False

        # --- PRICE STALL CHECK ---
        price_high = max(prices)
        price_low = min(prices)
        price_range = price_high - price_low

        max_allowed_range = max(0.00005, current_price * 0.00025)
        if price_range > max_allowed_range:
            self.logger.debug(
                f"[{symbol}] Absorption not detected in price range: {price_range} > {max_allowed_range}"
            )
            return False

        # --- AGGRESSION STRENGTH ---
        total_aggressive_qty = sum(qty for _, qty in aggressive_trades)
        avg_qty = sum(float(t.get("quantity", 0)) for t in trades) / len(trades)
        aggression_ratio = total_aggressive_qty / (avg_qty * len(trades))

        if aggression_ratio < 1.2:
            self.logger.debug(
                f"[{symbol}] Absorption not detected in aggression ratio: {aggression_ratio} < 1.2"
            )
            return False

        # --- FINAL CONFIRMATION ---
        self.logger.debug(
            f"[{symbol}] ABSORPTION CONFIRMED | "
            f"direction={direction} | "
            f"aggr_trades={len(aggressive_trades)} | "
            f"price_range={price_range:.6f} | "
            f"aggr_ratio={aggression_ratio:.2f}"
        )

        return True

    # # ---------------------------------------------------------
    # async def _detect_absorption(
    #     self,
    #     symbol: str,
    #     direction: str,
    #     current_price: float,
    # ) -> bool:
    #     """
    #     Fabian-style absorption detection.

    #     Absorption = aggressive orders WITHOUT price continuation.
    #     """

    #     from ..core.price_cache import get_price_cache

    #     cache = get_price_cache()
    #     trades = await cache.get_recent_trades(
    #         symbol,
    #         limit=self.micro_trades_window,
    #     )

    #     self.logger.debug(f"[{symbol}] Trade data is as follows: {trades}")

    #     # --- Basic sanity ---
    #     if not trades or len(trades) < self.absorption_min_trades:
    #         return False

    #     aggressive_trades = []
    #     prices = []

    #     from ..core.price_cache import get_price_cache
    #     price_cache = get_price_cache()
    #     current_order_book = await price_cache.get_order_book(symbol)

    #     self.logger.debug(f"[{symbol}] Current order book: {current_order_book}")

    #     for t in trades:
    #         qty = float(t.get("quantity", 0))
    #         price = float(t.get("price", 0))

    #         if qty <= 0 or price <= 0:
    #             continue

    #         prices.append(price)

    #         # aggressive side logic
    #         if direction == "long" and not t.get("is_buy"):
    #             aggressive_trades.append((price, qty))

    #         if direction == "short" and t.get("is_buy"):
    #             aggressive_trades.append((price, qty))

    #     if len(aggressive_trades) < self.absorption_min_trades:
    #         self.logger.debug(f"[{symbol}] Absorption not detected in aggressive trades< absorption min trades: {len(aggressive_trades)} < {self.absorption_min_trades}")
    #         return False

    #     # --- PRICE STALL CHECK (MOST IMPORTANT) ---
    #     price_high = max(prices)
    #     price_low = min(prices)
    #     price_range = price_high - price_low

    #     max_allowed_range = current_price * 0.00025  # 0.025%

    #     if price_range > max_allowed_range:
    #         self.logger.debug(f"[{symbol}] Absorption not detected in price range: {price_range} > {max_allowed_range}")
    #         return False

    #     # --- AGGRESSION STRENGTH ---
    #     total_aggressive_qty = sum(qty for _, qty in aggressive_trades)

    #     avg_qty = sum(float(t.get("quantity", 0)) for t in trades) / len(trades)
    #     aggression_ratio = total_aggressive_qty / (avg_qty * len(trades))

    #     if aggression_ratio < 1.2:
    #         self.logger.debug(f"[{symbol}] Absorption not detected in aggression ratio: {aggression_ratio} < 1.2")
    #         return False

    #     # --- FINAL CONFIRMATION ---
    #     self.logger.debug(
    #         f"[{symbol}] ABSORPTION CONFIRMED | "
    #         f"direction={direction} | "
    #         f"aggr_trades={len(aggressive_trades)} | "
    #         f"price_range={price_range:.6f} | "
    #         f"aggr_ratio={aggression_ratio:.2f}"
    #     )

    #     return True
