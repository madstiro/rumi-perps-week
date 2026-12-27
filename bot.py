"""Rumi Perps Week: tournament-style crypto perps bot for predicted.gg.

Built for make.fun's predicted-perps-week-01 race (26 Dec 2026 -
2 Jan 2027 UTC), scored by annualized MPPM(gamma=10) over daily
splits, with only the top 25 of a thousand-plus entries paid.

Why tournament style (lesson from predicted-crypto-race-01, where a
conservative 20%-gross bot finished 101/1,101 with +0.76% while the
paid cutoff was +2.05%): in a paper-money tournament where losing
only means no prize, variance is an asset. A small diversified book
reliably beats most of the field and reliably misses the paid
places. So this bot concentrates, sizes up, and locks in:

- Universe: every USD perpetual predicted.gg lists (verified via
  GET /v1/instruments on 27 Dec 2026): BTC, ETH, SOL, XRP, ZEC,
  NEAR and HYPE perps (<BASE>-PERP.HYPERLIQUID, asset_class
  "crypto"). Spot symbols are refused outright; the only spot order
  in the whole entry is the never-filling bind order. Volatile
  names (ZEC/HYPE) are in the universe on purpose: the race-01
  winners held the most volatile coin, which a BTC/ETH/SOL-only
  book could not reach.
- Concentration: each run scores all seven names and holds only the
  top two by signal strength, split roughly 60/40. Gross exposure
  targets 75% of equity (single name at most 45%), long or short
  with the trend. That is still under 1x equity, so a normal bad
  day cannot liquidate the book, but a real move now actually
  reaches the paid zone.
- Signal: hourly Coinbase closes (free, no key). EMA12 vs EMA48
  trend plus 24h and 72h momentum, all signed the same way: a
  strong up day strengthens a long instead of penalising it (the
  race-01 mean-reversion score exited into strength and sat flat
  for half the race). A deadband keeps the book flat in chop.
- Profit lock (optimal stopping against the field): equity is
  tracked against the $100,000 start. At +2.5% profit, or above
  the live prize-25 cutoff on the make.fun leaderboard plus a
  buffer, gross drops to 25%. At +4%, or cutoff + 1 point, the
  book flattens and latches flat. A trailing rule also flattens
  if equity gives back 1 point from a peak of +3% or more. The
  leaderboard read is best-effort with a short timeout; any
  failure falls back to the fixed thresholds.
- Endgame variance: inside the last 48 hours, if profit is still
  under +1% the bot raises gross to 90% (single name 55%) and
  concentrates harder, because a safe finish below the cutoff
  pays the same as a blow-up: nothing. If profit is already
  healthy, the lock rules above take over instead.
- Ruin guard: below $92,000 equity gross is halved. A liquidation
  or ruin split scores the -100 floor, so the one outcome to
  avoid at all costs is ruin, not an ordinary losing week.
- Cadence and churn control: cron runs this every 15 minutes, but
  a position only moves when it is more than max($800, 1.2% of
  equity) from target, or the target flips sign or goes to zero.
  $5,000 tranche cap, at most three tranches per symbol per run,
  $500 minimum order: the book builds over the first runs
  (clearing the >=10 window-fills gate) without fee churn.
- Single-pass design: one run reads account/positions, computes
  targets, places any needed orders and exits. `--flatten` closes
  everything (run it before the window ends so the final split is
  cash, not an open position marked at the bell). `--dry-run`
  prints targets and places no orders.
- Every order is tagged mf1.<commit8>.<n> with a counter persisted
  outside the repo, so the submitted commit never changes. A
  refused order (volume cap, venue rule) is logged and skipped,
  never retried in a loop and never replaced with an untagged
  order. State (counter, peak equity, lock latch) lives outside
  the repo for the same reason.

Order wire format (predicted.gg): buys carry notional dollars,
sells carry qty (decimal strings), type "market", time_in_force
"gtc". Shorts are opened by selling qty beyond the held long.
predicted.gg sits behind Cloudflare, so its API is called via curl;
Coinbase and make.fun are plain urllib.

Environment: CT_API_KEY and RACE_COMMIT8 required;
PREDICTED_API_URL (default https://api.predicted.gg);
BOT_STATE_PATH (state file, keep outside the repo).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# Verified 27 Dec 2026 via GET /v1/instruments?asset_class=crypto:
# these seven are the USD perpetuals predicted.gg lists.
UNIVERSE = ["BTC", "ETH", "SOL", "XRP", "ZEC", "NEAR", "HYPE"]
# Venue qty increments from GET /v1/instruments (27 Dec 2026). Sell
# orders carry qty, and the venue refuses a qty that is not a whole
# multiple of the increment (seen live: a SOL short at 6 decimals).
QTY_INCREMENT = {"BTC": 0.00001, "ETH": 0.0001, "SOL": 0.01,
                 "XRP": 1.0, "ZEC": 0.01, "NEAR": 0.1, "HYPE": 0.01}
START_EQUITY = 100_000.0
WINDOW_END_UTC = 1798933680  # 2027-01-02T23:48:00Z

BASE_GROSS = 0.75
BASE_SINGLE = 0.45
ENDGAME_GROSS = 0.90
ENDGAME_SINGLE = 0.55
DERISK_GROSS = 0.25
TOP_WEIGHTS = [0.60, 0.40]     # share of gross for rank 1 and rank 2
DEADBAND = 0.006               # |score| below this = chop, no position
FULL_STRENGTH_AT = 0.030       # |score| at/above this = full weight
MIN_STRENGTH = 0.45            # smallest held position, fraction of weight
TRANCHE_USD = 5000.0
MAX_TRANCHES_PER_SYMBOL = 3
MIN_ORDER_USD = 500.0
BAND_FLOOR_USD = 800.0
BAND_FRACTION = 0.012          # rebalance band as a fraction of equity

LOCK_PROFIT = 0.04             # flatten + latch at +4%
DERISK_PROFIT = 0.025          # cut gross at +2.5%
TRAIL_ARM = 0.03               # trailing lock arms at +3% peak
TRAIL_GIVEBACK = 0.01          # ...and fires on 1 point of giveback
ENDGAME_HOURS = 48
ENDGAME_PROFIT_CEILING = 0.01  # raise variance only if still under +1%
RUIN_GUARD_EQUITY = 92_000.0

STATE_PATH = Path(os.environ.get(
    "BOT_STATE_PATH",
    str(Path.home() / "workspace/makefun/predicted/perps-state.json")))


def symbol_for(base: str) -> str:
    symbol = f"{base}-PERP.HYPERLIQUID"
    if base not in UNIVERSE or not symbol.endswith("-PERP.HYPERLIQUID"):
        raise ValueError(f"refusing non-perp symbol {symbol}")
    return symbol


def api(base_url: str, key: str, path: str, payload: dict | None = None) -> dict:
    cmd = ["curl", "-sS", "--max-time", "30", f"{base_url}{path}",
           "-H", f"Authorization: Bearer {key}",
           "-H", "User-Agent: rumi-perps-week/2.0"]
    if payload is not None:
        cmd += ["-X", "POST", "-H", "Content-Type: application/json",
                "-d", json.dumps(payload)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def hourly_closes(base: str) -> list[float]:
    """Oldest-first hourly closes from Coinbase's free public candles."""
    url = (f"https://api.exchange.coinbase.com/products/{base}-USD"
           "/candles?granularity=3600")
    req = urllib.request.Request(url, headers={"User-Agent": "rumi-perps-week/2.0"})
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
    """Trend-following score: fast EMA trend + 24h/72h momentum.

    All terms share the trend's sign, so a strong move strengthens
    the position instead of triggering an exit into strength.
    """
    trend = ema(values, 12) / ema(values, 48) - 1.0
    mom_24h = values[-1] / values[-25] - 1.0
    mom_72h = values[-1] / values[-73] - 1.0
    return trend + 0.5 * mom_24h + 0.25 * mom_72h


