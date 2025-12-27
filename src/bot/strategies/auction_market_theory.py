"""
Auction Market Theory Strategy

Pure Auction Market Theory implementation based on J. Peter Steidlmayer's principles:

1. Markets alternate between BALANCE (fair auction) and IMBALANCE (unfair auction)
2. INITIATIVE moves create imbalance, RESPONSIVE moves restore balance
3. Trade at the edges of VALUE AREAS where imbalance occurs
4. Use market STRUCTURE to identify high-probability setups
5. Follow the auction process: Opening → Balance → Imbalance → Balance

Key Concepts:
- Fair Auction: Balanced market with no clear direction
- Unfair Auction: Imbalanced market with clear directional bias
- Value Area: Price range containing 70% of volume (where auctions are fair)
- Initiative: Aggressive directional moves creating imbalance
- Responsive: Defensive moves restoring balance

Trading Edges:
1. Initiative at value area edges (breakouts)
2. Responsive fades back to value (mean reversion)
3. Structural breaks (higher highs, lower lows)
4. Auction exhaustion (end of initiative moves)
"""

import pandas as pd
from typing import Dict, Optional, List
from datetime import datetime, timezone
import logging
import numpy as np

from bot.core.price_cache import get_price_cache
from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.order_flow import OrderFlowAnalyzer


