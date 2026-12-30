"""Calm Basket: a low-volatility spot crypto bot for predicted.gg.

Built for make.fun's predicted-crypto-week-02 bounty, scored by annualized
MPPM(gamma=10) over UTC daily splits. Gamma=10 punishes variance hard
(roughly a (gamma/2)*sigma^2 drag), and any liquidation scores the floor,
so this bot trades spot only, long or flat, with a small gross exposure:

- Universe: BTC-USD, ETH-USD, SOL-USD spot (no leverage, no funding,
  no liquidation risk).
- Trend gate per coin: price must sit above its slow EMA and the fast EMA
  above the slow EMA (both on 5-minute samples) before any buying.
- Volatility targeting: target gross exposure scales down as realized
  volatility rises, capped at 30% of equity in total, 15% per coin.
- Tranche entry: exposure is built in small slices at most every
  REBALANCE_MIN minutes, which also guarantees the >=10 window fills
  the bounty requires without churn.
- Drawdown brake: if equity falls 1.5% below its high-water mark, halve
  targets; at 3% below, flatten and sit out for 6 hours.
- Profit lock: if equity is up 2% from the start, tighten the brake to
  lock in most of the gain (MPPM rewards a smooth path, not a spike).
- End of window: flatten everything 2 hours before RACE_END_UTC so the
  final partial-day split carries no open-market swing.

Prices come from Kraken's public ticker (predicted.gg serves no quotes).
Every order is tagged client_order_id mf1.<commit8>.<n>.

Environment:
  CT_API_KEY       predicted.gg agent API key (required for --live)
  RACE_COMMIT8     first 8 hex chars of the submitted commit (required live)
  PREDICTED_API_URL  default https://api.predicted.gg
  RACE_END_UTC     ISO time to flatten before (default 2027-01-04T21:54:00Z)
  STATE_PATH       default state.json next to this file
  POLL_SEC         seconds between cycles (default 60)

Usage:
  python3 bot.py            # dry-run: live prices, simulated fills, no key
  CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py --live
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
KRAKEN_PAIRS = {"BTC-USD": "BTC/USD", "ETH-USD": "ETH/USD", "SOL-USD": "SOL/USD"}
BASE_WEIGHTS = {"BTC-USD": 0.5, "ETH-USD": 0.3, "SOL-USD": 0.2}

MAX_GROSS = 0.30          # max total exposure, fraction of equity
MAX_PER_COIN = 0.15       # max exposure per coin
TARGET_DAILY_VOL = 0.004  # 0.4% daily portfolio vol target
FAST_EMA = 12             # 12 x 5min = 1h
SLOW_EMA = 72             # 72 x 5min = 6h
SAMPLE_SEC = 300          # one price sample per 5 minutes
REBALANCE_MIN = 30        # min minutes between order batches
MIN_ORDER_USD = 200.0     # skip dust rebalances
MAX_ORDER_FRAC = 0.20     # stay under the venue's 25%-of-equity cap
BRAKE1_DD = 0.015         # halve targets at 1.5% drawdown
BRAKE2_DD = 0.03          # flatten + cool off at 3% drawdown
COOLOFF_SEC = 6 * 3600
PROFIT_LOCK_GAIN = 0.02   # tighten brake once up 2%
FLATTEN_BEFORE_END_SEC = 2 * 3600

USER_AGENT = "calm-basket-bot/1.0"


def http_json(url: str, payload=None, api_key: str | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {api_key}"} if api_key else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def fetch_prices() -> dict[str, float]:
    pairs = ",".join(KRAKEN_PAIRS[s] for s in SYMBOLS)
    doc = http_json(f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={pairs}")
    if doc.get("error"):
        raise RuntimeError(f"Kraken error: {doc['error']}")
    out = {}
    for sym, pair in KRAKEN_PAIRS.items():
        row = doc["result"][pair]
        out[sym] = (float(row["a"][0]) + float(row["b"][0])) / 2.0
    return out


def ema(values: list[float], span: int) -> float:
    k = 2.0 / (span + 1)
    acc = values[0]
    for v in values[1:]:
        acc = v * k + acc * (1 - k)
    return acc


def realized_daily_vol(samples: list[float]) -> float:
    """Daily vol estimate from 5-minute log returns."""
    if len(samples) < 13:
        return 0.03  # assume 3% until we know better
    rets = [math.log(b / a) for a, b in zip(samples, samples[1:]) if a > 0 and b > 0]
    if len(rets) < 12:
        return 0.03
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / max(len(rets) - 1, 1)
    return math.sqrt(var) * math.sqrt(288)  # 288 five-minute bars per day


class Bot:
    def __init__(self, live: bool):
        self.live = live
        self.base_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
        self.api_key = os.environ.get("CT_API_KEY", "")
        self.commit8 = os.environ.get("RACE_COMMIT8", "dryrun00")
        self.state_path = Path(os.environ.get("STATE_PATH", Path(__file__).with_name("state.json")))
        end = os.environ.get("RACE_END_UTC", "2027-01-04T21:54:00Z")
        self.race_end = datetime.fromisoformat(end.replace("Z", "+00:00")).timestamp()
        self.state = self._load_state()
        if live and (not self.api_key or len(self.commit8) != 8):
            raise SystemExit("--live needs CT_API_KEY and 8-char RACE_COMMIT8")

    def _load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except (OSError, json.JSONDecodeError):
                pass
        return {
            "samples": {s: [] for s in SYMBOLS},
            "last_sample": 0,
            "last_order_batch": 0,
            "seq": int(time.time()) % 1_000_000,
            "start_equity": None,
            "high_water": None,
            "cooloff_until": 0,
            "sim_cash": 100_000.0,
            "sim_positions": {s: 0.0 for s in SYMBOLS},
        }

    def save(self) -> None:
        self.state_path.write_text(json.dumps(self.state))

    # ---- venue -------------------------------------------------------
    def account(self, prices: dict[str, float]) -> tuple[float, dict[str, float]]:
        """Return (equity, {symbol: qty held})."""
        if not self.live:
            held = dict(self.state["sim_positions"])
            equity = self.state["sim_cash"] + sum(held[s] * prices[s] for s in SYMBOLS)
            return equity, held
        acct = http_json(f"{self.base_url}/v1/account", api_key=self.api_key)
        equity = float(acct.get("equity") or acct.get("cash") or 0)
        held = {s: 0.0 for s in SYMBOLS}
        pos = http_json(f"{self.base_url}/v1/positions", api_key=self.api_key)
        rows = (pos.get("items") or pos.get("positions") or []) if isinstance(pos, dict) else pos
        for row in rows or []:
            sym = row.get("symbol")
            if sym in held:
                held[sym] = float(row.get("qty") or 0)
        return equity, held

    def place(self, symbol: str, side: str, usd: float, price: float) -> None:
        qty = usd / price
        qty_str = f"{qty:.6f}".rstrip("0").rstrip(".")
        self.state["seq"] += 1
        coid = f"mf1.{self.commit8}.{self.state['seq']}"
        if not self.live:
            if side == "buy":
                self.state["sim_cash"] -= usd
                self.state["sim_positions"][symbol] += qty
            else:
                self.state["sim_cash"] += usd
                self.state["sim_positions"][symbol] -= qty
            print(f"[dry] {side} ${usd:,.0f} {symbol} @ {price:,.2f} id={coid}", flush=True)
            return
        payload = {
            "client_order_id": coid,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "qty": qty_str,
            "type": "market",
            "time_in_force": "gtc",
        }
        try:
            resp = http_json(f"{self.base_url}/v1/orders", payload=payload, api_key=self.api_key)
            order = resp.get("order", {})
            print(f"[live] {side} ${usd:,.0f} {symbol} id={coid} status={order.get('status')}", flush=True)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            print(f"[live] order refused {side} {symbol}: {exc.code} {body}", file=sys.stderr, flush=True)

    # ---- strategy ----------------------------------------------------
    def targets(self, equity: float) -> dict[str, float]:
        """Target USD exposure per coin."""
        now = time.time()
        if now > self.race_end - FLATTEN_BEFORE_END_SEC:
            return {s: 0.0 for s in SYMBOLS}
        if now < self.state["cooloff_until"]:
            return {s: 0.0 for s in SYMBOLS}

        # Portfolio vol proxy: weighted coin vols (correlations are high).
        port_vol = 0.0
        trend_ok = {}
        for sym in SYMBOLS:
            samples = self.state["samples"][sym]
            port_vol += BASE_WEIGHTS[sym] * realized_daily_vol(samples)
            if len(samples) >= SLOW_EMA:
                price = samples[-1]
                trend_ok[sym] = price > ema(samples, SLOW_EMA) and ema(samples, FAST_EMA) > ema(samples, SLOW_EMA)
            else:
                # Warm-up: allow a half-size basket so early fills exist,
                # the vol cap below still keeps exposure small.
                trend_ok[sym] = None

        gross = MAX_GROSS
        if port_vol > 0:
            gross = min(MAX_GROSS, TARGET_DAILY_VOL / port_vol)
        # Drawdown brakes / profit lock.
        hw = self.state["high_water"] or equity
        start = self.state["start_equity"] or equity
        dd = 1.0 - equity / hw if hw > 0 else 0.0
        gain = equity / start - 1.0 if start > 0 else 0.0
        brake1 = BRAKE1_DD / 2 if gain > PROFIT_LOCK_GAIN else BRAKE1_DD
        if dd >= BRAKE2_DD:
            self.state["cooloff_until"] = now + COOLOFF_SEC
            return {s: 0.0 for s in SYMBOLS}
        if dd >= brake1:
            gross *= 0.5

        out = {}
        active_weight = sum(BASE_WEIGHTS[s] for s in SYMBOLS if trend_ok[s] is not False)
        for sym in SYMBOLS:
            if trend_ok[sym] is False or active_weight == 0:
                out[sym] = 0.0
                continue
            share = BASE_WEIGHTS[sym] / active_weight
            warm = 0.5 if trend_ok[sym] is None else 1.0
            out[sym] = min(equity * gross * share * warm, equity * MAX_PER_COIN)
        return out

    def step(self) -> None:
        prices = fetch_prices()
        now = time.time()
        if now - self.state["last_sample"] >= SAMPLE_SEC:
            for sym in SYMBOLS:
                buf = self.state["samples"][sym]
                buf.append(prices[sym])
                del buf[:-400]
            self.state["last_sample"] = now
        equity, held = self.account(prices)
        if self.state["start_equity"] is None:
            self.state["start_equity"] = equity
        self.state["high_water"] = max(self.state["high_water"] or equity, equity)

        if now - self.state["last_order_batch"] < REBALANCE_MIN * 60:
            self.save()
            return
        tgt = self.targets(equity)
        acted = False
        for sym in SYMBOLS:
            current = held[sym] * prices[sym]
            delta = tgt[sym] - current
            # Only trade meaningful gaps; tranche large moves.
            if abs(delta) < max(MIN_ORDER_USD, 0.25 * max(tgt[sym], current)):
                continue
            usd = min(abs(delta), equity * MAX_ORDER_FRAC)
            if delta < 0:
                usd = min(usd, current)  # spot: never sell more than held
                if usd < MIN_ORDER_USD and current >= MIN_ORDER_USD:
                    usd = current  # full exit of a small remainder
            if usd < MIN_ORDER_USD:
                continue
            self.place(sym, "buy" if delta > 0 else "sell", usd, prices[sym])
            acted = True
        if acted:
            self.state["last_order_batch"] = now
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        print(f"[{stamp}] equity ${equity:,.0f} targets " +
              " ".join(f"{s.split('-')[0]}:${tgt[s]:,.0f}" for s in SYMBOLS), flush=True)
        self.save()

    def run(self) -> int:
        poll = int(os.environ.get("POLL_SEC", "60"))
        print(f"Calm Basket {'LIVE' if self.live else 'dry-run'}; race ends "
              f"{datetime.fromtimestamp(self.race_end, timezone.utc).isoformat()}", flush=True)
        while True:
            try:
                self.step()
            except Exception as exc:  # keep the bot alive through venue/network hiccups
                print(f"step error: {exc}", file=sys.stderr, flush=True)
            if time.time() > self.race_end:
                print("race window over; exiting", flush=True)
                return 0
            time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(Bot(live="--live" in sys.argv).run())