def volatility(values: list[float]) -> float:
    """Stdev of hourly log returns over the last 72 hours."""
    rets = [math.log(values[i] / values[i - 1])
            for i in range(len(values) - 72, len(values))]
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))


def live_cutoff_pct() -> float | None:
    """Prize-25 total return (%) from the live leaderboard, or None.

    Best-effort only: any failure returns None and the fixed
    thresholds govern. Never blocks trading for long.
    """
    url = ("https://make.fun/api/competitions/predicted-perps-week-01"
           "/leaderboard?view=performance")
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "rumi-perps-week/2.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        for row in data.get("entries", []):
            if row.get("prize_rank") == 25:
                return float(row["values"]["total_return_pct"])
    except Exception:
        return None
    return None


def plan(equity: float, peak_equity: float, locked: bool,
         scores: dict[str, float], cutoff_pct: float | None,
         now_utc: float, flatten: bool) -> tuple[dict[str, float], str, bool]:
    """Pure target logic: returns (signed targets USD, mode, locked).

    Kept free of I/O so the lock/endgame/concentration rules are
    unit-testable without placing orders.
    """
    targets = {base: 0.0 for base in UNIVERSE}
    profit = equity / START_EQUITY - 1.0
    peak_profit = peak_equity / START_EQUITY - 1.0

    if flatten:
        return targets, "flatten", locked
    if locked:
        return targets, "locked-flat", True

    # Profit lock: fixed threshold, or clearly above the live field.
    lock_at = LOCK_PROFIT
    derisk_at = DERISK_PROFIT
    if cutoff_pct is not None:
        lock_at = max(LOCK_PROFIT, cutoff_pct / 100.0 + 0.01)
        derisk_at = max(DERISK_PROFIT, cutoff_pct / 100.0 + 0.005)
    if profit >= lock_at:
        return targets, f"profit-lock (+{profit:.2%} >= {lock_at:.2%})", True
    if peak_profit >= TRAIL_ARM and peak_profit - profit >= TRAIL_GIVEBACK:
        return targets, (f"trailing-lock (peak +{peak_profit:.2%}, "
                         f"now +{profit:.2%})"), True

    hours_left = (WINDOW_END_UTC - now_utc) / 3600.0
    if profit >= derisk_at:
        gross, single, mode = DERISK_GROSS, BASE_SINGLE, "de-risked"
    elif hours_left <= ENDGAME_HOURS and profit < ENDGAME_PROFIT_CEILING:
        gross, single, mode = ENDGAME_GROSS, ENDGAME_SINGLE, "endgame-variance"
    else:
        gross, single, mode = BASE_GROSS, BASE_SINGLE, "tournament"
    if equity < RUIN_GUARD_EQUITY:
        gross *= 0.5
        mode += "+ruin-guard"

    ranked = sorted(
        ((abs(s), base, s) for base, s in scores.items()
         if abs(s) >= DEADBAND),
        reverse=True)
    for rank, (_abs, base, signal) in enumerate(ranked[:len(TOP_WEIGHTS)]):
        strength = max(MIN_STRENGTH,
                       min(1.0, abs(signal) / FULL_STRENGTH_AT))
        weight = min(single, gross * TOP_WEIGHTS[rank] * strength)
        targets[base] = math.copysign(weight * equity, signal)
    return targets, mode, False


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
        state = json.loads(STATE_PATH.read_text())
    else:
        state = {}
    state.setdefault("counter", 0)
    state.setdefault("peak_equity", START_EQUITY)
    state.setdefault("locked", False)
    return state


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state))


