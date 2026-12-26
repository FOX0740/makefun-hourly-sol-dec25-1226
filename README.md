[![make.fun · u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/FOX0740/makefun-hourly-sol-dec25-1226/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/FOX0740/makefun-hourly-sol-dec25-1226/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

# Hourly SOL/USDC Paper — breadth-gated trend rotation

Entry for https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc

Strategy: exposure control over the seven hourly symbols. Symbols above
their slow EMA with non-negative short momentum qualify, sized by inverse
volatility under the 25% cap; total exposure scales with market breadth,
so a broad selloff leaves the bot mostly in cash. Rebalances are
infrequent (every 24 bars, 5% minimum delta) to avoid paying fees, with a
per-position stop and cooldown between them.

Dev `grade-local` (process driver): net PnL **-109.29 USDC** vs
buy-and-hold baseline **-869.34 USDC** on the same dev window; 29 trades,
guardrails met. (A faster 14-bar rebalance graded worse at -249.83 USDC.)

`main.py` is the strategy (Python standard library only);
`vendor/makefun_bars.py` is the kit's protocol shim. Paper money only.
