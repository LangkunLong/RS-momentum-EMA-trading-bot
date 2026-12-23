# GEPA researcher comparison for issue #172

## Feasibility

The optional dependency pins GEPA 0.1.4, released under MIT. The base wheel supports Python 3.10–3.14 and declares no mandatory third-party dependencies. Its built-in named model backends use the optional LiteLLM integration. The adapter uses GEPA's public `optimize` interface and custom text proposer. Optimize Anything offers a higher-level evaluator and side-information interface. The lower-level adapter lets the controller supply trace-free validation batches, retain exact M1 receipts, and use the same structured revision contract for GEPA and M1. GEPA owns the train-side improvement check, candidate pool, and validation ranking. [Pinned source](https://github.com/gepa-ai/gepa/tree/8b0ce6cd99a234f6b74daf37558a2ac0ce18f975) · [GEPA paper](https://arxiv.org/abs/2507.19457) · [Optimize Anything paper](https://arxiv.org/abs/2605.19633)

The two mutable fields are the researcher's `instruction` and `research_notes`. The existing M1 validator binds each revision to its parent and the evidence actually supplied. A separate controller owns the data, P0, legal strategy changes, receipts, scoring, and usage. GEPA receives development trajectories and validation fitness. In 0.1.4, the default batch adapter requests traces even for post-mutation validation. This adapter supplies its own batch method to keep validation traces in the journal. A failed reflection settles or leaves an unresolved M1 intent, stops the comparison, and cannot trigger GEPA's internal reflection retry.

## Synthetic verification

```sh
python -m pip install -r requirements-lock.txt '.[gepa]'
python -m scripts.gepa_research synthetic --output /absolute/path/to/new-gepa-smoke
python -m pytest -q --no-cov tests/test_price_volume_gepa.py
```

The demo runs the real pinned GEPA engine and M1 evaluator over the existing synthetic prices. The scripted worker steers the initial researcher toward volume thresholds and the revised researcher toward shorter exits. At seed 172, A0's validation score was zero. Both revisions scored 0.0157534, or 1.57534 percentage points of M1 research utility. Both revision arms used eight proposal dispatches and one reflection dispatch. GEPA used four metric calls. This is a scripted end-to-end check. The HTTP mock separately verifies both request types through the existing OpenRouter transport, including the pinned route, prices, usage, and absence of fallback.

## Proposed historical protocol

The first paid comparison is one paired engineering run. Review this protocol with the #171 literature work and sign off on the exact plan before dispatch. The 2021–2022 and 2023–2024 episodes reproduce the existing M1 development and selection boundaries, respectively. Each input is a separately prepared chronological prefix with at least 200 SPY sessions before the start. The selection prefix must reproduce the development prefix's observations. Have the data custodian prepare the prefixes outside the experiment environment if the saved source contains the 2025 audit. Keep the original audit bundle, old audit receipts, and market data beyond the selection cutoff outside the experiment. The 2023–2024 window was already used by historical M1, and the complete-bar roster screened through 2025 introduces retrospective selection. Generalization requires a fresh point-in-time universe and a separate untouched evaluation.

Each episode offers two hypotheses on the same data and from the same P0 strategy. Each can change exactly one field in the existing M1 grammar. The second proposal must acknowledge the first result and use it to design a follow-up. Both proposals are scored under the original base and stress cost scenarios. The episode score is M1's mean of the two gated utilities. The GEPA scalar uses −1 for structurally invalid or incomparable episodes so they rank below a valid zero. Journaled M1 scores and nulls retain their original values. Candidate test failures, duplicate attempts, and realized versus planned work stay visible.

| Arm | Development and selection opportunity | Revision and decision |
| --- | --- | --- |
| Frozen A0 | Two episodes per split, always from A0 | Record repeated A0 samples with zero revision calls |
| M1 | Evaluate A0 and one validated challenger on both splits | Use M1's existing revision prompt, validator, and selection gain and token gates |
| GEPA | Evaluate A0 and a potential challenger on development. Offer the challenger a selection episode if GEPA accepts the training improvement. | Use one GEPA mutation via the same revision transport and schema. Apply the M1 selection gates to GEPA's best validation candidate |

The M1 control runs its existing revision mechanism within the same two-step proposal episode used by the other arms. The original historical campaign used independent proposals for selection, and GEPA naturally evaluates its seed on validation first. GEPA can use fewer opportunities when the challenge ties, loses, or is invalid. Record these differences and compare at matched observed budgets. The cap is four offered episodes and 20 actual scenario backtests per arm, including that arm's P0. Each arm keeps its own journal and deterministic policy receipt cache. Cached scenarios still count toward offered work and are reported separately. The combined cap is 24 proposal and two reflection dispatches, with the same dated OpenRouter model, exact provider endpoint, prices, reasoning settings, and per-call token and time reservations. The approval must fit all 26 calls before any dispatch.

Use `enriched` for all three arms in the first block. It attaches a compact view of #171's deterministic diagnostic projection, including missingness, defined risk and trade measures, and exit counts for both cost scenarios. Full projections and the exact rendered request data are in the SQLite journal. A follow-up block can use `aggregate` for all arms to test feedback separately from optimizer choice. Use the same data, budget, and route within each matched block. Independent paired repetitions would use seeds 172–174 with rotated arm ordering and distinct eligible episodes where possible. GEPA's seed controls local sampling and arm order. Provider sampling can vary within a seed.

For each arm, plot valid, comparable episode score against cumulative proposals, reflections, executed and cached scenarios, tokens, metered dollars, and wall time. Compare paired results by split, and report individual runs plus range or variance across repeats. Report zero or tied scores as observed. Include invalid and duplicate rates, both cost scenarios, and whether the follow-up addressed a rejected prediction. Use the #171 rubric for blind review if classifying proposal quality. As a separate reference, the #171 seeded neighbor search or the 90-policy exhaustive grammar can show what simpler search achieves on the same development data and costs. Report its backtest budget and the different task it answers. An adoption decision needs repeatable improvement under matched resources and independent evidence. The synthetic result establishes integration.

## Prepare an approved run

Run `prepare_research_prefix` in the data-custodian environment with ends `2022-12-30` and `2024-12-31`. The #171 `price_volume_feedback.py prepare` and M1 `price_volume_research.py prepare` commands produce these respective prefixes. Use their explicit retrospective option if working with the historical complete-bar roster. Use the existing M1 approval JSON with a dated `model_snapshot` and exact `endpoint`. The historical Kimi snapshot is a candidate route for operator review. Its present availability and approved price are pending.

```sh
python -m scripts.gepa_research plan --development "$development" --selection "$selection" \
  --approval "$approval" --seed 172 --feedback enriched > "$plan"

python -m scripts.gepa_research run --development "$development" --selection "$selection" \
  --approval "$approval" --seed 172 --feedback enriched \
  --approved-plan-sha256 "$approved_digest" --output "$new_output"
```

`plan` does local validation and prints the exact digest for review. The digest binds source hashes, data hashes, package versions, seed, feedback mode, conditions, model route, and budget. `run` requires the matching approved digest and writes to a new directory. It uses the normal OpenRouter credential binding and M1 journal. Review `report.json` for cumulative score and usage and each arm's `events.sqlite3` for dispatch intents, settlements, candidate lineage, and receipts. A partial report preserves completed work. Inspect and reconcile ambiguous usage before authorizing another run.
