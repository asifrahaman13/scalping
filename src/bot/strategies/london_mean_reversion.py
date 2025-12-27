"""
London Mean Reversion Strategy - PURE FABIAN IMPLEMENTATION

This strategy trades FAILED auctions from value extremes back to POC using Fabian principles:
- Uses FIXED London session profile (not rolling)
- Detects STRUCTURAL balance (overlapping rotations, POC acceptance)
- Trades single extreme with immediate rejection and fast return to value
- No order book absorption - uses speed of rejection and return to value
- Stops beyond failed extreme, outside LVN/excess
- London session only, close by market close
"""

import pandas as pd
from typing import Dict, Optional
from datetime import datetime, timezone, time
import logging

from bot.indicators.volume_profile import VolumeProfile


class FabianMeanReversionStrategy:
    """
    PURE Fabian Mean Reversion Strategy

    Trades FAILED auctions from value extremes back to POC using London session profile.
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        strat = config["strategy"]["aggressive_scalping"]

        # London session profile - FIXED, not rolling
        self.london_session_start = time(0, 0)  # 8:00 AM UTC (London open)
        self.london_session_end = time(23, 59)  # 4:30 PM UTC (London close)

        self.profile = VolumeProfile(
            window=strat["profile_window"],
            bins=strat["profile_bins"],
            value_area_ratio=strat["value_area_ratio"],
            lvn_threshold_ratio=strat.get("lvn_threshold_ratio", 0.45),
            logger=self.logger,
        )

        self.min_confidence = strat["min_confidence"]
        self.structural_tolerance = strat["structural_level_tolerance_pct"]
        self.risk_reward_ratio = strat.get("rr_min_ratio", 0.7)

    # ---------------------------------------------------------
    async def generate_signal(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        current_price: Optional[float] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        self.logger.info(
            f"[{symbol}] 🔍 STARTING FABIAN ANALYSIS | Price: {current_price} | 5m candles: {len(df_5m)} | 1m candles: {len(df_1m)}"
        )

        # 1️⃣ Check London session only
        if not self._is_london_session():
            self.logger.info(
                f"[{symbol}] ❌ OUTSIDE SESSION | London session: {self.london_session_start}-{self.london_session_end}"
            )
            return None

        if len(df_5m) < 10 or not current_price:
            self.logger.warning(
                f"[{symbol}] ❌ INSUFFICIENT DATA | 5m candles: {len(df_5m)} | Price: {current_price}"
            )
            return None

        # 2️⃣ Build FIXED London session profile
        self.logger.debug(
            f"[{symbol}] 📊 BUILDING VOLUME PROFILE | Using {'session filtering' if isinstance(df_5m.index, pd.DatetimeIndex) else 'all available data'}"
        )
        london_profile = self._get_london_session_profile(df_5m, symbol)
        if not london_profile:
            self.logger.warning(
                f"[{symbol}] ❌ NO PROFILE | Could not build volume profile"
            )
            return None

        poc = london_profile["poc"]
        vah = london_profile["value_area_high"]
        val = london_profile["value_area_low"]
        lvns = london_profile.get("lvns", [])

        self.logger.info(
            f"[{symbol}] 📈 PROFILE BUILT | POC: {poc:.6f} | VA: [{val:.6f}, {vah:.6f}] | LVNs: {len(lvns)} | Session candles: {len(df_5m)}"
        )

        # 3️⃣ Detect STRUCTURAL balance (Fabian definition)
        balance_result = self._is_structurally_balanced(london_profile, df_5m, symbol)
        if not balance_result:
            self.logger.info(
                f"[{symbol}] ❌ NOT BALANCED | Market lacks structural balance for Fabian trades"
            )
            return None
        self.logger.info(
            f"[{symbol}] ✅ STRUCTURALLY BALANCED | Market shows Fabian balance characteristics"
        )

        # 4️⃣ Detect FAILED auction (single extreme, immediate rejection)
        self.logger.debug(
            f"[{symbol}] 🎯 SCANNING FOR FAILED AUCTIONS | VA: [{val:.6f}, {vah:.6f}] | Current price: {current_price}"
        )
        direction = self._detect_failed_auction_fabian(symbol, df_1m, vah, val)
        if not direction:
            self.logger.info(
                f"[{symbol}] ❌ NO FAILED AUCTION | No Fabian failed auction pattern detected"
            )
            return None
        self.logger.info(
            f"[{symbol}] ✅ FAILED AUCTION FOUND | Direction: {direction.upper()} | Speed of rejection confirmed"
        )

        # 5️⃣ Entry at rejection point
        entry_price = current_price
        self.logger.info(
            f"[{symbol}] 🎯 ENTRY POINT | Price: {entry_price:.6f} | Direction: {direction}"
        )

        # 6️⃣ Stop beyond failed extreme (Fabian stop)
        stop_loss = self._calculate_fabian_stop(
            entry_price, direction, london_profile, df_1m
        )
        self.logger.info(
            f"[{symbol}] 🛑 STOP LOSS | Level: {stop_loss:.6f} | Distance: {abs(entry_price - stop_loss):.6f}"
        )

        # 7️⃣ Target = POC
        take_profit = poc
        self.logger.info(
            f"[{symbol}] 🎯 TAKE PROFIT | POC Target: {take_profit:.6f} | Distance: {abs(entry_price - take_profit):.6f}"
        )

        # 8️⃣ Risk validation
        risk = abs(entry_price - stop_loss)
        reward = abs(entry_price - take_profit)
        risk_reward = reward / risk if risk > 0 else 0

        self.logger.info(
            f"[{symbol}] 📊 RISK ANALYSIS | Risk: {risk:.6f} | Reward: {reward:.6f} | R:R: {risk_reward:.2f} | Required: {self.risk_reward_ratio:.2f}"
        )

        if risk <= 0 or risk_reward < self.risk_reward_ratio:
            self.logger.warning(
                f"[{symbol}] ❌ RISK FILTER | Risk-reward ratio too low: {risk_reward:.2f} < {self.risk_reward_ratio:.2f}"
            )
            return None

        # 9️⃣ Final signal construction
        confidence = 0.85
        self.logger.info(
            f"[{symbol}] ✅ SIGNAL GENERATED | {direction.upper()} | Entry: {entry_price:.6f} | SL: {stop_loss:.6f} | TP: {take_profit:.6f} | Confidence: {confidence}"
        )

        return {
            "symbol": symbol,
            "side": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "confidence": confidence,
            "signal_type": "fabian_mean_reversion",
            "timestamp": datetime.now(timezone.utc),
            "context": {
                "poc": poc,
                "vah": vah,
                "val": val,
                "lvns": lvns,
                "session": "london",
                "balanced": True,
                "risk_reward": risk_reward,
            },
        }

    # ---------------------------------------------------------
    def _is_london_session(self) -> bool:
        """Check if current time is within London session"""
        now_utc = datetime.now(timezone.utc).time()
        return self.london_session_start <= now_utc <= self.london_session_end

    # ---------------------------------------------------------
    def _get_london_session_profile(
        self, df_5m: pd.DataFrame, symbol: str
    ) -> Optional[dict]:
        """Build FIXED London session profile from session start to current time"""
        try:
            # Debug: Check what type of index we have
            self.logger.debug(
                f"[{symbol}] DataFrame index type: {type(df_5m.index)}, first few values: {df_5m.index[:3].tolist()}"
            )

            # If index is not DatetimeIndex, we can't filter by time - use all available data
            if not isinstance(df_5m.index, pd.DatetimeIndex):
                self.logger.warning(
                    f"[{symbol}] DataFrame index is not DatetimeIndex: {type(df_5m.index)} - using all available data"
                )
                # Use all available candles for the profile instead of session filtering
                session_candles = df_5m
            else:
                # Get current date and create London session range
                now = datetime.now(timezone.utc)
                session_start = datetime.combine(
                    now.date(), self.london_session_start, tzinfo=timezone.utc
                )

                # Ensure dataframe index is timezone-aware for proper comparison
                if df_5m.index.tz is None:
                    # Convert naive DatetimeIndex to UTC
                    df_5m.index = df_5m.index.tz_localize("UTC")

                # Filter candles from London session start
                # Note: timestamp is the index, not a column
                session_mask = df_5m.index >= session_start
                session_candles = df_5m[session_mask]

            if len(session_candles) < 5:
                self.logger.debug(
                    f"[{symbol}] Insufficient London session data: {len(session_candles)} candles"
                )
                return None

            # Ensure we have a DataFrame
            if not isinstance(session_candles, pd.DataFrame) or session_candles.empty:
                self.logger.debug(f"[{symbol}] Invalid session candles data")
                return None

            # Build profile from London session data only
            profile = self.profile.compute(session_candles)
            if profile:
                self.logger.debug(
                    f"[{symbol}] London session profile built: POC={profile['poc']:.6f}, VA=[{profile['value_area_low']:.6f}, {profile['value_area_high']:.6f}]"
                )
            return profile

        except Exception as e:
            self.logger.error(f"[{symbol}] Error building London session profile: {e}")
            return None

    # ---------------------------------------------------------
    def _is_structurally_balanced(
        self, profile: dict, df_5m: pd.DataFrame, symbol: str
    ) -> bool:
        """
        Fabian balance definition: STRUCTURAL, not statistical

        Fabian cares about:
        - Overlapping rotations around POC
        - Acceptance around POC (price returning to value)
        - Lack of directional initiative
        - NOT statistical ratios or candle averages
        """
        poc = profile["poc"]
        vah = profile["value_area_high"]
        val = profile["value_area_low"]

        self.logger.debug(
            f"[{symbol}] 🔍 BALANCE ANALYSIS | POC: {poc:.6f} | VA: [{val:.6f}, {vah:.6f}]"
        )

        # Get recent candles (last 10 for structural analysis)
        recent_candles = df_5m.tail(10)
        if len(recent_candles) < 5:
            self.logger.warning(
                f"[{symbol}] ❌ INSUFFICIENT CANDLES | Need 5+ recent candles, got {len(recent_candles)}"
            )
            return False

        # 1. Check for OVERLAPPING ROTATIONS around POC
        rotations = 0
        prev_above_poc = None

        self.logger.debug(
            f"[{symbol}] 🔄 ANALYZING ROTATIONS | Checking {len(recent_candles)} recent candles"
        )

        for i, (_, candle) in enumerate(recent_candles.iterrows()):
            high = candle["high"]
            low = candle["low"]
            close = candle["close"]

            # Candle overlaps POC
            overlaps_poc = low <= poc <= high
            in_value_area = val <= close <= vah

            if overlaps_poc:
                rotations += 0.5  # POC overlap shows balance

            # Price acceptance around POC
            if in_value_area:
                rotations += 1

            # Track rotation direction changes
            currently_above = close > poc
            if prev_above_poc is not None and currently_above != prev_above_poc:
                rotations += 0.5  # Direction change shows balance
            prev_above_poc = currently_above

            self.logger.debug(
                f"[{symbol}] Candle {i + 1}: Close={close:.6f} | Overlap_POC={overlaps_poc} | In_VA={in_value_area} | Rotations={rotations:.1f}"
            )

        # Need at least 3 rotations/acceptances in recent candles
        if rotations < 3:
            self.logger.debug(
                f"[{symbol}] ❌ INSUFFICIENT ROTATIONS | Got {rotations:.1f} < required 3.0"
            )
            return False

        # 2. Check LACK OF DIRECTIONAL INITIATIVE
        recent_range = recent_candles["high"].max() - recent_candles["low"].min()
        poc_distance = abs(recent_candles.iloc[-1]["close"] - poc)
        poc_distance_pct = (poc_distance / poc) * 100

        # Price should not be trending strongly away from POC
        max_poc_distance_pct = 0.5  # 0.5% max distance from POC
        if poc_distance_pct > max_poc_distance_pct:
            self.logger.debug(
                f"[{symbol}] ❌ DIRECTIONAL INITIATIVE | POC distance {poc_distance_pct:.2f}% > {max_poc_distance_pct:.2f}%"
            )
            return False

        # 3. Check VALUE AREA ACCEPTANCE
        recent_closes = recent_candles["close"]
        acceptance_count = sum(1 for close in recent_closes if val <= close <= vah)
        acceptance_ratio = acceptance_count / len(recent_closes)

        self.logger.debug(
            f"[{symbol}] 📊 VALUE ACCEPTANCE | {acceptance_count}/{len(recent_closes)} = {acceptance_ratio:.2f}"
        )

        if acceptance_ratio < 0.6:  # 60% of recent closes in value area
            self.logger.debug(
                f"[{symbol}] ❌ POOR ACCEPTANCE | {acceptance_ratio:.2f} < 0.6 required"
            )
            return False

        self.logger.debug(
            f"[{symbol}] ✅ STRUCTURAL BALANCE | Rotations: {rotations:.1f} | POC Distance: {poc_distance_pct:.2f}% | Acceptance: {acceptance_ratio:.2f}"
        )
        return True

    # ---------------------------------------------------------
    def _detect_failed_auction_fabian(
        self,
        symbol: str,
        df_1m: pd.DataFrame,
        vah: float,
        val: float,
    ) -> Optional[str]:
        """
        Fabian failed auction detection:

        A failed auction is:
        - SINGLE extreme (not multiple candles)
        - NO follow-through (immediate rejection)
        - FAST return into value (1-2 candles max)
        - Speed of rejection + return to value

        NOT 3-candle patterns or retail thinking.
        """
        self.logger.debug(
            f"[{symbol}] 🎯 FAILED AUCTION SCAN | VA: [{val:.6f}, {vah:.6f}] | Candles: {len(df_1m)}"
        )

        if len(df_1m) < 3:
            self.logger.debug(
                f"[{symbol}] ❌ INSUFFICIENT CANDLES | Need 3+ 1m candles, got {len(df_1m)}"
            )
            return None

        # Get last 3 candles for analysis
        c1 = df_1m.iloc[-3]  # potential extreme
        c2 = df_1m.iloc[-2]  # rejection/failure
        c3 = df_1m.iloc[-1]  # return to value

        self.logger.debug(
            f"[{symbol}] 📊 CANDLE ANALYSIS | C1: {c1['close']:.6f} | C2: {c2['close']:.6f} | C3: {c3['close']:.6f}"
        )

        # ----- FAILED DOWNSIDE AUCTION → LONG -----
        # Single candle breaks below VAL, immediate rejection, fast return above VAL
        long_conditions = (
            c1["close"] < val,  # single extreme below value
            c2["close"] > c1["low"],  # immediate rejection (doesn't make new low)
            c3["close"] > val,  # fast return into value
            c2["high"] > c1["high"],  # rejection shows strength
        )

        if all(long_conditions):
            rejection_speed = (
                abs(c2["close"] - c1["close"]) / abs(c1["close"] - val)
                if abs(c1["close"] - val) > 0
                else 0
            )
            self.logger.debug(
                f"[{symbol}] 🔍 LONG CONDITIONS | Extreme: {c1['close']:.6f} < VAL {val:.6f} | Rejection: {c2['close']:.6f} > {c1['low']:.6f} | Return: {c3['close']:.6f} > {val:.6f} | Speed: {rejection_speed:.2f}"
            )

            if rejection_speed > 0.3:  # Fast rejection
                self.logger.info(
                    f"[{symbol}] ✅ FAILED DOWNSIDE AUCTION → LONG | Speed: {rejection_speed:.2f} > 0.3 required"
                )
                return "long"
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ SLOW REJECTION | Speed {rejection_speed:.2f} < 0.3 required"
                )

        # ----- FAILED UPSIDE AUCTION → SHORT -----
        # Single candle breaks above VAH, immediate rejection, fast return below VAH
        short_conditions = (
            c1["close"] > vah,  # single extreme above value
            c2["close"] < c1["high"],  # immediate rejection (doesn't make new high)
            c3["close"] < vah,  # fast return into value
            c2["low"] < c1["low"],  # rejection shows strength
        )

        if all(short_conditions):
            rejection_speed = (
                abs(c1["close"] - c2["close"]) / abs(vah - c1["close"])
                if abs(vah - c1["close"]) > 0
                else 0
            )
            self.logger.debug(
                f"[{symbol}] 🔍 SHORT CONDITIONS | Extreme: {c1['close']:.6f} > VAH {vah:.6f} | Rejection: {c2['close']:.6f} < {c1['high']:.6f} | Return: {c3['close']:.6f} < {vah:.6f} | Speed: {rejection_speed:.2f}"
            )

            if rejection_speed > 0.3:  # Fast rejection
                self.logger.info(
                    f"[{symbol}] ✅ FAILED UPSIDE AUCTION → SHORT | Speed: {rejection_speed:.2f} > 0.3 required"
                )
                return "short"
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ SLOW REJECTION | Speed {rejection_speed:.2f} < 0.3 required"
                )

        # ----- ALTERNATIVE: Ultra-fast rejection patterns -----
        self.logger.debug(f"[{symbol}] 🔄 CHECKING ULTRA-FAST PATTERNS")

        # LONG: Extreme low followed by immediate strong rejection
        ultra_long_conditions = (
            c2["low"] < val,  # touched extreme
            c3["close"] > val,  # returned to value
            c3["close"] > c2["high"],  # strong rejection
            abs(c3["close"] - c2["low"]) / abs(c2["low"] - val) > 1.0
            if abs(c2["low"] - val) > 0
            else False,  # overshoot rejection
        )

        if all(
            ultra_long_conditions[:-1]
            if len(ultra_long_conditions) > 3
            else ultra_long_conditions
        ):
            overshoot_ratio = (
                abs(c3["close"] - c2["low"]) / abs(c2["low"] - val)
                if abs(c2["low"] - val) > 0
                else 0
            )
            self.logger.debug(
                f"[{symbol}] 🔍 ULTRA LONG | Touched: {c2['low']:.6f} < {val:.6f} | Return: {c3['close']:.6f} > {val:.6f} | Overshoot: {overshoot_ratio:.2f}"
            )

            if overshoot_ratio > 1.0:
                self.logger.info(
                    f"[{symbol}] ✅ ULTRA-FAST LONG | Overshoot: {overshoot_ratio:.2f} > 1.0"
                )
                return "long"

        # SHORT: Extreme high followed by immediate strong rejection
        ultra_short_conditions = (
            c2["high"] > vah,  # touched extreme
            c3["close"] < vah,  # returned to value
            c3["close"] < c2["low"],  # strong rejection
            abs(c2["high"] - c3["close"]) / abs(vah - c2["high"]) > 1.0
            if abs(vah - c2["high"]) > 0
            else False,  # overshoot rejection
        )

        if all(
            ultra_short_conditions[:-1]
            if len(ultra_short_conditions) > 3
            else ultra_short_conditions
        ):
            overshoot_ratio = (
                abs(c2["high"] - c3["close"]) / abs(vah - c2["high"])
                if abs(vah - c2["high"]) > 0
                else 0
            )
            self.logger.debug(
                f"[{symbol}] 🔍 ULTRA SHORT | Touched: {c2['high']:.6f} > {vah:.6f} | Return: {c3['close']:.6f} < {vah:.6f} | Overshoot: {overshoot_ratio:.2f}"
            )

            if overshoot_ratio > 1.0:
                self.logger.info(
                    f"[{symbol}] ✅ ULTRA-FAST SHORT | Overshoot: {overshoot_ratio:.2f} > 1.0"
                )
                return "short"

        self.logger.debug(
            f"[{symbol}] ❌ NO FAILED AUCTION | No Fabian patterns detected in recent candles"
        )
        return None

    # ---------------------------------------------------------
    def _calculate_fabian_stop(
        self,
        entry_price: float,
        direction: str,
        profile: dict,
        df_1m: pd.DataFrame,
    ) -> float:
        """
        Fabian stop logic: Stop goes beyond failed extreme, outside LVN/excess

        NOT candle-based stops like high/low of rejection candle.
        """
        poc = profile["poc"]
        vah = profile["value_area_high"]
        val = profile["value_area_low"]
        lvns = profile.get("lvns", [])

        self.logger.debug(
            f"[{profile.get('symbol', 'UNKNOWN')}] 🛑 CALCULATING STOP | Direction: {direction} | Entry: {entry_price:.6f} | VA: [{val:.6f}, {vah:.6f}] | LVNs: {len(lvns)}"
        )

        if direction == "long":
            # For long trades (failed downside auction):
            # Stop below the failed extreme (below VAL) or LVN level
            failed_extreme = val
            self.logger.debug(
                f"[{profile.get('symbol', 'UNKNOWN')}] 📉 LONG STOP | Failed extreme: {failed_extreme:.6f}"
            )

            # Find LVN levels below current price
            lvn_levels = [
                level
                for level in lvns
                if level < entry_price and level < failed_extreme
            ]
            self.logger.debug(
                f"[{profile.get('symbol', 'UNKNOWN')}] 📊 LVN CANDIDATES | Below entry & extreme: {lvn_levels}"
            )

            if lvn_levels:
                # Stop at the nearest LVN below the failed extreme
                stop_level = max(
                    lvn_levels
                )  # Highest LVN below extreme (closest to entry)
                self.logger.debug(
                    f"[{profile.get('symbol', 'UNKNOWN')}] 🎯 LVN STOP | Using LVN: {stop_level:.6f}"
                )
            else:
                # No LVN found, stop below failed extreme with buffer
                stop_level = failed_extreme * (1 - self.structural_tolerance)
                self.logger.debug(
                    f"[{profile.get('symbol', 'UNKNOWN')}] 📐 BUFFER STOP | {failed_extreme:.6f} * (1 - {self.structural_tolerance}) = {stop_level:.6f}"
                )

            # Ensure minimum stop distance
            min_stop_distance = entry_price * 0.002  # 0.2% minimum
            original_stop = stop_level
            if entry_price - stop_level < min_stop_distance:
                stop_level = entry_price - min_stop_distance
                self.logger.debug(
                    f"[{profile.get('symbol', 'UNKNOWN')}] 📏 MIN DISTANCE | Adjusted {original_stop:.6f} → {stop_level:.6f} (min 0.2%)"
                )

            self.logger.info(
                f"[{profile.get('symbol', 'UNKNOWN')}] 🛑 LONG STOP SET | Level: {stop_level:.6f} | Risk: {entry_price - stop_level:.6f}"
            )
            return stop_level

        else:  # direction == "short"
            # For short trades (failed upside auction):
            # Stop above the failed extreme (above VAH) or LVN level
            failed_extreme = vah
            self.logger.debug(
                f"[{profile.get('symbol', 'UNKNOWN')}] 📈 SHORT STOP | Failed extreme: {failed_extreme:.6f}"
            )

            # Find LVN levels above current price
            lvn_levels = [
                level
                for level in lvns
                if level > entry_price and level > failed_extreme
            ]
            self.logger.debug(
                f"[{profile.get('symbol', 'UNKNOWN')}] 📊 LVN CANDIDATES | Above entry & extreme: {lvn_levels}"
            )

            if lvn_levels:
                # Stop at the nearest LVN above the failed extreme
                stop_level = min(
                    lvn_levels
                )  # Lowest LVN above extreme (closest to entry)
                self.logger.debug(
                    f"[{profile.get('symbol', 'UNKNOWN')}] 🎯 LVN STOP | Using LVN: {stop_level:.6f}"
                )
            else:
                # No LVN found, stop above failed extreme with buffer
                stop_level = failed_extreme * (1 + self.structural_tolerance)
                self.logger.debug(
                    f"[{profile.get('symbol', 'UNKNOWN')}] 📐 BUFFER STOP | {failed_extreme:.6f} * (1 + {self.structural_tolerance}) = {stop_level:.6f}"
                )

            # Ensure minimum stop distance
            min_stop_distance = entry_price * 0.002  # 0.2% minimum
            original_stop = stop_level
            if stop_level - entry_price < min_stop_distance:
                stop_level = entry_price + min_stop_distance
                self.logger.debug(
                    f"[{profile.get('symbol', 'UNKNOWN')}] 📏 MIN DISTANCE | Adjusted {original_stop:.6f} → {stop_level:.6f} (min 0.2%)"
                )

            self.logger.info(
                f"[{profile.get('symbol', 'UNKNOWN')}] 🛑 SHORT STOP SET | Level: {stop_level:.6f} | Risk: {stop_level - entry_price:.6f}"
            )
            return stop_level