def round_qty(base: str, qty: float) -> float:
    """Floor a qty to the venue increment (never round up a sell)."""
    inc = QTY_INCREMENT[base]
    return math.floor(qty / inc) * inc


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
        qty = round_qty(base, abs(delta_usd) / price)
        payload["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".")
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
    dry_run = "--dry-run" in sys.argv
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
    if equity > state["peak_equity"]:
        state["peak_equity"] = equity
    print(f"equity={equity:.2f} peak={state['peak_equity']:.2f} "
          f"profit={equity / START_EQUITY - 1:+.2%} flatten={flatten} "
          f"dry_run={dry_run} counter={state['counter']}")

    prices: dict[str, float] = {}
    scores: dict[str, float] = {}
    for base in UNIVERSE:
        try:
            closes = hourly_closes(base)
        except Exception as exc:  # one bad feed must not kill the run
            print(f"{base} price fetch failed ({exc})")
            continue
        prices[base] = closes[-1]
        scores[base] = score(closes)
        print(f"{base} price={prices[base]} score={scores[base]:+.5f} "
              f"vol1h={volatility(closes):.4f}")

    cutoff = None if (flatten or dry_run) else live_cutoff_pct()
    if cutoff is not None:
        print(f"live prize-25 cutoff return={cutoff:+.3f}%")
    targets, mode, locked = plan(
        equity, state["peak_equity"], state["locked"], scores,
        cutoff, time.time(), flatten)
    state["locked"] = locked
    save_state(state)
    print(f"mode={mode} locked={locked}")

    band = max(BAND_FLOOR_USD, BAND_FRACTION * equity)
    orders = 0
    for base in UNIVERSE:
        symbol = symbol_for(base)
        held_qty = signed_position_qty(positions, symbol)
        if base not in prices:
            if (flatten or targets[base] == 0.0) and held_qty != 0 and not dry_run:
                side = "sell" if held_qty > 0 else "buy"
                try:
                    result = place_qty(base_url, key, commit8, state,
                                       base, side, abs(held_qty))
                    order = result.get("order", result)
                    print(f"  close {side} {symbol} qty={abs(held_qty)} "
                          f"status={order.get('status')} code={result.get('code')}")
                    orders += 1
                except Exception as exc:
                    print(f"  close order failed ({exc})")
            continue
        price = prices[base]
        held_usd = held_qty * price
        target = targets[base]
        diff = target - held_usd
        print(f"{base} held_usd={held_usd:+.2f} target_usd={target:+.2f} "
              f"diff={diff:+.2f}")
        # Move only on a real change: outside the band, a sign flip,
        # or an exit to zero. This is what keeps 15-minute runs from
        # churning fees while still reacting to regime changes.
        sign_flip = held_usd != 0 and target != 0 and (held_usd > 0) != (target > 0)
        exiting = target == 0.0 and held_qty != 0
        if abs(diff) < band and not (sign_flip or exiting or flatten):
            continue
        if dry_run:
            print(f"  dry-run would move {diff:+.2f} USD")
            continue
        remaining = diff
        for _ in range(MAX_TRANCHES_PER_SYMBOL):
            if abs(remaining) < MIN_ORDER_USD and not (
                    (flatten or exiting) and held_qty != 0 and remaining != 0):
                break
            step = math.copysign(min(TRANCHE_USD, abs(remaining)), remaining)
            # Venue cap: one order may open/add at most 25% of equity;
            # tranches stay well below it.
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
            if (flatten or exiting) and abs(held_qty) * price < 1.0:
                break
    print(f"orders_placed={orders} counter={state['counter']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
