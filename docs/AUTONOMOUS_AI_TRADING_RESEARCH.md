# Autonomous / Self-Improving AI Trading -- Research Verdict & Architecture Decision
**Date:** 2026-07-08  (cited research pass; sources tagged STUDY/PRACTITIONER/VENDOR)

## Bottom line
The literal vision -- an LLM agent that decides trades and teaches itself online from
its own P&L overnight -- is, on current bias-controlled evidence, **the single
least-supported architecture in the space (ranked dead last).** Not a capability gap:
a structural one. Short-term price is near-random, adversarial, and non-stationary, so
there is little signal to learn, and a model training on its own trades *accelerates*
decay of whatever signal it had.

## Key evidence
- **LLM-agent self-reflection = measurement error, not skill.** Blinded-ticker benchmark
  (KTD-Fin, arXiv 2605.28359): under anonymized tickers, 9/10 agents post NEGATIVE
  selection alpha; memory/reflection changes the *rationale* text, not the returns.
  Broad-universe bias-controlled replication (FINSABER, arXiv 2505.07078): LLM edge
  "deteriorates significantly," buy-and-hold wins, "aligns with EMH."
- **Online self-learning degrades.** Loss of plasticity (Nature 2024, s41586-024-07711-7);
  continual learning "remains unsolved" (2501.04897); training on own outputs ->
  model collapse (2502.18865); performative self-poisoning + alpha half-life now ~18mo
  (2605.23905). No study shows a bot self-training on its live trades improving live P&L.
- **RL for directional alpha = not proven;** supervised (RF/XGB/LSTM) beat RL head-to-head
  (Felizardo 2022); FinRL authors concede backtest-only RL overfits and fails live
  (2211.03107); results flip across random seeds (1709.06560). RL's real win is execution,
  not alpha.
- **What works (accessible to a solo futures trader):** rules-based risk engine + ONE
  simple economically-motivated signal (time-series momentum is the one factor a single-
  instrument futures trader can run -- NYU TSMOM; or mean-reversion) + SCHEDULED
  walk-forward retrain with purged/embargoed CV + Deflated Sharpe. LLM advisory-only.
  Realistic good result after costs: Sharpe ~0.8-1.5; ~95% of backtests fail live.

## Architecture ranking (most->least likely to succeed)
1. Rules risk + simple economic signal (TSMOM/mean-rev) + scheduled validated retrain -- BEST
2. Hybrid: rules risk + supervised-ML signal + **LLM as context/analysis ONLY** (never sizes/enters) -- GOOD
3. Supervised-ML + scheduled retrain -- MODERATE
4. Evolutionary/genetic search -- LOW (data-dredging)
5. Offline-RL directional policy -- VERY LOW
6. **LLM-agent decision-maker / online self-learning -- NEAR ZERO (the literal vision)**

## Non-negotiable guardrails (any autonomous version)
1. Purged+embargoed combinatorial CV + Deflated Sharpe; track # variants tested.
2. NO online self-updating in the risk path. Retrain on a schedule, held-out validation, human sign-off.
3. LLM stays ADVISORY -- never sizes, enters, or exits.
4. Hard model-independent risk limits + kill-switch (already built v13-v15) + auto-flat before Tier-1 news.
5. Every signal needs an economic rationale (not data-mined).

## Prop-firm operational reality (can end the account regardless of edge)
- **VERIFY TradeDay's automation + overnight rules before building "no human overnight."**
  Apex BANS fully-automated funded trading (human must approve each entry); MFFU allows
  algo on eval+funded (no HFT/copy). TradeDay unknown -- confirm on their help center.
- TradeDay uses EOD trailing drawdown (per config) -- friendlier to overnight holds than
  Apex-style intraday trailing. Good for an overnight bot IF automation is allowed.
- Base rates: Brazil futures study -- 97% of >300-day index-futures day-traders lost money.

## DECISION (how we build, given Connor accepts eval-fee risk & wants his vision tested)
Build **Architecture #2 (the survivable, close-to-vision hybrid)**, and test the LLM's
judgment HONESTLY via **shadow mode**:
- Deterministic/ML seed edge (walk-forward validated) makes the real caged trades.
- LLM agent does the chart analysis + would-be decisions in SHADOW -- logged & scored vs
  outcomes on the live account, risking NOTHING, until it proves (on Connor's own data)
  it beats the baseline. Promote to live votes only if earned.
- "Self-improvement" = memory/playbook (advisory) + scheduled retrain, NOT online weight
  updates. Risk cage is absolute and model-independent.
This gives Connor his AI-analyst vision, guarantees it can't blow the eval, and lets his
own account settle whether the LLM adds edge -- at bounded cost.
