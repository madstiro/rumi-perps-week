"""Rumi Perps Week: low-turnover crypto perps bot for predicted.gg.

Built for make.fun's predicted-perps-week-01 race (26 Dec 2026 -
2 Jan 2027 UTC), scored by annualized MPPM(gamma=10) over daily
splits; paid places only above the cash par floor (MPPM > 0).

Lessons carried in from earlier predicted.gg races: overtrading and
fees ate the return, and cash scores exactly par but takes no prize.
So this bot trades rarely and small, in whichever direction the
trend actually points:

- Universe: BTC/ETH/SOL perpetuals only (<BASE>-PERP.HYPERLIQUID,
  asset_class "crypto"). Spot symbols are refused outright; the only
  spot order in the whole entry is the never-filling bind order.
- Gross exposure capped at 18% of equity, single name at 9%: at
  gamma=10 the variance penalty is roughly 5*sigma^2, so a modest
  book with a real drift beats a leveraged coin flip, and hourly
  funding on an 18% book stays a rounding error. No leverage beyond
  what the position size itself implies (well under 1x equity).
- Signal: hourly Coinbase closes (free, no key), EMA24 vs EMA96
  trend plus 72h momentum. A deadband keeps the book flat in chop;
  outside it, direction follows the sign (long or short) and
  strength scales the position up to its budget share. Shorts matter
  here: in a down week a long/flat bot can only tie cash.
- Low turnover: $600 rebalance band, $500 minimum order, $2,500
  tranche cap and at most two tranches per symbol per hourly run.
  The initial build therefore lands as several fills over the first
  hours (clearing the >=10 window-fills gate without churn), and
  steady-state runs usually place zero or one order.
- Single-pass design: one run reads account/positions, computes
  targets, places any needed orders and exits. Cron runs it hourly;
  `--flatten` closes everything (run it before the window ends so
  the final split is cash, not an open position marked at the bell).
- Every order is tagged mf1.<commit8>.<n> with a counter persisted
  outside the repo, so the submitted commit never changes. A refused
  order (volume cap, venue rule) is logged and skipped, never
  retried in a loop and never replaced with an untagged order.

Order wire format (predicted.gg): buys carry notional dollars,
sells carry qty (decimal strings), type "market", time_in_force
"gtc". Shorts are opened by selling qty beyond the held long.
predicted.gg sits behind Cloudflare, so its API is called via curl;
Coinbase is plain urllib.

Environment: CT_API_KEY and RACE_COMMIT8 required;
PREDICTED_API_URL (default https://api.predicted.gg);
BOT_STATE_PATH (counter file, keep outside the repo).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

# Budget shares of the gross cap; BTC carries the book, SOL is a satellite.
BUDGET = {"BTC": 0.45, "ETH": 0.35, "SOL": 0.20}
MAX_GROSS = 0.18
MAX_SINGLE = 0.09
DEADBAND = 0.004          # |score| below this = chop, stay flat
FULL_STRENGTH_AT = 0.020  # |score| at/above this = full budget share
MIN_STRENGTH = 0.35       # smallest non-flat position, fraction of budget
TRANCHE_USD = 2500.0
MAX_TRANCHES_PER_SYMBOL = 2
REBALANCE_BAND_USD = 600.0
MIN_ORDER_USD = 500.0
STATE_PATH = Path(os.environ.get(
    "BOT_STATE_PATH",
    str(Path.home() / "workspace/makefun/predicted/perps-state.json")))


def symbol_for(base: str) -> str:
    symbol = f"{base}-PERP.HYPERLIQUID"
    if base not in BUDGET or not symbol.endswith("-PERP.HYPERLIQUID"):
        raise ValueError(f"refusing non-perp symbol {symbol}")
    return symbol


def api(base_url: str, key: str, path: str, payload: dict | None = None) -> dict:
    cmd = ["curl", "-sS", "--max-time", "30", f"{base_url}{path}",
           "-H", f"Authorization: Bearer {key}",
           "-H", "User-Agent: rumi-perps-week/1.0"]
    if payload is not None:
        cmd += ["-X", "POST", "-H", "Content-Type: application/json",
                "-d", json.dumps(payload)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def hourly_closes(base: str) -> list[float]:
    """Oldest-first hourly closes from Coinbase's free public candles."""
    url = (f"https://api.exchange.coinbase.com/products/{base}-USD"
           "/candles?granularity=3600")
    req = urllib.request.Request(url, headers={"User-Agent": "rumi-perps-week/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = json.loads(resp.read().decode())
    # Rows are [time, low, high, open, close, volume], newest first.
    closes = []
    for row in reversed(rows):
        value = float(row[4])
        if math.isfinite(value) and value > 0:
            closes.append(value)
    if len(closes) < 100:
        raise ValueError(f"{base}: only {len(closes)} usable closes (need >= 100)")
    return closes


def ema(values: list[float], period: int) -> float:
    k = 2.0 / (period + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def score(values: list[float]) -> float:
    """4-day EMA trend plus half the 3-day momentum, as a return."""
    trend = ema(values, 24) / ema(values, 96) - 1.0
    momentum = values[-1] / values[-73] - 1.0
    return trend + 0.5 * momentum


def target_usd(base: str, equity: float, signal: float, flatten: bool) -> float:
    """Signed target notional: positive long, negative short, 0 flat."""
    if flatten or abs(signal) < DEADBAND:
        return 0.0
    budget = min(MAX_SINGLE, MAX_GROSS * BUDGET[base]) * equity
    strength = max(MIN_STRENGTH, min(1.0, abs(signal) / FULL_STRENGTH_AT))
    return math.copysign(budget * strength, signal)


def signed_position_qty(positions: object, symbol: str) -> float:
    """Signed held qty for a perp (negative = short), 0 if none."""
    rows = positions.get("items", []) if isinstance(positions, dict) else positions
    for row in rows or []:
        if row.get("symbol") != symbol:
            continue
        qty = None
        for field in ("qty", "quantity", "amount", "size"):
            if row.get(field) is not None:
                qty = float(row[field])
                break
        if qty is None:
            return 0.0
        side = str(row.get("side", "")).lower()
        if side in ("short", "sell") and qty > 0:
            qty = -qty
        return qty
    return 0.0


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"counter": 0}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state))


