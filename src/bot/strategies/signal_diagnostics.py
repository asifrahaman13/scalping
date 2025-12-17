"""
Signal diagnostics tool to understand why signals are not being generated.
"""

import pandas as pd
from typing import Dict, Optional
import logging

from bot.strategies.aggressive_scalping import AggressiveScalpingStrategy


class SignalDiagnostics:
    """Diagnostic tool to analyze why signals are not generated."""

    def __init__(
        self,
        strategy: AggressiveScalpingStrategy,
        logger: Optional[logging.Logger] = None,
    ):
        self.strategy = strategy
        self.logger = logger or logging.getLogger(__name__)

    def analyze_signal_rejection(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Analyze why a signal was rejected and provide detailed diagnostics.

        Returns:
            Dict with detailed analysis of each condition
        """
        diagnostics = {
            "symbol": symbol,
            "passed_conditions": [],
            "failed_conditions": [],
            "recommendations": [],
        }

        # Step 1: Market State
        market_state = self.strategy.analyze_market_state(df_5m, df_1m, df_profile)

        if not market_state["is_imbalanced"]:
            current_price = df_5m.iloc[-1]["close"]
            profile = market_state.get("profile", {})
            val_low = profile.get("value_area_low", current_price)
            val_high = profile.get("value_area_high", current_price)

            diagnostics["failed_conditions"].append(
                {
                    "step": "Market State",
                    "reason": "Market is BALANCED",
                    "details": {
                        "current_price": current_price,
                        "value_area_low": val_low,
                        "value_area_high": val_high,
                        "price_in_va": val_low <= current_price <= val_high,
                        "distance_from_va_low": abs(current_price - val_low)
                        / val_low
                        * 100,
                        "distance_from_va_high": abs(current_price - val_high)
                        / val_high
                        * 100,
                    },
                }
            )
            diagnostics["recommendations"].append(
                "Wait for price to move outside value area (out of balance condition)"
            )
            return diagnostics

        diagnostics["passed_conditions"].append("Market State: OUT OF BALANCE ✅")

        # Step 2: Direction
        direction = market_state["direction"]
        if not direction:
            diagnostics["failed_conditions"].append(
                {
                    "step": "Direction",
                    "reason": "No clear direction",
                    "details": {"confidence": market_state["confidence"]},
                }
            )
            return diagnostics

        diagnostics["passed_conditions"].append(f"Direction: {direction.upper()} ✅")

        # Step 3: Entry Location
        location = self.strategy.find_entry_location(
            df_5m, direction, market_state["profile"], df_profile
        )
        if not location["entry_price"]:
            diagnostics["failed_conditions"].append(
                {
                    "step": "Entry Location",
                    "reason": "No valid entry location",
                    "details": {
                        "lvns_count": len(location.get("lvns", [])),
                        "poc": location.get("poc"),
                        "value_area": location.get("value_area"),
                    },
                }
            )
            diagnostics["recommendations"].append(
                "No Low Volume Nodes (LVNs) found. Consider adjusting profile_window or profile_bins."
            )
            return diagnostics

        diagnostics["passed_conditions"].append(
            f"Entry Location: Found @ {location['entry_price']:.4f} ✅"
        )

        # Step 4: Breakout Detection
        breakout = self.strategy.detect_breakout(df_5m, direction)
        if not breakout["has_breakout"]:
            latest = df_5m.iloc[-1]
            recent = df_5m.tail(10)
            avg_candle_size = abs(recent["close"] - recent["open"]).mean()
            current_candle_size = abs(latest["close"] - latest["open"])
            avg_volume = recent["volume"].mean()
            volume_ratio = latest["volume"] / avg_volume if avg_volume > 0 else 0
            size_ratio = (
                current_candle_size / avg_candle_size if avg_candle_size > 0 else 0
            )

            diagnostics["failed_conditions"].append(
                {
                    "step": "Breakout Detection",
                    "reason": "No breakout candle detected",
                    "details": {
                        "direction": direction,
                        "current_candle_size": current_candle_size,
                        "avg_candle_size": avg_candle_size,
                        "size_ratio": size_ratio,
                        "required_size_ratio": 1.5,
                        "current_volume": latest["volume"],
                        "avg_volume": avg_volume,
                        "volume_ratio": volume_ratio,
                        "required_volume_ratio": 1.5,
                        "candle_direction_correct": (
                            (direction == "long" and latest["close"] > latest["open"])
                            or (
                                direction == "short"
                                and latest["close"] < latest["open"]
                            )
                        ),
                    },
                }
            )
            diagnostics["recommendations"].append(
                f"Need stronger breakout: candle size {size_ratio:.2f}x (need >1.5x) and volume {volume_ratio:.2f}x (need >1.5x)"
            )
            return diagnostics

        diagnostics["passed_conditions"].append(
            f"Breakout: Detected @ {breakout['breakout_price']:.4f} ✅"
        )

        # Step 5: Aggression Trigger
        session = self.strategy._get_current_session()
        trigger = self.strategy.check_aggression_trigger(df_1m, direction, session)
        if not trigger["has_trigger"]:
            aggression = trigger.get("aggression", {})
            diagnostics["failed_conditions"].append(
                {
                    "step": "Aggression Trigger",
                    "reason": "No aggression (big orders) detected",
                    "details": {
                        "direction": direction,
                        "session": session,
                        "buy_aggression": aggression.get("buy_aggression", False),
                        "sell_aggression": aggression.get("sell_aggression", False),
                        "buy_count": aggression.get("buy_count", 0),
                        "sell_count": aggression.get("sell_count", 0),
                        "aggression_level": aggression.get("aggression_level", 0),
                        "big_orders": len(aggression.get("big_orders", [])),
                    },
                }
            )
            diagnostics["recommendations"].append(
                f"Need big orders ({self.strategy.order_flow.new_york_filter if session == 'new_york' else self.strategy.order_flow.london_filter}+ contracts) "
                f"on 1-minute timeframe. Current: buy={aggression.get('buy_count', 0)}, sell={aggression.get('sell_count', 0)}"
            )
            return diagnostics

        diagnostics["passed_conditions"].append("Aggression Trigger: Detected ✅")

        # Step 6: Confidence Check
        final_confidence = (
            market_state["confidence"] * 0.3
            + breakout["confidence"] * 0.3
            + trigger["confidence"] * 0.4
        )

        if final_confidence < self.strategy.min_confidence:
            diagnostics["failed_conditions"].append(
                {
                    "step": "Confidence Threshold",
                    "reason": f"Confidence {final_confidence:.2f} below minimum {self.strategy.min_confidence}",
                    "details": {
                        "final_confidence": final_confidence,
                        "min_confidence": self.strategy.min_confidence,
                        "market_state_confidence": market_state["confidence"],
                        "breakout_confidence": breakout["confidence"],
                        "trigger_confidence": trigger["confidence"],
                    },
                }
            )
            diagnostics["recommendations"].append(
                f"Consider lowering min_confidence from {self.strategy.min_confidence} to {final_confidence:.2f} "
                f"or wait for stronger signals"
            )
            return diagnostics

        diagnostics["passed_conditions"].append(
            f"Confidence: {final_confidence:.2f} ✅"
        )
        diagnostics["recommendations"].append(
            "✅ ALL CONDITIONS MET - Signal should be generated!"
        )

        return diagnostics

    def print_diagnostics(self, diagnostics: Dict[str, any]) -> None:  # pyright: ignore[reportGeneralTypeIssues]
        """Print formatted diagnostics."""
        symbol = diagnostics["symbol"]
        print(f"\n{'=' * 70}")
        print(f"SIGNAL DIAGNOSTICS: {symbol}")
        print(f"{'=' * 70}")

        if diagnostics["passed_conditions"]:
            print("\n✅ PASSED CONDITIONS:")
            for condition in diagnostics["passed_conditions"]:
                print(f"  • {condition}")

        if diagnostics["failed_conditions"]:
            print("\n❌ FAILED CONDITIONS:")
            for failure in diagnostics["failed_conditions"]:
                print(f"\n  Step: {failure['step']}")
                print(f"  Reason: {failure['reason']}")
                if "details" in failure:
                    print("  Details:")
                    for key, value in failure["details"].items():
                        if isinstance(value, float):
                            print(f"    {key}: {value:.4f}")
                        else:
                            print(f"    {key}: {value}")

        if diagnostics["recommendations"]:
            print("\n💡 RECOMMENDATIONS:")
            for rec in diagnostics["recommendations"]:
                print(f"  • {rec}")

        print(f"{'=' * 70}\n")
