#!/usr/bin/env python3
"""
Show where Stop Loss and Take Profit would be placed using current config.

Fetches the last N 15-minute candles (N = adaptive_tp_atr_period, default 14),
computes ATR and the adaptive TP multiplier from config, then reports:
  - Entry (current price from ticker or last close)
  - Pattern SL level (from last complete candle: low for long, high for short)
  - SL price (with sl_buffer_percent)
  - SL distance, ATR, ratio = sl_distance/ATR
  - TP multiplier (from adaptive table or fixed)
  - TP price

Uses the same logic as Service C: behind_candle SL, adaptive_tp_multiplier
from risk_management.adaptive_tp_multiplier when enabled.

Usage:
  python scripts/show_sl_tp_levels.py --symbol BTCUSDT [--direction long|short]
  python scripts/show_sl_tp_levels.py --symbol ETHUSDT --direction short --config config.yaml

Requires COINDCX_API_KEY and COINDCX_API_SECRET in env (or .env) for API calls.
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import yaml

# Add project root so "from bot..." works
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# Optional: add src explicitly for "from bot..."
_SRC = _PROJECT_ROOT / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(_PROJECT_ROOT / ".env")


def _load_config(config_path: str) -> dict:
    path = Path(config_path)
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    with open(path, "r") as f:
        return yaml.safe_load(f)


def _calculate_range_atr(df, period: int) -> float:
    """ATR from (high - low) over last `period` candles. Matches Service C."""
    if df is None or len(df) < 1 or period < 1:
        return 0.0
    n = min(period, len(df))
    ranges = []
    for i in range(1, n + 1):
        row = df.iloc[-i]
        r = float(row["high"]) - float(row["low"])
        ranges.append(r)
    return sum(ranges) / len(ranges) if ranges else 0.0


def _get_adaptive_tp_multiplier(
    distance_pct: float, brackets: list, default: float
) -> float:
    """First bracket where distance_pct < max_sl_distance_pct; else default. Matches Service C."""
    if not brackets:
        return default
    for b in brackets:
        max_pct = float(b.get("max_sl_distance_pct", 0))
        if distance_pct < max_pct:
            return float(b.get("tp_multiplier", default))
    return default


async def main():
    parser = argparse.ArgumentParser(
        description="Show SL and TP levels using config (adaptive TP multiplier + behind_candle)"
    )
    parser.add_argument("--symbol", required=True, help="Symbol, e.g. BTCUSDT")
    parser.add_argument(
        "--direction",
        choices=("long", "short"),
        default="short",
        help="Trade direction; determines pattern_sl from last candle low (long) or high (short)",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml (default: config.yaml in project root)",
    )
    parser.add_argument(
        "--entry",
        type=float,
        default=None,
        help="Entry price; if omitted, use current ticker price",
    )
    parser.add_argument(
        "--pattern-sl",
        type=float,
        default=None,
        help="Pattern SL level (candle low for long, high for short); if omitted, use last candle",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    logger = logging.getLogger("show_sl_tp")

    config = _load_config(args.config)
    risk = config.get("risk_management", {})
    smc = config.get("strategy", {}).get("smart_money_execution", {})

    # Fixed TP (when adaptive disabled)
    tp_bullish = risk.get("tp_multiplier_bullish", 1.3)
    tp_bearish = risk.get("tp_multiplier_bearish", 1.3)
    tp_ranged = risk.get("tp_multiplier_ranged", 1.0)

    # Adaptive TP (distance % of entry; same logic as Service C)
    adaptive_cfg = risk.get("adaptive_tp_multiplier", {})
    adaptive_enabled = adaptive_cfg.get("enabled", False)
    atr_period = int(adaptive_cfg.get("atr_period", 14))  # for ATR display only
    max_sl_distance_pct_cap = float(adaptive_cfg.get("max_sl_distance_pct_cap", 0.85))
    enforce_max_sl_distance_pct = bool(
        adaptive_cfg.get("enforce_max_sl_distance_pct", True)
    )
    default_mult = float(adaptive_cfg.get("default_multiplier", 1.3))
    raw_brackets = adaptive_cfg.get("brackets", [])
    brackets = sorted(
        raw_brackets, key=lambda b: float(b.get("max_sl_distance_pct", 0))
    )

    # SL
    sl_buffer = float(smc.get("sl_buffer_percent", 0.002))

    # Timeframe from config
    timeframe = smc.get("execution_timeframe", "15m")

    # API (need env for ticker / klines)
    import os

    api_key = os.getenv("COINDCX_API_KEY")
    api_secret = os.getenv("COINDCX_API_SECRET")
    if not api_key or not api_secret:
        logger.error(
            "COINDCX_API_KEY and COINDCX_API_SECRET must be set (e.g. in .env) to fetch candles and ticker."
        )
        return 1
    else:
        from bot.exchange.coindcx_api import CoinDCXAPI

        base_url = config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
        api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=logger,
            use_futures=True,
            config=config,
        )

    symbol = args.symbol.strip().upper()
    direction = args.direction.lower()

    # Fetch last N 15m candles (N = atr_period; fetch a few extra for indexing)
    limit = max(atr_period + 2, 20)
    df = None
    if api:
        df = await api.get_klines(pair=symbol, interval=timeframe, limit=limit)
    if df is None or len(df) < atr_period:
        logger.error(
            f"Not enough candles: got {len(df) if df is not None else 0}, need >= {atr_period}. Check API/symbol."
        )
        return 1

    # Last *complete* candle (exclude current forming candle if desired; we use last row as "pattern" candle for demo)
    last_candle = df.iloc[-1]
    # For a more realistic “pattern candle” we use the second-to-last as the swing candle, last as “now”
    if len(df) >= 2:
        pattern_candle = df.iloc[-2]
    else:
        pattern_candle = last_candle

    if direction == "long":
        pattern_sl_price = (
            args.pattern_sl
            if args.pattern_sl is not None
            else float(pattern_candle["low"])
        )
    else:
        pattern_sl_price = (
            args.pattern_sl
            if args.pattern_sl is not None
            else float(pattern_candle["high"])
        )

    # Entry
    if args.entry is not None:
        entry_price = args.entry
    elif api:
        try:
            ticker = await api.get_ticker(symbol) or {}
            entry_price = float(ticker.get("last_price") or ticker.get("price") or 0)
            if entry_price <= 0:
                entry_price = float(last_candle["close"])
        except Exception as e:
            logger.warning(f"Ticker failed: {e}, using last close as entry")
            entry_price = float(last_candle["close"])
    else:
        entry_price = float(last_candle["close"])

    # ATR (same period as adaptive)
    atr = _calculate_range_atr(df, atr_period)

    # SL price (behind_candle + buffer)
    if direction == "long":
        sl_price = pattern_sl_price * (1.0 - sl_buffer)
        sl_distance = entry_price - sl_price
        if sl_distance <= 0:
            logger.warning("Entry <= SL for long; SL would be invalid.")
    else:
        sl_price = pattern_sl_price * (1.0 + sl_buffer)
        sl_distance = sl_price - entry_price
        if sl_distance <= 0:
            logger.warning("Entry >= SL for short; SL would be invalid.")

    # Clamp SL distance to cap% of entry (move SL closer) if needed
    cap_pct = max_sl_distance_pct_cap
    if entry_price and entry_price > 0 and cap_pct and cap_pct > 0:
        raw_distance_pct = (sl_distance / entry_price) * 100
        if raw_distance_pct > cap_pct:
            sl_distance = entry_price * (cap_pct / 100.0)
            sl_price = (
                entry_price - sl_distance
                if direction == "long"
                else entry_price + sl_distance
            )
            logger.warning(
                f"SL clamped: {raw_distance_pct:.3f}% -> {cap_pct:.3f}% (SL moved to {sl_price:.6f})"
            )

    # TP multiplier (adaptive uses SL distance % of entry, not ATR)
    distance_pct = (
        (sl_distance / entry_price) * 100 if entry_price and entry_price > 0 else None
    )
    distance_pct_used = None
    if adaptive_enabled and distance_pct is not None:
        distance_pct_used = (
            distance_pct  # SL already clamped; lookup uses actual distance %
        )
        tp_multiplier = _get_adaptive_tp_multiplier(
            distance_pct_used, brackets, default_mult
        )
        tp_source = "adaptive"
    else:
        if direction == "long":
            tp_multiplier = tp_bullish
        elif direction == "short":
            tp_multiplier = tp_bearish
        else:
            tp_multiplier = tp_ranged
        tp_source = "fixed"
    ratio = (sl_distance / atr) if atr and atr > 0 else None

    # TP price
    if direction == "long":
        tp_price = entry_price + (sl_distance * tp_multiplier)
    else:
        tp_price = entry_price - (sl_distance * tp_multiplier)

    # Report
    print()
    print("=" * 60)
    print(f"  SL / TP levels — {symbol}  {direction.upper()}  (from config)")
    print("=" * 60)
    print(f"  Timeframe: {timeframe}   |   ATR period: {atr_period}")
    print(
        f"  Pattern candle (used for SL):  L={pattern_candle['low']:.6f}  H={pattern_candle['high']:.6f}"
    )
    print()
    print(f"  Entry (used as reference)     = {entry_price:.6f}")
    print(
        f"  Pattern SL level              = {pattern_sl_price:.6f}  (candle {'low' if direction == 'long' else 'high'})"
    )
    print(f"  SL buffer                     = {sl_buffer * 100:.2f}%")
    print(f"  SL price (after buffer)       = {sl_price:.6f}")
    print(f"  SL distance                   = {sl_distance:.6f}")
    print(
        f"  ATR (range, last {atr_period} candles)  = {atr:.6f}"
        if atr
        else "  ATR = N/A"
    )
    if tp_source == "adaptive" and distance_pct is not None:
        print(f"  SL distance % (of entry)     = {distance_pct:.3f}%")
    elif ratio is not None:
        print(f"  Ratio (sl_distance / ATR)     = {ratio:.4f}")
    print(f"  TP multiplier                 = {tp_multiplier}  ({tp_source})")
    print(f"  TP price                      = {tp_price:.6f}")
    print()
    print("  Summary (where the bot would place):")
    print(f"    Stop Loss  = {sl_price:.6f}")
    print(f"    Take Profit = {tp_price:.6f}")
    print(f"    Risk:Reward ≈ 1:{tp_multiplier}")
    print("=" * 60)
    print()

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
