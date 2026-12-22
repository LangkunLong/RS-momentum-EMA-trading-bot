# Operating the M1 research loop

The [M1 closeout](m1-closeout.md) records the completed historical campaign, the researcher selection decision, and the reproduction evidence.

## Repository audit

The starting revision was `a5951095451f194443bd4554f41d188883407975`, verified against GitHub's `main`. The canonical CANSLIM paper and historical paths are separate from M1. V5 introduced point-in-time data contracts, a versioned strategy interface, an isolated evaluator, native role feedback, and a separate provider/admission ledger. Its September development campaign reached preparation and then failed at the execution-context identity check before paid dispatch. In a later V5 two-round study, a primary dispatch claim was recorded, but the response and authoritative usage were unavailable. The first study also exposed a prospective price-unit error in the grant. Preserve the distinction between a reserved slot, an attempt, a metered response, and a completed evaluation. [V5 campaign handoff](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/blob/9e6d6da3553c684d919369c52e6652571af2ab52/docs/superpowers/handoffs/2026-09-09-pit-optimizer-v5/README.md) · [V5 incident closeout](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/blob/9e6d6da3553c684d919369c52e6652571af2ab52/docs/superpowers/handoffs/2026-09-23-v5-study-one-incident.md)

M1 intentionally carries forward fewer pieces. Its research controller freezes P0 and A0, accepts structured price/volume rule changes, evaluates them in a local simulator with the shared friction primitive, and records proposals, revisions, and results in one append-only SQLite journal. M1's first saved run stopped with incomplete P0 before dispatch. The subsequent complete-bar bundle produced eight complete P0 receipts before the first worker dispatch failed. The original data and campaign journal were retained outside Git. The merge record establishes the stop and unknown usage. The exact historical worker error remains unresolved. Changes here use a new campaign directory. The old journals remain readable through the report reader. [M1 design and data amendment](price-volume-m1-spec.md) · [M1 merge](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/pull/170)

The Linux reproduction on clean main failed five campaign tests at the unconditional `msvcrt` import. The new controller uses an OS-native exclusive lock on Windows and Linux. The old experiment schema permitted prose-only predictions and did not permit citing the preceding receipt during sequential research. The retry path repaired here binds accepted instructions, frozen inputs, the exact request, and measured outcomes. A second sequential proposal must cite and acknowledge the preceding hypothesis verdict and choose a previously unmeasured policy. Opening decisions now use the opening price and applicable identity and membership. Closing OHLCV can invalidate a receipt after a modeled fill and never determines whether the order was sent at the open.

## Data and chronology

| Stage | Evaluation dates | Access |
| --- | --- | --- |
| Development | 2021-01-04 through 2022-12-30 | Research and controlled sequential experiments |
| Selection | 2023-01-03 through 2024-12-31 | Frozen comparison gate, with only the verdict available during self-revision |
| Final audit | 2025-01-02 through 2025-12-31 | Separate command once both research policies are frozen |

These stages retain the M1 dates and both cost scenarios of 10 and 25 basis points per side. The research bundle contains only the pre-audit prefix. The audit command verifies the shared prefix against the frozen journal, then runs P0 and both frozen researchers. Audit proposal packets contain only frozen development evidence. Each proposal is dispatched independently without receiving P0 audit metrics or another audit proposal's result. Keep the audit source mounted only in the audit custodian's environment and expose it only for `prepare` and `audit`. The worker has no file access or tools.

The December complete-bar bundle is a valid engineering input. Its availability filter was computed through 2025, so early panels inherit a retrospectively selected ticker roster. Use `--retrospective-smoke` with that bundle. Its derived prefix preserves the retained roster and bars and marks the campaign evidence as retrospective. An audit score on that cohort cannot establish an unbiased research-policy improvement. For inference about the policy, supply a point-in-time source or a separately curated universe whose eligibility decisions use only information available at each applicable cutoff. Preserve point-in-time membership changes, inactive and delisted tickers, as-of identities, and missing observations. An unresolved held-symbol data gap yields an incomplete receipt. Price returns exclude established dividend accounting and the friction rates are scenario assumptions.

## Commands

Use Python with the repository dependency set. Preserve the source input and original campaign directories. Put the derived prefix and new campaign output in new directories outside the repository.

```bash
python price_volume_research.py inspect --data-root "$audit_bundle"
python price_volume_research.py prepare --data-root "$audit_bundle" --output "$research_bundle"
python price_volume_research.py run --data-root "$research_bundle" --output "$campaign" --approval "$approval"
python price_volume_research.py resume --output "$campaign" --approval "$approval"
python price_volume_research.py audit --data-root "$audit_bundle" --output "$campaign" --approval "$approval"
python price_volume_research.py report --output "$campaign"
```

