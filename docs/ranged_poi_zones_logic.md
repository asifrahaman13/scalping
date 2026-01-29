# Ranged Market: Support & Resistance POI Zone Logic

This document describes **how support and resistance POI zones are determined for ranged markets** in both **Service B** (`service_b_liquidation.py`) and the **validation script** (`scripts/validate_step2_liquidation.py`).

---

## 1. Shared core: `create_poi_zones_from_swings` (poi_zones.py)

Both the service and the validation script use the **same core function**:

- **Module:** `src/bot/core/poi_zones.py`
- **Function:** `create_poi_zones_from_swings(df, swing_highs, swing_lows, max_resistance_zones, max_support_zones, direction="ranged")`

### Inputs (for ranged)

- **df:** OHLCV DataFrame (4h candles; closed candles only in validation).
- **swing_highs:** List of `(candle_index, price)` — **filtered swing highs from Service A**.
- **swing_lows:** List of `(candle_index, price)` — **filtered swing lows from Service A**.
- **max_resistance_zones:** From config `redis.ranged_max_resistance_zones` (default **3**).
- **max_support_zones:** From config `redis.ranged_max_support_zones` (default **3**).
- **direction:** `"ranged"` → enables **wick-based** zone logic.

### Zone selection (ranged)

- **Resistance zones**
  - Take the **top N swing highs** by price (highest first): `sorted(swing_highs, key=price, reverse=True)[:max_resistance_zones]`.
  - For each selected swing high, the zone is built from **that swing candle only** (the candle at `swing_idx`).
- **Support zones**
  - Take the **bottom N swing lows** by price (lowest first): `sorted(swing_lows, key=price)[:max_support_zones]`.
  - For each selected swing low, the zone is built from **that swing candle only**.

So: **resistance = top N highs’ candles, support = bottom N lows’ candles.**

### Zone boundaries (ranged = wick-based)

When `direction == "ranged"`, zones are **wick-only** (tighter than full candle):

| Zone type   | Formula | Meaning |
|------------|---------|--------|
| **Resistance** | `zone_low = max(open, close)`, `zone_high = high` | **Upper wick**: from top of body to high (sellers rejected higher prices). |
| **Support**   | `zone_low = low`, `zone_high = min(open, close)` | **Lower wick**: from low to bottom of body (buyers rejected lower prices). |

So:

- **Resistance zone** = `[candle_body_top, candle_high]`.
- **Support zone** = `[candle_low, candle_body_bottom]`.

### Returned structure (per zone)

Each POI zone dict from `create_poi_zones_from_swings` contains:

- `zone_type`: `"resistance"` or `"support"`.
- `zone_low`, `zone_high`: wick-based boundaries above.
- `swing_idx`, `swing_price`: candle index and swing price.
- `poi_candle`: the swing candle (Series/row from `df`).

---

## 2. Service B (service_b_liquidation.py)

### Where ranged is triggered

- In `_find_impulse_origin_candle(...)`:
  - **Direction** comes from Redis: `direction_data.get("direction", "ranged")`.
  - **Swing data** comes from Service A: `direction_data["filtered_highs"]`, `direction_data["filtered_lows"]`, converted to `(index, price)` tuples.
- If `direction == "ranged"`:
  - **No BOS (Break of Structure)** is run; instead POI zones are created only via:
    - `create_poi_zones_from_swings(..., direction="ranged")` → **swing-based, wick-based zones**.
  - FVG zones are still added: for ranged, **all** FVG zones (support + resistance) are kept and appended to `all_poi_zones`.

### Zone building in `_find_liquidation_zone`

- **all_poi_zones** = result of `_find_impulse_origin_candle` (for ranged: output of `create_poi_zones_from_swings` + any FVG zones).
- For **each** POI zone, Service B builds a **liquidation zone**:
  - If the POI zone has `gap_bottom` and `gap_top` (FVG): use those as `zone_low` / `zone_high`.
  - **Else:** use `zone_low` and `zone_high` from the POI zone dict if present (ranged swing zones from `create_poi_zones_from_swings`); otherwise fall back to `origin_candle["low"]` and `origin_candle["high"]`.
- Then **tolerance** is applied: `zone_low_tolerated = zone_low * (1 - tolerance)`, `zone_high_tolerated = zone_high * (1 + tolerance)` (config: `strategy.smart_money_liquidation.zone_tolerance`, default 0).
- Final liquidation zone uses `"low"` / `"high"` / `"type"` (and other fields) for Redis and Service C.

So for **ranged**, support/resistance are determined by the **same wick-based logic** as in the validation script, as long as the liquidation-zone builder uses `zone_low`/`zone_high` from the POI dict (see fix below).

---

## 3. Validation script (validate_step2_liquidation.py)

### Where ranged is triggered

- **Direction** from Redis (same as service): `direction_data.get("direction", "ranged")`.
- **Candles:** `validation_candles` (e.g. 70); **closed candles only** for zone detection: `closed_df = df.iloc[:-1]`.
- **Swing data:** same as Service B — `filtered_highs` / `filtered_lows` from Service A → `(index, price)`.

### Ranged-specific path

- If `direction == "ranged"`:
  - Calls **`_find_poi_zones_for_ranged(closed_df, symbol, swing_highs, swing_lows)`**.
  - That function **only** calls:
    - `create_poi_zones_from_swings(closed_df, swing_highs, swing_lows, max_resistance_zones=self.ranged_max_resistance_zones, max_support_zones=self.ranged_max_support_zones, direction="ranged")`.
  - So the validation script uses **exactly the same** selection and wick-based boundaries as the core.

No BOS, no FVG in the validation script’s ranged path — only swing-based, wick-based POI zones. So **support/resistance for ranged in the validation script = top N swing-high candles (resistance) and bottom N swing-low candles (support), with wick-only ranges**.

---

## 4. Summary table

| Step | Service B (ranged) | Validation script (ranged) |
|------|--------------------|----------------------------|
| Direction | Redis: `direction_data["direction"]` | Same |
| Swing data | Service A: `filtered_highs`, `filtered_lows` → `(index, price)` | Same |
| Resistance count | `ranged_max_resistance_zones` (default 3) | Same |
| Support count | `ranged_max_support_zones` (default 3) | Same |
| Zone boundaries | Wick-based in `create_poi_zones_from_swings`; must be used when building liquidation zones (see fix) | Wick-based from `create_poi_zones_from_swings` only |
| Extra zones | FVG zones (all types) appended | None (no FVG in validation ranged path) |

**Current logic to determine support and resistance for ranged:**

1. Use **Service A** filtered swing highs and lows.
2. **Resistance** = top **N** swing highs by price → for each, zone = **upper wick** `[max(open,close), high]` of that candle.
3. **Support** = bottom **N** swing lows by price → for each, zone = **lower wick** `[low, min(open,close)]` of that candle.
4. N = 3 for each (configurable via `ranged_max_resistance_zones` and `ranged_max_support_zones`).
