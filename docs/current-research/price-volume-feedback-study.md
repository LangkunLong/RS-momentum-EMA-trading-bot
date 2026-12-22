# Price/volume diagnostic feedback study

Issue #171 compares whether deterministic feedback changes the experiments proposed by the frozen A0 researcher. The study calls the existing simulator, proposal validator, utility, model transports and journal. It uses separate output from the historical M1 campaign. Three paired chains currently repeat the same development episode, so variation across pairs measures model sampling on this data. The pilot supports a descriptive comparison.

## Run the study

Build the development prefix from the authorized saved market bundle. Use `--retrospective-smoke` for the previously approved December complete-bar roster. A custodian can prepare the prefix outside the study environment if the source contains restricted evaluation periods. The runner checks the manifest, session cutoff, bars, membership and identity dates before it will dispatch.

```sh
python price_volume_feedback.py prepare --data-root "$saved_bundle" --output "$development"
python price_volume_feedback.py control --data-root "$development" --output "$feedback_study"
python price_volume_feedback.py run --data-root "$development" --output "$feedback_study" --approval "$approval"
```

`control` evaluates the seeded legal-neighbor search and P0 without calling a model. Running `run` after `control` reuses those receipts. Use the same arguments to resume after an interruption. An unsettled dispatch or unknown usage stops the study. The approved model and settings, code hashes, input hashes, A0, grammar, costs and panel are bound to the study at start. OpenRouter runs require a pinned dated route snapshot. Each model arm offers four sequential slots per paired chain, for up to 24 model calls across both arms and 24 candidate-scenario evaluations per arm, with P0 computed once. For a one-pair synthetic smoke test, pass `--pairs 1` to both `control` and `run`. The controller checks both the combined reservation and the per-request envelope. Live calls require operator approval of route, prices, and total token, dollar and time reservations.

Each model request includes P0 and its immediate predecessor if available. The predecessor's outcome applies to the exact parent tested. Both arms use the same request structure, except the enriched arm also receives diagnostic projections and within-receipt comparisons. Optional diagnostic details are dropped in paired scenario blocks when the request fills. The packet lists omissions and the full projection remains in the journal. An invalid or duplicate response consumes its original slot. Cached and invalid work is reported separately from executed scenario evaluations.

## Read and score

```sh
python price_volume_feedback.py report --output "$feedback_study"
python price_volume_feedback.py report --output "$feedback_study" --review-packets > review-packets.json
python price_volume_feedback.py report --output "$feedback_study" --reviews reviews.json
```

Each chain has a separate SQLite journal. The root journal stores P0 and study settings. A `diagnostic_packet` links each projection to its `policy_evaluated` receipt by event ID and canonical SHA-256. The dispatch intent retains the exact canonical input and model settings before evaluation. The provider framing and schema follow from the pinned transport source. The response and usage are separate settlement events.

The review export shows the information visible before each comparable experiment, the proposed change and its prediction. Hand reviewers a copy of this export without the outcome report. Save one object per exported review ID with a Boolean for each of the four rubric keys listed in the export. Check the factual citation, rationale for one isolated change, falsifiable prediction, and measurement that distinguishes the proposed explanation. A complete four-pass review counts even if the hypothesis was refuted. Record adjudicated votes after reconciling reviewer disagreement. The report leaves informative yield null until all reviewable slots for that arm have scores. Invalid, duplicate or noncomparable slots stay in the denominator. Inspect paired results, metered tokens and costs, and the listed prior references before interpreting any difference.

## Diagnostic conventions

- Sharpe uses sample standard deviation and net daily portfolio returns, including flat sessions, with zero risk-free rate. Sortino uses a zero daily target and the root mean squared downside over all sessions. Both use 252 sessions and need at least two observations and a positive denominator. Serial dependence limits interpretation of annualized ratios.
- Closed-trade statistics use net dollar P&L. A zero loss denominator yields an undefined profit factor. Holding periods count market sessions from entry to exit. Open positions contribute to marked equity and are excluded from closed-trade summaries. The full journal stores fixed quantiles, counts, coverage and the reason for each unavailable ratio.
- Drawdown, exposure, costs and turnover describe observed rows. Partial receipts are marked, carry missing-session counts, and have no comparable deltas. Recorded coverage and the evaluator's incomplete reason accompany partial results.
- Feature buckets use prior-close bars through the signal immediately preceding a recorded buy. Fixed edges apply across scenarios. Counts show matched and excluded entries and flag buckets with fewer than five closed trades. The observed outcomes are conditional on simulated selection and fills.
