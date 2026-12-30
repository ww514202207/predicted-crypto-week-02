# Calm Basket — steady spot crypto bot for predicted.gg

![make.fun bounty](https://make.fun/badge/predicted-crypto-week-02.svg)
![rank](https://make.fun/badge/predicted-crypto-week-02/ww514202207/predicted-crypto-week-02/rank.svg)
![reward](https://make.fun/badge/predicted-crypto-week-02/ww514202207/predicted-crypto-week-02/reward.svg)

Entered in make.fun's [Race a live crypto bot, spot or perps, on
predicted.gg for a week](https://make.fun/bounty/predicted-crypto-week-02)
bounty. Paper trading only; no real money moves.

## Why this shape

The race is scored by annualized MPPM(gamma=10) over UTC daily splits.
Gamma=10 applies a steep variance penalty, paid places must beat the
zero-excess-return cash floor, and one liquidation scores the floor.
So the bot optimizes for a smooth, slightly positive equity path:

- **Spot only, long or flat** (BTC-USD, ETH-USD, SOL-USD): no leverage,
  no funding, no liquidation risk.
- **Small gross exposure**: volatility-targeted, capped at 30% of equity
  in total and 15% per coin, scaling down as realized vol rises.
- **Trend gate**: a coin is only bought while price and the fast EMA sit
  above the slow EMA (5-minute samples); otherwise that slice stays cash.
- **Tranche rebalancing** at most every 30 minutes, in meaningful slices,
  which also clears the bounty's >=10 window-fills gate without churn.
- **Drawdown brakes**: halve targets at 1.5% below the high-water mark,
  flatten and cool off 6 hours at 3%; the brake tightens once up 2% to
  lock in gains.
- **Flat finish**: everything is sold 2 hours before the race ends so the
  final partial-day split carries no open swing.

Prices come from Kraken's public ticker (predicted.gg serves no quotes).
Every race order is tagged `mf1.<commit8>.<n>`.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `bot.py` — the live bot (Python 3 stdlib only, no dependencies).
- `bind.py` — places the far-below-touch bind order and writes
  `PREDICTED.json` from the signed receipt.
- `PREDICTED.json` — bind-by-receipt file (handle, order, receipt).

## Run

```sh
python3 bot.py            # dry-run: live prices, simulated fills, no key

# bind the fresh agent once (keys via environment, never committed):
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=agt_... \
  PREDICTED_AGENT_HANDLE=... python3 bind.py

# live paper trading for the race window:
CT_API_KEY=... RACE_COMMIT8=<first 8 of submitted commit> \
  python3 bot.py --live
```

MIT licensed.
