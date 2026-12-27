# rumi-perps-week

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/madstiro/rumi-perps-week/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/madstiro/rumi-perps-week/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Tournament-style crypto perpetuals bot for predicted.gg, built for
make.fun's predicted-perps-week-01 (top 25 of 1,000+ entries paid,
paper money, MPPM gamma=10 over daily splits).

The design follows the post-mortem of predicted-crypto-race-01,
where a conservative 20%-gross diversified bot finished 101/1,101
at +0.76% while the paid cutoff was +2.05%: in a paper tournament,
losing only means no prize, so variance is an asset and a small
safe book reliably misses the paid places. This bot therefore:

- Trades every USD perpetual predicted.gg lists (verified via
  `GET /v1/instruments`): BTC, ETH, SOL, XRP, ZEC, NEAR and HYPE
  perps, long or short. Volatile names are included on purpose.
- Holds only the top two names by trend strength (EMA12/EMA48 plus
  24h/72h momentum from free Coinbase hourly closes, signed with
  the trend), split about 60/40, gross target 75% of equity,
  single name at most 45% — under 1x equity, so an ordinary bad
  day cannot liquidate the book.
- Locks in like a tournament player: gross drops to 25% at +2.5%
  profit (or above the live prize-25 leaderboard cutoff plus a
  buffer), flattens and latches flat at +4% (or cutoff + 1 point),
  and a trailing rule flattens on 1 point of giveback from a peak
  of +3% or more.
- Raises variance in the endgame: inside the last 48 hours with
  profit still under +1%, gross goes to 90% (single name 55%),
  because a safe finish below the cutoff pays the same as a
  blow-up. A ruin guard halves gross below $92,000 equity, since
  a liquidation/ruin split scores the -100 floor.
- Runs every 15 minutes with an anti-churn band (positions move
  only beyond max($800, 1.2% of equity), on a sign flip, or on an
  exit), $5,000 tranches, at most three per symbol per run.

The sandbox entrypoint (`main.py`) validates and copies the
bind-by-receipt `PREDICTED.json` to `/output`; the live bot
(`bot.py`) runs on the entrant's machine, tags every order
`mf1.<commit8>.<n>`, keeps its state (counter, peak equity, lock
latch) outside the repo, and supports `--flatten` and `--dry-run`.

## Run it

```sh
CT_API_KEY=<your predicted.gg agent key> RACE_COMMIT8=<submitted commit8> python3 bot.py
CT_API_KEY=<your predicted.gg agent key> RACE_COMMIT8=<submitted commit8> python3 bot.py --flatten
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=azvh0aw2&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
