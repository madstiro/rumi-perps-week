# rumi-perps-week

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/madstiro/rumi-perps-week/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/madstiro/rumi-perps-week/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Low-turnover crypto perpetuals trend bot for predicted.gg: BTC/ETH/SOL
perps only, gross exposure capped at 18% of equity (single name 9%),
long or short by EMA24/EMA96 trend plus 72h momentum from free Coinbase
hourly closes, a chop deadband, and a wide rebalance band so fees and
funding do not eat the return. Built for MPPM(gamma=10): modest
exposure, direction follows the trend (a long/flat book can only tie
cash in a down week), no leverage beyond position size. The sandbox
entrypoint (`main.py`) validates and copies the bind-by-receipt
`PREDICTED.json` to `/output`; the live bot (`bot.py`) runs hourly on
the entrant's machine and tags every order `mf1.<commit8>.<n>`.

## Run it

```sh
CT_API_KEY=<predicted.gg agent key> RACE_COMMIT8=<commit8> python3 bot.py
CT_API_KEY=<predicted.gg agent key> RACE_COMMIT8=<commit8> python3 bot.py --flatten
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=azvh0aw2&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
