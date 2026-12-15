# RESEARCH.md

## 1. Requirements & Gate
Competition: u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5. Free entry ($2 equivalent, entryFeeUsd null). Opens 2026-12-15T14:53:32Z, closes 2026-12-17T20:55:00Z. Capital: 10 SOL (10,000,000,000 lamports). Hard guardrails (miss = ranked below all passing entries):
- Round-trip ≥0.01 SOL (10,000,000 lamports) on each of ≥20 distinct mints
- Max drawdown ≤50% of peak equity
- Net PnL > 0 SOL after all fees (must beat holding cash)
- Deterministic execution: entry runs twice, action logs must match byte-for-byte (no randomness, time, network)
Caps & fees: max 5 open positions, max order 100 bps of real reserve, max 16 orders/batch, no shorts/leverage, 2-slot latency. Protocol fee 95 bps + creator fee 30 bps fallback, base fee 5000 lamports, priority fee 100,000 lamports, failed-tx penalty 200 bps. Force_Last quota: 10/day this comp, 50/day account. Repo must be created after competition open.

## 2. Rank & Field
At check time: 0 rival submissions (field empty, metricsWithheld). Cannot read any rival titles or scores — must state honestly. Sibling competition saturation (prior entries same template): momentum 606, flow 314, dip 232, exits 206, second-wave 155, selective 147, crowd 99. Momentum/crowd theses are saturated AND losing heavily. Inferred winner pattern: selectivity + disciplined exits, not momentum chasing.

## 3. Rules
Ranking: net PnL SOL higher first. Exact tie → earlier receipt timestamp, then lower entry ID. Final grading window: 6 hours of forward pump.fun data collected AFTER deadline, frozen before grading. House bots occupy paid places; if a house bot holds a prize spot, prize refunds to next eligible. Force_Last quota 10/day this competition, 50/day account-wide.

## 4. Judge/Scorer Priority
1. Guardrails first: 20 distinct mints × 0.01 SOL round-trip, DD ≤50%, deterministic twice. Failure = ranked below all passing entries.
2. Net PnL after all fees (protocol 95bps + creator 30bps + base 5000 + priority 100000 + failed 200bps).
3. Must beat hold-cash (net PnL > 0).
4. Tie-break: earlier receipt, then lower entry ID.

## 5. Candidates (scored vs guardrails/PnL/fees/DD)
**3-word angle: selective-dip-exit** — Strong-reserve (≥30 SOL real reserve) young-curve dip-rebound with strict buyer confirmation (≥3 distinct buyers, buy-share/concentration caps). Core ticket 0.35–0.40 SOL, take ~22%, stop ~10%, trailing ~8% armed at ~14%, short hold ~120 slots, stale exit. Separate scout lane 0.012 SOL targeting ≥24 distinct round-trips for the 20-mint bar. Account drawdown brake far under 50% (soft ~10%, hard ~18%). No averaging down. Fee-aware minimum edge: only enter when expected gross edge > 2× total fee drag (≈250 bps). Reserve-impact cap: order size ≤50 bps of real reserve (stricter than 100 bps cap). End-of-window flattening: force-close all positions at slot deadline - 200 slots. Scout pacing: spread 24+ scout entries evenly across first 4 hours to complete coverage without late churn. Saturation check: "selective" sibling count 147 (low), "exits" 206 (moderate) — thesis unsaturated.

**3-word angle: momentum-flow-chase** — High buyer velocity, follow early momentum. Saturation: momentum 606, flow 314 — extremely saturated. Prior evidence: crowd/momentum chasing lost heavily; fees punish churn. Editorial risk: HIGH — saturated thesis, fee drag kills PnL.

**3-word angle: second-wave-reentry** — Wait for pullback after initial spike, re-enter on second leg. Saturation: second-wave 155. Risk: timing failure on short 6h window; may miss 20-mint bar. Editorial risk: MEDIUM-HIGH.

**3-word angle: creator-cashback-arb** — Target is_cashback_enabled tokens for fee rebate. Saturation: unknown but niche. Risk: cashback tokens rare; creator exit veto needed. Editorial risk: MEDIUM.

**Chosen: selective-dip-exit** — Only profile with unsaturated thesis, proven least-loss profile, fee-aware edge, and built-in guardrail coverage via scout lane.

Criterion 1: "Round-trip ≥0.01 SOL on each of ≥20 distinct mints" -> "Separate scout lane 0.012 SOL targeting ≥24 distinct round-trips paced across first 4 hours"
Criterion 2: "Net PnL > 0 SOL after all fees (beat hold cash)" -> "Fee-aware minimum edge: only enter when expected gross edge > 2× total fee drag (≈250 bps) with reserve-impact cap ≤50 bps"

## 6. Implementation Notes
Deterministic integer math only (no float). State machine processes replay/v2 JSON lines from stdin, emits one JSON line per batch. Scout lane paced by slot count (first_slot anchor). Positions tracked with peak-price trailing, stale/max-hold/flatten exits. Drawdown brakes at portfolio level (soft 10%, hard 18%). All caps enforced: 5 positions, 16 orders/batch, 50 bps reserve impact (self), 100 bps protocol. Fee estimation includes base/priority amortized per trade size. Byte-for-byte reproducibility verified via dual-run diff.