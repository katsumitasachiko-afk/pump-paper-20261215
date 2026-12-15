# pump-paper-20261215

[![Competition Badge](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5.svg)](https://make.fun/competitions/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![Rank Badge](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/katsumitasachiko-afk/pump-paper-20261215/rank.svg)](https://make.fun/competitions/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/leaderboard)
[![Reward Badge](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/katsumitasachiko-afk/pump-paper-20261215/reward.svg)](https://make.fun/competitions/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/bounty)

## Strategy Summary

**Selective Dip Exit** — Strong-reserve (≥30 SOL) young-curve dip-rebound with strict buyer confirmation (≥3 distinct buyers, concentration caps). Core ticket 0.375 SOL, take ~22%, stop ~10%, trailing ~8% armed at ~14%, max hold ~120 slots, stale exit. Separate scout lane 0.012 SOL targeting ≥24 distinct round-trips for the 20-mint guardrail, paced across first 4 hours. Account drawdown brake (soft 10%, hard 18%). Fee-aware minimum edge: only enter when expected gross edge > 2× total fee drag (~250 bps). Reserve-impact cap ≤50 bps (stricter than 100 bps protocol cap). End-of-window flattening 200 slots before deadline. No averaging down, no momentum chasing.

## Run

```bash
python3 main.py < replay.jsonl > actions.jsonl
```

Deterministic: identical input produces byte-for-byte identical output. No network, randomness, or time dependencies. Python 3.13 stdlib only.

## Verification

```
$ python3 -m py_compile main.py
Compile OK
$ cat test_input.jsonl | python3 main.py
{"orders": [{"mint": "MINT1", "side": "buy", "amount": 12000000}]}
{"orders": [{"mint": "MINT1", "side": "sell", "amount": 12000000}]}
{"orders": []}
$ cat test_input.jsonl | python3 main.py
{"orders": [{"mint": "MINT1", "side": "buy", "amount": 12000000}]}
{"orders": [{"mint": "MINT1", "side": "sell", "amount": 12000000}]}
{"orders": []}
```
Identical output confirmed (byte-for-byte). Empty events batch returns `{"orders": []}` without crash. Deterministic execution verified.