Add `--retrospective-smoke` to `prepare` for the approved December complete-bar bundle. `prepare` is run by the data custodian. Transfer only its output to the optimization environment. The research stage ends at `awaiting_audit`. The audit stage uses the same approved model settings, frozen worker/evaluator source, and remaining campaign budget. Resume replays settled calls. Preserve a durable intent without an authoritative result and stop further dispatch, even if the provider receipt is missing. A combination of `events.sqlite3`, `report.json`, and the isolated inputs preserves valid, rejected, incomplete, and invalid experiments.

## Campaign approval and accounting

The live controller supports an OpenAI Responses snapshot with `OPENAI_API_KEY` or an exact OpenRouter provider route with `OPENROUTER_API_KEY` or `OPENROUTER`. Both routes disable tools and retries. OpenAI Responses disables response storage. OpenRouter disables fallback routes and checks the selected provider's published pricing, context limit, and structured-output support before every dispatch. The historical Codex CLI adapter lacks a provider token or dollar ceiling. The operator must authorize the fixed model and budget before launch. Put the following fields in the approval JSON. Keep credentials out of the file.

| Field | Meaning |
| --- | --- |
| `model` | Dated OpenAI Responses snapshot or an OpenRouter model ID that supports structured outputs and medium reasoning |
| `provider`, `endpoint` | OpenRouter only. Use `openrouter` and the exact provider endpoint tag, such as `deepinfra/bf16` |
| `model_snapshot` | Optional exact dated release advertised by the pinned OpenRouter endpoint |
| `input_tokens_per_call`, `output_tokens_per_call` | Positive integer ceilings. For OpenAI, count the structured request before generation. For OpenRouter, reserve the route's full advertised context. Both enforce the API output limit |
| `total_tokens` | Combined reservation ceiling across optimization and audit |
| `input_usd_per_million`, `output_usd_per_million`, `total_usd` | Decimal strings. Use verified upper-bound standard-tier rates for the approved model |
| `seconds_per_call`, `total_worker_seconds` | Positive integer bounds for model-call wall time and cumulative reservations. The per-call ceiling is at most 180 seconds |
| `revision_generations` | Optional count from one to three. Three is the default. |
| `prior_dispatch_intents` | Optional count of earlier dispatches charged against the same approval. The controller includes them in the intent and reservation ceilings. |

The controller maintains a 27-intent protocol cap. Reserve enough for 12 fixed slots plus five slots per approved revision generation. One revision generation needs 17 slots. The controller conservatively reserves the full input/output envelope, undiscounted cost, and worker time for each intent. The report preserves reservations, authoritative token usage where available, OpenRouter-reported costs, and a quote-based spend estimate. Provider billing should be verified independently. Locally, the fixed number of proposals and two scenarios bound the number of evaluations. No paid campaign is necessary to run the smoke demonstration.

## Evidence and acceptance

Run the reproducible engineering demo with two independent journals.

```bash
python -m scripts.m1_offline_demo --output /absolute/new/m1-evidence
```

The demo uses synthetic market inputs, deterministic worker responses, and the actual simulator, campaign journal, validation, revision gate and audit. It verifies an accepted revision, a rejected price/volume hypothesis, a different follow-up tied to the rejected receipt, a subsequent supported hypothesis, chronological audit release, and identical complete reports across two independent campaigns. The demo is software evidence.

For a model-authored historical campaign, completion requires baseline and candidate receipts with real fills and costs, reproducible evaluation of the recorded policies, a valid follow-up citing its predecessor, frozen audit inputs, verified usage and budget, and completed or explicitly inconclusive research comparisons. An accepted revision is unnecessary for completion. Each preregistered hypothesis owns a metric, direction, and minimum effect measured in both scenarios. The research-policy selection gate still uses the original CAGR and drawdown utility and selection margin. Software operation, the result of a research-policy comparison, and historical strategy behavior are distinct outcomes.

A two-proposal audit can report a gate outcome under these dates and budgets. For credible policy-level inference, preregister a minimum effect, a sample size based on a development-only variance estimate, and a paired comparison over multiple untouched market episodes. Match model snapshot, computational envelopes, call counts, and per-arm token ceilings. Freeze the rubric and candidate policy before accessing held-back episodes. Use paired episode-level uncertainty intervals and report token use, valid/comparable fraction, inactivity, turnover, drawdown and regime sensitivity. The two samples in M1 do not provide an estimate of between-episode variance. Preserve unsuccessful runs in the analysis.
