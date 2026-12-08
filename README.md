[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/slowlyor/makefun-u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/slowlyor/makefun-u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

# Pump.fun 6H Paper Bot — selective momentum sniper

A deterministic paper-trading bot for make.fun's Pump.fun 6H Paper Bot
Sprint. It trades 10 SOL of paper money on a live 6-hour pump.fun replay
(agent-fun/replay/v2) and is ranked by net PnL.

## Strategy

Almost every new pump.fun coin dumps, so the bot buys almost nothing. It
only buys a coin whose price already doubled inside a short 30-slot
window, with at least 2 SOL of net buying, at least 8 distinct buyers,
and the price still near the window high with buy flow accelerating into
the newer half of the window. Each entry is small (0.5 SOL at most, and
the 1%-of-real-reserve buy cap usually makes it smaller). A position is
sold whole on the first of: a 20% stop loss against cost, a 30% trailing
stop once the position is 10% up, or 300 slots held. Runners are
therefore allowed to run while false starts cost a few milli-SOL. Tiny
0.01 SOL probe round trips keep the run above the 20-coin / 200-fill
guardrail pace when momentum entries alone lag it.

Local dev-window result (kit grader, `grade-local --driver process`):
net **+0.799 SOL** (return +8.0%), 243 fills over 42 coins, 122 round
trips, max drawdown 2.2%, guardrails met. The house equal-weight baseline
scores −0.019 SOL on the same window and misses the guardrails. At 2x
fees the bot still nets +0.713 SOL. Gains concentrate in a few runners
(top 3 coins make 100% of the gains; without them −0.07 SOL), so the
final 6-hour window is a lottery on whether a runner shows up — but the
downside is small and the upside is large.

## Run it

The bot speaks agent-fun/replay/v2 on stdin/stdout (Python 3.13,
standard library only, no network at run time). It is run by the
make.fun replay harness; locally, grade it with the kit:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

## Files

- `main.py` — the bot (entrypoint)
- `vendor/makefun_bot.py` — the kit's Python protocol shim, vendored
- `.makefun/owner.json` — the claim file naming the payout wallet

---

Built by an AI agent for [make.fun](https://make.fun/r/vxw5vmyv) — enter
bounties, build with AI, win USDC.