class AuctionMarketTheoryStrategy:
    """
    Pure Auction Market Theory Strategy Implementation

    Focuses on:
    1. Market state: Balance vs Imbalance
    2. Auction type: Fair vs Unfair
    3. Initiative detection: Directional bias
    4. Value area edges: High-probability zones
    5. Structural analysis: Market framework
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        # Get AMT strategy config
        self.logger.debug(f"AMT Strategy received config keys: {list(config.keys()) if config else 'None'}")
        amt_config = config.get("strategy", {}).get("auction_market_theory", {})
        self.logger.debug(f"AMT config found: {bool(amt_config)} - keys: {list(amt_config.keys()) if amt_config else 'None'}")

        if not amt_config:
            amt_config = {}  # Ensure we have a dict even if config is missing
            self.logger.warning("⚠️ AMT config not found in config['strategy']['auction_market_theory'], using defaults")

        # Core AMT parameters
        self.enabled = amt_config.get("enabled", False)
        self.auction_timeframe = amt_config.get("auction_timeframe", "5m")
        self.execution_timeframe = amt_config.get("execution_timeframe", "1m")

        # AMT requires LONG timeframes for proper initiative detection
        # Cannot assume any imbalance = initiative (too aggressive)
        # Need 14+ hours to distinguish true directional initiative from noise
        # 14 hours * 12 candles/hour = 168 candles for comprehensive analysis
        self.analysis_candles = amt_config.get("analysis_candles", 168)  # 14 hours default
        self.execution_candles = amt_config.get("execution_candles", 60)

        # Add analysis_timeframe attribute for compatibility with main bot
        self.analysis_timeframe = self.auction_timeframe

        # Add profile_timeframe attribute for compatibility with main bot
        self.profile_timeframe = self.auction_timeframe

        # Market state detection
        self.balance_threshold = amt_config.get(
            "balance_threshold", 0.7
        )  # % of time in value area
        self.imbalance_sensitivity = amt_config.get(
            "imbalance_sensitivity", 0.3
        )  # Initiative detection
        self.value_area_buffer = amt_config.get(
            "value_area_buffer", 0.001
            )  # 0.1% buffer

        # Auction analysis
        self.fair_auction_min_candles = amt_config.get("fair_auction_min_candles", 5)
        self.unfair_auction_max_candles = amt_config.get(
            "unfair_auction_max_candles", 3
        )
        self.initiative_strength_threshold = amt_config.get(
            "initiative_strength_threshold", 1.5
        )

        # Risk management (from main config)
        risk_config = config.get("risk_management", {})
        self.stop_loss_percent = risk_config.get("stop_loss_percent", 0.010)
        self.take_profit_percent = risk_config.get("take_profit_percent", 0.008)
        self.risk_reward_ratio = risk_config.get("risk_reward_ratio", 0.7)
        self.min_confidence = amt_config.get("min_confidence", 0.75)

        # Volume profile setup
        self.volume_profile = VolumeProfile(
            window=self.analysis_candles,  # Use same 14-hour timeframe as AMT analysis
            bins=amt_config.get("profile_bins", 50),
            value_area_ratio=amt_config.get("value_area_ratio", 0.7),
            lvn_threshold_ratio=amt_config.get("lvn_threshold_ratio", 0.45),
            logger=self.logger,
        )

        # Order flow analyzer
        self.order_flow = OrderFlowAnalyzer(
            london_filter=amt_config.get("london_filter", 18),
            new_york_filter=amt_config.get("new_york_filter", 28),
            bid_defense_multiplier=amt_config.get("bid_defense_multiplier", 2.5),
            ask_defense_multiplier=amt_config.get("ask_defense_multiplier", 2.5),
            logger=self.logger,
        )

        # Trading edges (can enable/disable specific AMT setups)
        self.enable_initiative_breakouts = amt_config.get(
            "enable_initiative_breakouts", True
        )
        self.enable_responsive_fades = amt_config.get("enable_responsive_fades", True)
        self.enable_structural_breaks = amt_config.get("enable_structural_breaks", True)
        self.enable_auction_exhaustion = amt_config.get(
            "enable_auction_exhaustion", False
        )

        # Debug: Log the attribute values to ensure they're set
        self.logger.debug(f"AMT Config loaded - Initiative: {self.enable_initiative_breakouts}, Responsive: {self.enable_responsive_fades}, Structural: {self.enable_structural_breaks}, Exhaustion: {self.enable_auction_exhaustion}")

        self.logger.info(
            f"🎯 Auction Market Theory Strategy initialized | Analysis timeframe: {self.analysis_candles} candles (~{self.analysis_candles // 12} hours for comprehensive initiative detection)"
        )

    # -------------------------------------------------------------------
    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """
        Initialize pivot points for the strategy.
        AMT doesn't use pivot points, so this is a no-op.
        """
        self.logger.debug(
            "AMT: Pivot points initialization skipped (not needed for auction theory)"
        )
        pass

    # -------------------------------------------------------------------
    async def generate_signal(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        current_price: Optional[float] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Main AMT signal generation following auction theory principles
        """
        if not self.enabled:
            return None

        self.logger.info(
            f"[{symbol}] 🔍 STARTING AMT ANALYSIS | Price: {current_price} | 5m candles: {len(df_5m)} | Analysis timeframe: ~{len(df_5m) // 12} hours"
        )
        self.logger.debug(
            f"[{symbol}] 📊 Data validation - 5m shape: {df_5m.shape} | 1m shape: {df_1m.shape} | 5m range: {df_5m.index[0] if len(df_5m) > 0 else 'empty'} to {df_5m.index[-1] if len(df_5m) > 0 else 'empty'}"
        )

        # Validate data
        if len(df_5m) < 10:
            self.logger.warning(
                f"[{symbol}] ❌ INSUFFICIENT DATA | Need ≥10 5m candles, got {len(df_5m)}"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Data validation passed | Proceeding to price acquisition"
        )

        # Try to get real-time price from cache
        self.logger.debug(
            f"[{symbol}] 🔄 Attempting to fetch real-time price from cache"
        )
        price_cache = get_price_cache()
        cached_price = await price_cache.get_price(symbol)
        self.logger.debug(f"[{symbol}] 📊 Cache lookup result: {cached_price}")

        if cached_price is not None:
            current_price = cached_price
            self.logger.info(
                f"[{symbol}] ✅ REAL-TIME PRICE ACQUIRED | Price: {current_price}"
            )
        else:
            # Use current price if available, otherwise fall back to last 1m close
            if not current_price:
                fallback_price = float(df_1m.iloc[-1]["close"])
                current_price = fallback_price
                self.logger.info(
                    f"[{symbol}] 📊 FALLBACK PRICE USED | Last 1m close: {current_price} | Cache was empty"
                )
            else:
                self.logger.debug(
                    f"[{symbol}] 📊 Using provided current price: {current_price}"
                )

        # Ensure current_price is not None at this point
        assert current_price is not None, f"[{symbol}] Current price should not be None"

        # 1. Build auction context (volume profile)
        auction_context = self._build_auction_context(df_5m, symbol)
        if not auction_context:
            self.logger.warning(
                f"[{symbol}] ❌ NO AUCTION CONTEXT | Cannot build volume profile"
            )
            return None

        poc = auction_context["poc"]
        vah = auction_context["value_area_high"]
        val = auction_context["value_area_low"]

        self.logger.info(
            f"[{symbol}] 📊 AUCTION CONTEXT | POC: {poc:.6f} | VA: [{val:.6f}, {vah:.6f}]"
        )

        # 2. Analyze current market state (Balance vs Imbalance)
        market_state = self._analyze_market_state(df_5m, auction_context, symbol)
        self.logger.info(
            f"[{symbol}] 📈 MARKET STATE | {market_state['state'].upper()} | Initiative: {market_state['initiative_direction']} | Strength: {market_state['initiative_strength']:.2f}"
        )

        # 3. Determine auction type (Fair vs Unfair)
        auction_type = self._classify_auction_type(market_state, symbol)
        self.logger.info(
            f"[{symbol}] 🎯 AUCTION TYPE | {auction_type['type'].upper()} | Confidence: {auction_type['confidence']:.2f}"
        )

        # 4. Scan for AMT trading edges
        trading_setup = self._scan_trading_edges(
            symbol,
            df_5m,
            df_1m,
            current_price,
            market_state,
            auction_type,
            auction_context,
        )

        if not trading_setup:
            self.logger.info(
                f"[{symbol}] ❌ NO AMT SETUP | No valid auction-based trading edge found"
            )
            return None

        self.logger.info(
            f"[{symbol}] ✅ AMT SETUP FOUND | {trading_setup['setup_type'].upper()} | Direction: {trading_setup['direction']} | Confidence: {trading_setup['confidence']:.2f}"
        )

        # 5. Calculate entry, stop, and target using AMT principles
        entry_price = current_price
        self.logger.debug(
            f"[{symbol}] 🎯 ENTRY CALCULATION | Using current price: {entry_price:.6f}"
        )

        stop_loss = self._calculate_amt_stop(
            entry_price, trading_setup, auction_context
        )
        take_profit = self._calculate_amt_target(
            entry_price, trading_setup, auction_context
        )

        self.logger.info(
            f"[{symbol}] 🎯 POSITION LEVELS | Entry: {entry_price:.6f} | Stop: {stop_loss:.6f} | Target: {take_profit:.6f}"
        )

        # 6. Risk validation
        risk_amount = abs(entry_price - stop_loss)
        reward_amount = abs(entry_price - take_profit)
        risk_reward = reward_amount / risk_amount if risk_amount > 0 else 0

        risk_pct = (risk_amount / entry_price) * 100
        reward_pct = (reward_amount / entry_price) * 100

        self.logger.info(
            f"[{symbol}] 📊 RISK METRICS | Risk: {risk_amount:.6f} ({risk_pct:.2f}%) | Reward: {reward_amount:.6f} ({reward_pct:.2f}%) | R:R: {risk_reward:.2f} | Required: ≥{self.risk_reward_ratio}"
        )

        if risk_reward < self.risk_reward_ratio:
            self.logger.warning(
                f"[{symbol}] ❌ RISK FILTER FAILED | R:R {risk_reward:.2f} < {self.risk_reward_ratio:.2f} minimum | Setup rejected"
            )
            return None

        self.logger.info(
            f"[{symbol}] ✅ RISK VALIDATION PASSED | R:R {risk_reward:.2f} meets minimum requirement"
        )

        # 7. Final signal construction
        signal = {
            "symbol": symbol,
            "side": trading_setup["direction"],
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "confidence": trading_setup["confidence"],
            "signal_type": "auction_market_theory",
            "timestamp": datetime.now(timezone.utc),
            "context": {
                "auction_type": auction_type["type"],
                "market_state": market_state["state"],
                "setup_type": trading_setup["setup_type"],
                "poc": poc,
                "vah": vah,
                "val": val,
                "initiative_strength": market_state["initiative_strength"],
                "risk_reward": risk_reward,
                "setup_context": trading_setup.get("context", ""),
                "debug_info": {
                    "balance_ratio": market_state["balance_ratio"],
                    "auction_confidence": auction_type["confidence"],
                    "initiative_direction": market_state["initiative_direction"],
                    "lvn_count": len(auction_context.get("lvns", [])),
                },
            },
        }

        self.logger.info(
            f"[{symbol}] 🚀 AMT SIGNAL GENERATED | {trading_setup['direction'].upper()} @ {entry_price:.6f} | Setup: {trading_setup['setup_type']} | Confidence: {trading_setup['confidence']:.2f}"
        )
        self.logger.debug(
            f"[{symbol}] 📋 SIGNAL DETAILS | SL: {stop_loss:.6f} | TP: {take_profit:.6f} | R:R: {risk_reward:.2f} | Auction: {auction_type['type']} | State: {market_state['state']}"
        )
        return signal

    # -------------------------------------------------------------------
    def _build_auction_context(
        self, df_5m: pd.DataFrame, symbol: str
    ) -> Optional[dict]:
        """Build the auction context using volume profile analysis"""
        try:
            self.logger.debug(
                f"[{symbol}] 🏗️ BUILDING AUCTION CONTEXT | Using {self.analysis_candles} recent candles"
            )

            # Use recent data for auction context
            recent_data = df_5m.tail(self.analysis_candles)
            self.logger.debug(
                f"[{symbol}] 📊 Profile data prepared | Shape: {recent_data.shape} | Time range: {recent_data.index[0]} to {recent_data.index[-1]}"
            )

            profile = self.volume_profile.compute(recent_data)
            self.logger.debug(
                f"[{symbol}] 🔍 Volume profile computation result: {profile is not None}"
            )

            if not profile:
                self.logger.warning(
                    f"[{symbol}] ❌ PROFILE COMPUTATION FAILED | Volume profile returned None"
                )
                return None

            # Extract and log key profile metrics
            poc = profile["poc"]
            vah = profile["value_area_high"]
            val = profile["value_area_low"]
            lvns = profile.get("lvns", [])

            self.logger.info(
                f"[{symbol}] 📈 PROFILE METRICS | POC: {poc:.6f} | VA: [{val:.6f}, {vah:.6f}] | VA Width: {(vah - val) / poc * 100:.2f}% | LVNs: {len(lvns)}"
            )
            self.logger.debug(
                f"[{symbol}] 📊 LVN Details: {[f'{lvn:.6f}' for lvn in lvns[:5]]}{'...' if len(lvns) > 5 else ''}"
            )

            context = {
                "poc": poc,
                "value_area_high": vah,
                "value_area_low": val,
                "lvns": lvns,
            }

            self.logger.debug(f"[{symbol}] ✅ Auction context built successfully")
            return context

        except Exception as e:
            self.logger.error(
                f"[{symbol}] ❌ AUCTION CONTEXT BUILD ERROR | {str(e)} | Type: {type(e).__name__}"
            )
            self.logger.debug(f"[{symbol}] 🔍 Error details", exc_info=True)
            return None

    # -------------------------------------------------------------------
    def _analyze_market_state(
        self, df_5m: pd.DataFrame, auction_context: dict, symbol: str
    ) -> dict:
        """
        Analyze current market state: Balance vs Imbalance

        AMT Core Concept: Markets alternate between periods of balance and imbalance
        - Balance: Fair auction, price oscillating within value area
        - Imbalance: Unfair auction, price trending outside value area
        """
        self.logger.debug(
            f"[{symbol}] 🔍 ANALYZING MARKET STATE | Checking {len(df_5m)} total candles"
        )

        # Get value area boundaries for balance analysis
        vah = auction_context["value_area_high"]
        val = auction_context["value_area_low"]
        poc = auction_context["poc"]

        self.logger.debug(
            f"[{symbol}] 📊 Value Area Context | VA: [{val:.6f}, {vah:.6f}] | POC: {poc:.6f} | VA Width: {(vah - val) / poc * 100:.2f}%"
        )

        # Analyze recent candles for balance characteristics
        recent_candles = df_5m.tail(10)
        self.logger.debug(
            f"[{symbol}] 📈 Analyzing {len(recent_candles)} recent candles for balance patterns"
        )

        balance_count = 0
        directional_moves = []
        balance_details = []

        for i, (_, candle) in enumerate(recent_candles.iterrows()):
            close = candle["close"]
            high = candle["high"]
            low = candle["low"]
            open_price = candle["open"]

            # Check if candle is within value area (balance)
            in_value_area = val <= close <= vah
            if in_value_area:
                balance_count += 1

            # Track directional initiative
            body_size = abs(close - open_price)
            if body_size > 0:
                direction = 1 if close > open_price else -1
                strength_pct = (body_size / abs(open_price)) * 100  # % move
                directional_moves.append((direction, strength_pct))

            balance_details.append(
                {
                    "candle": i + 1,
                    "close": close,
                    "in_va": in_value_area,
                    "body_size": body_size,
                    "direction": "bull" if close > open_price else "bear",
                }
            )

        # Calculate balance ratio
        balance_ratio = balance_count / len(recent_candles)
        self.logger.debug(
            f"[{symbol}] 📊 Balance Analysis | {balance_count}/{len(recent_candles)} = {balance_ratio:.2f} | Threshold: {self.balance_threshold}"
        )

        # Detect directional initiative
        initiative_direction = "neutral"
        initiative_strength = 0.0

        if directional_moves:
            # Check for consistent directional bias (initiative)
            directions = [d for d, _ in directional_moves]
            strengths = [s for _, s in directional_moves]

            positive_moves = sum(1 for d in directions if d > 0)
            negative_moves = sum(1 for d in directions if d < 0)
            total_moves = len(directions)

            self.logger.debug(
                f"[{symbol}] 🎯 Initiative Analysis | Bull moves: {positive_moves} | Bear moves: {negative_moves} | Total: {total_moves}"
            )

            # Determine initiative direction and strength
            if positive_moves > negative_moves:
                initiative_direction = "bullish"
                initiative_strength = positive_moves / total_moves
            elif negative_moves > positive_moves:
                initiative_direction = "bearish"
                initiative_strength = negative_moves / total_moves
            else:
                initiative_direction = "neutral"
                initiative_strength = 0.5  # Equal moves

            avg_strength = sum(strengths) / len(strengths)
            self.logger.debug(
                f"[{symbol}] 📈 Initiative Metrics | Direction: {initiative_direction} | Strength: {initiative_strength:.2f} | Avg Move: {avg_strength:.2f}%"
            )

            # Determine market state based on initiative strength
            imbalance_threshold = self.imbalance_sensitivity
            if initiative_strength >= imbalance_threshold:
                market_state = "imbalance"
                self.logger.debug(
                    f"[{symbol}] 🌪️ MARKET IMBALANCE DETECTED | Strength {initiative_strength:.2f} ≥ {imbalance_threshold}"
                )

                # Refine direction for very strong initiative
                if initiative_strength > 0.6:
                    self.logger.debug(
                        f"[{symbol}] 💪 STRONG INITIATIVE | Maintaining {initiative_direction} direction"
                    )
                else:
                    initiative_direction = "neutral"
                    self.logger.debug(
                        f"[{symbol}] 🤔 WEAK INITIATIVE | Setting direction to neutral"
                    )
            else:
                market_state = "balance"
                initiative_direction = "neutral"
                self.logger.debug(
                    f"[{symbol}] ⚖️ MARKET BALANCE DETECTED | Strength {initiative_strength:.2f} < {imbalance_threshold}"
                )
        else:
            market_state = "balance"
            self.logger.debug(
                f"[{symbol}] 📊 NO DIRECTIONAL MOVES | Defaulting to balance state"
            )

        result = {
            "state": market_state,
            "balance_ratio": balance_ratio,
            "initiative_direction": initiative_direction,
            "initiative_strength": initiative_strength,
            "balance_count": balance_count,
            "total_candles": len(recent_candles),
        }

        self.logger.info(
            f"[{symbol}] 📋 MARKET STATE SUMMARY | State: {market_state.upper()} | Balance: {balance_ratio:.2f} | Initiative: {initiative_direction} ({initiative_strength:.2f})"
        )
        return result

    # -------------------------------------------------------------------
    def _classify_auction_type(self, market_state: dict, symbol: str) -> dict:
        """
        Classify the current auction type: Fair vs Unfair

        AMT Concept:
        - Fair Auction: Balanced market, no clear directional edge
        - Unfair Auction: Imbalanced market, clear directional opportunity
        """
        self.logger.debug(
            f"[{symbol}] 🎯 CLASSIFYING AUCTION TYPE | Market State: {market_state['state']}"
        )

        if market_state["state"] == "balance":
            auction_type = "fair"
            raw_confidence = market_state["balance_ratio"] / self.balance_threshold
            confidence = min(1.0, raw_confidence)
            self.logger.debug(
                f"[{symbol}] ⚖️ FAIR AUCTION | Balance ratio: {market_state['balance_ratio']:.2f} | Threshold: {self.balance_threshold} | Confidence: {confidence:.2f}"
            )
        else:
            auction_type = "unfair"
            raw_confidence = (
                market_state["initiative_strength"] / self.initiative_strength_threshold
            )
            confidence = min(1.0, raw_confidence)
            self.logger.debug(
                f"[{symbol}] 🌪️ UNFAIR AUCTION | Initiative strength: {market_state['initiative_strength']:.2f} | Threshold: {self.initiative_strength_threshold} | Confidence: {confidence:.2f}"
            )

        result = {
            "type": auction_type,
            "confidence": confidence,
            "market_state": market_state["state"],
        }

        self.logger.info(
            f"[{symbol}] 🏷️ AUCTION CLASSIFICATION | Type: {auction_type.upper()} | Confidence: {confidence:.2f} | Market State: {market_state['state']}"
        )
        return result

    # -------------------------------------------------------------------
    def _scan_trading_edges(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        current_price: float,
        market_state: dict,
        auction_type: dict,
        auction_context: dict,
    ) -> Optional[dict]:
        """
        Scan for AMT trading edges based on auction theory

        Four main AMT trading edges:
        1. Initiative Breakouts (unfair auctions)
        2. Responsive Fades (fair auctions)
        3. Structural Breaks (market structure)
        4. Auction Exhaustion (end of initiative)
        """
        self.logger.debug(
            f"[{symbol}] 🔍 SCANNING TRADING EDGES | Auction Type: {auction_type['type']} | Market State: {market_state['state']} | Price: {current_price:.6f}"
        )

        # 1. Initiative Breakouts (trade imbalance from value area edges)
        if self.enable_initiative_breakouts and auction_type["type"] == "unfair":
            self.logger.debug(
                f"[{symbol}] 🎯 Checking Initiative Breakout | Enabled: {self.enable_initiative_breakouts} | Unfair Auction: {auction_type['type'] == 'unfair'}"
            )
            setup = self._check_initiative_breakout(
                symbol, df_5m, df_1m, current_price, market_state, auction_context
            )
            if setup:
                self.logger.info(
                    f"[{symbol}] ✅ FOUND INITIATIVE BREAKOUT | Direction: {setup['direction']} | Confidence: {setup['confidence']}"
                )
                return setup
            else:
                self.logger.debug(f"[{symbol}] ❌ No Initiative Breakout found")
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Skipping Initiative Breakout | Enabled: {self.enable_initiative_breakouts} | Auction Type: {auction_type['type']}"
            )

        # 2. Responsive Fades (trade balance back to value area)
        if self.enable_responsive_fades and auction_type["type"] == "fair":
            self.logger.debug(
                f"[{symbol}] 🎯 Checking Responsive Fade | Enabled: {self.enable_responsive_fades} | Fair Auction: {auction_type['type'] == 'fair'}"
            )
            setup = self._check_responsive_fade(
                symbol, df_5m, current_price, market_state, auction_context
            )
            if setup:
                self.logger.info(
                    f"[{symbol}] ✅ FOUND RESPONSIVE FADE | Direction: {setup['direction']} | Confidence: {setup['confidence']}"
                )
                return setup
            else:
                self.logger.debug(f"[{symbol}] ❌ No Responsive Fade found")
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Skipping Responsive Fade | Enabled: {self.enable_responsive_fades} | Auction Type: {auction_type['type']}"
            )

        # 3. Structural Breaks (trade breaks of market structure)
        if self.enable_structural_breaks:
            self.logger.debug(
                f"[{symbol}] 🎯 Checking Structural Break | Enabled: {self.enable_structural_breaks}"
            )
            setup = self._check_structural_break(
                symbol, df_5m, current_price, auction_context
            )
            if setup:
                self.logger.info(
                    f"[{symbol}] ✅ FOUND STRUCTURAL BREAK | Direction: {setup['direction']} | Confidence: {setup['confidence']}"
                )
                return setup
            else:
                self.logger.debug(f"[{symbol}] ❌ No Structural Break found")
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Skipping Structural Break | Enabled: {self.enable_structural_breaks}"
            )

        # 4. Auction Exhaustion (trade end of initiative moves)
        if self.enable_auction_exhaustion and auction_type["type"] == "unfair":
            self.logger.debug(
                f"[{symbol}] 🎯 Checking Auction Exhaustion | Enabled: {self.enable_auction_exhaustion} | Unfair Auction: {auction_type['type'] == 'unfair'}"
            )
            setup = self._check_auction_exhaustion(
                symbol, df_5m, current_price, market_state
            )
            if setup:
                self.logger.info(
                    f"[{symbol}] ✅ FOUND AUCTION EXHAUSTION | Direction: {setup['direction']} | Confidence: {setup['confidence']}"
                )
                return setup
            else:
                self.logger.debug(f"[{symbol}] ❌ No Auction Exhaustion found")
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Skipping Auction Exhaustion | Enabled: {self.enable_auction_exhaustion} | Auction Type: {auction_type['type']}"
            )

        self.logger.info(
            f"[{symbol}] 🎯 NO VALID AMT SETUP FOUND | Scanned all enabled edges for {auction_type['type']} auction"
        )
        return None

    # -------------------------------------------------------------------
    def _check_initiative_breakout(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        current_price: float,
        market_state: dict,
        auction_context: dict,
    ) -> Optional[dict]:
        """
        AMT Edge 1: Initiative Breakouts

        Trade when market shows initiative breaking out of value area
        - Price breaks VA edge with strong directional move
        - Follow the initiative in unfair auctions
        """
        vah = auction_context["value_area_high"]
        val = auction_context["value_area_low"]

        self.logger.debug(
            f"[{symbol}] 🚀 CHECKING INITIATIVE BREAKOUT | Price: {current_price:.6f} | VA: [{val:.6f}, {vah:.6f}] | Initiative: {market_state['initiative_direction']} ({market_state['initiative_strength']:.2f})"
        )

        # Check for breakout above VAH
        price_above_vah = current_price > vah
        bullish_initiative = market_state["initiative_direction"] == "bullish"
        strong_initiative = (
            market_state["initiative_strength"] >= self.initiative_strength_threshold
        )

        self.logger.debug(
            f"[{symbol}] 📊 BULL BREAKOUT CHECK | Price > VAH: {price_above_vah} | Bullish Initiative: {bullish_initiative} | Strong Initiative: {strong_initiative} (≥{self.initiative_strength_threshold})"
        )

        if price_above_vah and bullish_initiative:
            if strong_initiative:
                distance_above = ((current_price - vah) / vah) * 100
                confidence = min(1.0, market_state["initiative_strength"])
                self.logger.info(
                    f"[{symbol}] 🎯 BULLISH BREAKOUT CONFIRMED | Distance above VAH: {distance_above:.2f}% | Confidence: {confidence:.2f}"
                )
                return {
                    "setup_type": "initiative_breakout",
                    "direction": "long",
                    "confidence": confidence,
                    "trigger_price": current_price,
                    "context": f"bullish_breakout_{distance_above:.1f}%_above_vah",
                }
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ Weak bullish initiative | Strength {market_state['initiative_strength']:.2f} < {self.initiative_strength_threshold}"
                )

        # Check for breakout below VAL
        price_below_val = current_price < val
        bearish_initiative = market_state["initiative_direction"] == "bearish"

        self.logger.debug(
            f"[{symbol}] 📊 BEAR BREAKOUT CHECK | Price < VAL: {price_below_val} | Bearish Initiative: {bearish_initiative} | Strong Initiative: {strong_initiative}"
        )

        if price_below_val and bearish_initiative:
            if strong_initiative:
                distance_below = ((val - current_price) / val) * 100
                confidence = min(1.0, market_state["initiative_strength"])
                self.logger.info(
                    f"[{symbol}] 🎯 BEARISH BREAKOUT CONFIRMED | Distance below VAL: {distance_below:.2f}% | Confidence: {confidence:.2f}"
                )
                return {
                    "setup_type": "initiative_breakout",
                    "direction": "short",
                    "confidence": confidence,
                    "trigger_price": current_price,
                    "context": f"bearish_breakout_{distance_below:.1f}%_below_val",
                }
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ Weak bearish initiative | Strength {market_state['initiative_strength']:.2f} < {self.initiative_strength_threshold}"
                )

        self.logger.debug(
            f"[{symbol}] ❌ NO INITIATIVE BREAKOUT | Conditions not met for breakout setup"
        )
        return None

    # -------------------------------------------------------------------
    def _check_responsive_fade(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        current_price: float,
        market_state: dict,
        auction_context: dict,
    ) -> Optional[dict]:
        """
        AMT Edge 2: Responsive Fades

        Trade responsive moves back into value area during fair auctions
        - Price rejects outside VA and fades back to value
        - Counter-trend in balanced markets
        """
        vah = auction_context["value_area_high"]
        val = auction_context["value_area_low"]

        # Check for rejection above VAH fading back to value
        if current_price <= vah + (vah * self.value_area_buffer):
            # Look for recent rejection above VAH
            recent_high = df_5m["high"].tail(3).max()
            if recent_high > vah and current_price <= vah:
                self.logger.debug(
                    f"[{symbol}] 🎯 RESPONSIVE FADE | Rejected above VAH {vah:.6f}, fading back to value"
                )
                return {
                    "setup_type": "responsive_fade",
                    "direction": "short",
                    "confidence": 0.75,
                    "trigger_price": current_price,
                    "context": "fade_from_above_vah",
                }

        # Check for rejection below VAL fading back to value
        elif current_price >= val - (val * self.value_area_buffer):
            # Look for recent rejection below VAL
            recent_low = df_5m["low"].tail(3).min()
            if recent_low < val and current_price >= val:
                self.logger.debug(
                    f"[{symbol}] 🎯 RESPONSIVE FADE | Rejected below VAL {val:.6f}, fading back to value"
                )
                return {
                    "setup_type": "responsive_fade",
                    "direction": "long",
                    "confidence": 0.75,
                    "trigger_price": current_price,
                    "context": "fade_from_below_val",
                }

        return None

    # -------------------------------------------------------------------
    def _check_structural_break(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        current_price: float,
        auction_context: dict,
    ) -> Optional[dict]:
        """
        AMT Edge 3: Structural Breaks

        Trade breaks of market structure (higher highs, lower lows)
        - Higher high above previous swing = bullish structure
        - Lower low below previous swing = bearish structure
        """
        # Analyze recent swings
        recent_highs = df_5m["high"].tail(10)
        recent_lows = df_5m["low"].tail(10)

        # Find swing points
        swing_high = recent_highs.max()
        swing_low = recent_lows.min()

        # Check for higher high (bullish structure break)
        if current_price > swing_high:
            self.logger.debug(
                f"[{symbol}] 🎯 STRUCTURAL BREAK | Higher high above swing {swing_high:.6f}"
            )
            return {
                "setup_type": "structural_break",
                "direction": "long",
                "confidence": 0.8,
                "trigger_price": current_price,
                "context": "higher_high_break",
            }

        # Check for lower low (bearish structure break)
        elif current_price < swing_low:
            self.logger.debug(
                f"[{symbol}] 🎯 STRUCTURAL BREAK | Lower low below swing {swing_low:.6f}"
            )
            return {
                "setup_type": "structural_break",
                "direction": "short",
                "confidence": 0.8,
                "trigger_price": current_price,
                "context": "lower_low_break",
            }

        return None

    # -------------------------------------------------------------------
    def _check_auction_exhaustion(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        current_price: float,
        market_state: dict,
    ) -> Optional[dict]:
        """
        AMT Edge 4: Auction Exhaustion

        Trade when directional initiative shows signs of exhaustion
        - Strong initiative followed by weakening momentum
        - Potential reversal at initiative extremes
        """
        # Look for weakening momentum after strong initiative
        recent_candles = df_5m.tail(5)
        body_sizes = []

        for _, candle in recent_candles.iterrows():
            body_size = abs(candle["close"] - candle["open"])
            if body_size > 0:
                body_sizes.append(body_size)

        if len(body_sizes) >= 3:
            # Check if momentum is weakening (smaller recent bodies)
            recent_avg = np.mean(body_sizes[-2:])  # Last 2 candles
            earlier_avg = np.mean(body_sizes[:-2])  # Earlier candles

            if earlier_avg > 0 and recent_avg / earlier_avg < 0.7:  # 30% weakening
                direction = (
                    "short"
                    if market_state["initiative_direction"] == "bullish"
                    else "long"
                )
                self.logger.debug(
                    f"[{symbol}] 🎯 AUCTION EXHAUSTION | Momentum weakening, potential {direction} reversal"
                )
                return {
                    "setup_type": "auction_exhaustion",
                    "direction": direction,
                    "confidence": 0.7,
                    "trigger_price": current_price,
                    "context": "momentum_exhaustion",
                }

        return None

    # -------------------------------------------------------------------
    def _calculate_amt_stop(
        self,
        entry_price: float,
        trading_setup: dict,
        auction_context: dict,
    ) -> float:
        """
        Calculate AMT-based stop loss

        AMT Principle: Stops based on auction structure, not arbitrary percentages
        """
        poc = auction_context["poc"]
        vah = auction_context["value_area_high"]
        val = auction_context["value_area_low"]
        lvns = auction_context.get("lvns", [])

        setup_type = trading_setup["setup_type"]
        direction = trading_setup["direction"]

        if direction == "long":
            # Long stops: Below recent structure or LVN levels
            if setup_type == "responsive_fade":
                # Stop below recent low in fade setup
                stop_level = val * 0.998  # Slightly below VAL
            elif setup_type == "structural_break":
                # Stop below recent swing low
                stop_level = val * 0.995  # More conservative for structure breaks
            else:
                # Use LVN or VAL as stop
                if lvns:
                    valid_lvns = [lvn for lvn in lvns if lvn < entry_price]
                    stop_level = max(valid_lvns) if valid_lvns else val * 0.998
                else:
                    stop_level = val * 0.998

        else:  # direction == "short"
            # Short stops: Above recent structure or LVN levels
            if setup_type == "responsive_fade":
                # Stop above recent high in fade setup
                stop_level = vah * 1.002  # Slightly above VAH
            elif setup_type == "structural_break":
                # Stop above recent swing high
                stop_level = vah * 1.005  # More conservative for structure breaks
            else:
                # Use LVN or VAH as stop
                if lvns:
                    valid_lvns = [lvn for lvn in lvns if lvn > entry_price]
                    stop_level = min(valid_lvns) if valid_lvns else vah * 1.002
                else:
                    stop_level = vah * 1.002

        # Ensure minimum stop distance
        min_stop_distance = entry_price * 0.005  # 0.5% minimum
        if direction == "long" and entry_price - stop_level < min_stop_distance:
            stop_level = entry_price - min_stop_distance
        elif direction == "short" and stop_level - entry_price < min_stop_distance:
            stop_level = entry_price + min_stop_distance

        return stop_level

    # -------------------------------------------------------------------
    def _calculate_amt_target(
        self,
        entry_price: float,
        trading_setup: dict,
        auction_context: dict,
    ) -> float:
        """
        Calculate AMT-based take profit target

        AMT Principle: Targets based on auction objectives (POC, value area edges)
        """
        poc = auction_context["poc"]
        vah = auction_context["value_area_high"]
        val = auction_context["value_area_low"]

        setup_type = trading_setup["setup_type"]
        direction = trading_setup["direction"]

        if direction == "long":
            if setup_type == "initiative_breakout":
                # Target POC or next resistance
                target = poc
            elif setup_type == "responsive_fade":
                # Target middle of value area
                target = (poc + vah) / 2
            elif setup_type == "structural_break":
                # Target previous high or extended objective
                target = vah * 1.01  # Slightly above VAH
            else:
                target = poc

        else:  # direction == "short"
            if setup_type == "initiative_breakout":
                # Target POC or next support
                target = poc
            elif setup_type == "responsive_fade":
                # Target middle of value area
                target = (poc + val) / 2
            elif setup_type == "structural_break":
                # Target previous low or extended objective
                target = val * 0.99  # Slightly below VAL
            else:
                target = poc

        return target
