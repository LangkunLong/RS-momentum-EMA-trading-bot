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

## Compare deterministic memory

Freeze explicitly approved donor model-arm journals before starting an independent study. Supply source directories in oldest-to-newest order. Each must contain an `events.sqlite3` from the development-only diagnostic feedback study. Use the same snapshot on `control` and `run` when running both.

```sh
python price_volume_feedback.py memory-snapshot \
  --source "$donor_one/pair-1/enriched" --source "$donor_two/pair-1/enriched" \
  --output "$memory_snapshot"
python price_volume_feedback.py run --comparison memory --memory-snapshot "$memory_snapshot" \
  --pairs 1 --data-root "$development" --output "$memory_study" --approval "$approval"
```

`memory` pairs enriched immediate-predecessor feedback with deterministic ranked memory. `recent` pairs latest-eligible memory with ranked memory. Both comparisons share the same diagnostic packing policy and reserve up to 3 KiB for historical evidence within the existing request cap. Use `--comparison memory` without a snapshot to compare older results within each arm's own session. The default `diagnostics` comparison continues to run aggregate versus enriched feedback.

A snapshot pins each donor through its last finalized proposal, with an ordered source manifest and exact prefix digests. Sources must match the study's development panel, data hashes, A0, and evaluator and diagnostic versions. Keep the input journals with the snapshot for verification and replay. You can update a source path after moving its journal. Its identity, frozen sequence, and digest must still match. The runner rebuilds a local SQLite index from those prefixes on startup and considers only earlier same-arm proposals before each request. This first version supports independent sessions over a matching development input. Distinct data windows require a reviewed evidence compatibility rule.

Structured ranking prefers recorded parent lineage, matching strategy fields and prediction metrics, measured outcomes, and negative evidence, then uses the manifest order and journal sequence for recency. The prompt includes the typed prediction, measured verdict, receipt references, and scope. Full rationale text stays in its original settlement. Duplicates and invalid or incomplete work have distinct labels. Historical evidence does not add proposal parents or change the predecessor verdict requirement. The journals record eligibility, retrieval, omissions, prompt exposure, and citations separately. Replay reconstructs the same requests and reuses their settled responses. Version 1 reports remain readable. Resume a prior version's study on its pinned source revision.

After validating a proposal in a memory arm, the controller also checks the full policy against the approved snapshot, including records omitted from the prompt. It reuses complete base and stress receipts when the data, panel, evaluator, cost scenarios, and Python and pandas versions match. If complete receipt pairs conflict, the controller evaluates the policy again. It computes the new proposal's verdict against its own parent and prediction. The report counts reused scenarios as `receipt_cache_hits` separately from `candidate_scenario_evaluations`. Each reused result retains the donor journal identity, receipt ID, sequence, and digest.

## Read and score

```sh
python price_volume_feedback.py report --output "$feedback_study"
python price_volume_feedback.py report --output "$feedback_study" --review-packets > review-packets.json
python price_volume_feedback.py report --output "$feedback_study" --reviews reviews.json
```

Each chain has a separate SQLite journal. The root journal stores P0 and study settings. A `diagnostic_packet` links each projection to its `policy_evaluated` or `policy_evaluation_reused` receipt by event ID and canonical SHA-256. The dispatch intent retains the exact canonical input and model settings before evaluation. The provider framing and schema follow from the pinned transport source. The response and usage are separate settlement events.

The review export shows the information visible before each comparable experiment, the proposed change and its prediction. Hand reviewers a copy of this export without the outcome report. Save one object per exported review ID with a Boolean for each of the four rubric keys listed in the export. Check the factual citation, rationale for one isolated change, falsifiable prediction, and measurement that distinguishes the proposed explanation. A complete four-pass review counts even if the hypothesis was refuted. Record adjudicated votes after reconciling reviewer disagreement. The report leaves informative yield null until all reviewable slots for that arm have scores. Invalid, duplicate or noncomparable slots stay in the denominator. Inspect paired results, metered tokens and costs, and the listed prior references before interpreting any difference.

## Diagnostic conventions

- Sharpe uses sample standard deviation and net daily portfolio returns, including flat sessions, with zero risk-free rate. Sortino uses a zero daily target and the root mean squared downside over all sessions. Both use 252 sessions and need at least two observations and a positive denominator. Serial dependence limits interpretation of annualized ratios.
- Closed-trade statistics use net dollar P&L. A zero loss denominator yields an undefined profit factor. Holding periods count market sessions from entry to exit. Open positions contribute to marked equity and are excluded from closed-trade summaries. The full journal stores fixed quantiles, counts, coverage and the reason for each unavailable ratio.
- Drawdown, exposure, costs and turnover describe observed rows. Partial receipts are marked, carry missing-session counts, and have no comparable deltas. Recorded coverage and the evaluator's incomplete reason accompany partial results.
- Feature buckets use prior-close bars through the signal immediately preceding a recorded buy. Fixed edges apply across scenarios. Counts show matched and excluded entries and flag buckets with fewer than five closed trades. The observed outcomes are conditional on simulated selection and fills.