def place(base_url: str, key: str, commit8: str, state: dict,
          base: str, delta_usd: float, price: float) -> dict:
    """One tagged market order moving the position by delta_usd."""
    state["counter"] += 1
    save_state(state)  # persist before sending: a crash must not reuse n
    payload = {
        "client_order_id": f"mf1.{commit8}.{state['counter']}",
        "symbol": symbol_for(base),
        "asset_class": "crypto",
        "type": "market",
        "time_in_force": "gtc",
    }
    if delta_usd > 0:
        payload["side"] = "buy"
        payload["notional"] = f"{delta_usd:.2f}"
    else:
        payload["side"] = "sell"
        qty = abs(delta_usd) / price
        payload["qty"] = f"{qty:.6f}".rstrip("0").rstrip(".")
    return api(base_url, key, "/v1/orders", payload)


def place_qty(base_url: str, key: str, commit8: str, state: dict,
              base: str, side: str, qty: float) -> dict:
    """One tagged market order for an exact qty (flatten without a price)."""
    state["counter"] += 1
    save_state(state)
    payload = {
        "client_order_id": f"mf1.{commit8}.{state['counter']}",
        "symbol": symbol_for(base),
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": f"{qty:.8f}".rstrip("0").rstrip("."),
        "time_in_force": "gtc",
    }
    return api(base_url, key, "/v1/orders", payload)


def main() -> int:
    flatten = "--flatten" in sys.argv
    key = os.environ["CT_API_KEY"]
    commit8 = os.environ["RACE_COMMIT8"]
    if len(commit8) != 8:
        raise ValueError("RACE_COMMIT8 must be the first 8 hex chars of the commit")
    base_url = os.environ.get(
        "PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    state = load_state()

    account = api(base_url, key, "/v1/account")
    equity = float(account["equity"])
    positions = api(base_url, key, "/v1/positions")
    print(f"equity={equity:.2f} flatten={flatten} counter={state['counter']}")

    orders = 0
    for base in BUDGET:
        symbol = symbol_for(base)
        held_qty = signed_position_qty(positions, symbol)
        try:
            closes = hourly_closes(base)
        except Exception as exc:  # one bad feed must not kill the run
            print(f"{base} price fetch failed ({exc})")
            if flatten and held_qty != 0:
                # Closing needs no price: trade the exact held qty back.
                side = "sell" if held_qty > 0 else "buy"
                try:
                    result = place_qty(base_url, key, commit8, state,
                                       base, side, abs(held_qty))
                    order = result.get("order", result)
                    print(f"  flatten {side} {symbol} qty={abs(held_qty)} "
                          f"status={order.get('status')} code={result.get('code')}")
                    orders += 1
                except Exception as close_exc:
                    print(f"  flatten order failed ({close_exc})")
            continue
        price = closes[-1]
        signal = score(closes)
        held_usd = held_qty * price
        target = target_usd(base, equity, signal, flatten)
        diff = target - held_usd
        print(f"{base} price={price:.2f} score={signal:+.5f} "
              f"held_usd={held_usd:+.2f} target_usd={target:+.2f} diff={diff:+.2f}")
        if abs(diff) < REBALANCE_BAND_USD and not (flatten and held_qty != 0):
            continue
        remaining = diff
        for _ in range(MAX_TRANCHES_PER_SYMBOL):
            if abs(remaining) < MIN_ORDER_USD and not (
                    flatten and held_qty != 0 and remaining != 0):
                break
            step = math.copysign(min(TRANCHE_USD, abs(remaining)), remaining)
            # Venue cap: one order may open/add at most 25% of equity;
            # our tranches are far below it, but never even approach it.
            step = math.copysign(min(abs(step), 0.20 * equity), step)
            try:
                result = place(base_url, key, commit8, state, base, step, price)
            except Exception as exc:
                print(f"  order refused/failed ({exc}); moving on")
                break
            order = result.get("order", result)
            print(f"  {'buy' if step > 0 else 'sell'} {symbol} "
                  f"usd={abs(step):.2f} status={order.get('status')} "
                  f"filled_qty={order.get('filled_qty')} code={result.get('code')}")
            if order.get("status") not in ("accepted", "filled", "partially_filled"):
                break  # refused (e.g. volume cap): do not hammer the venue
            orders += 1
            remaining -= step
            held_qty += step / price
            if flatten and abs(held_qty) * price < 1.0:
                break
    print(f"orders_placed={orders} counter={state['counter']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
