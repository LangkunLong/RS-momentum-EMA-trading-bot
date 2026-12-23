# Multi-generation GEPA researcher comparison

Issue #172 compares how A0, M1, and GEPA improve the instructions and notes used to generate trading hypotheses. Each researcher runs the same two-step episode. It proposes one legal strategy change from P0, receives the backtest result and receipt-linked diagnostics, then proposes a follow-up that acknowledges the first result. The existing M1 evaluator scores both proposals under base and stress costs. The original 27-dispatch M1 campaign uses its existing defaults. The comparison has its own explicitly reserved dispatch limits.

## What GEPA controls

The comparison pins GEPA 0.1.4. The earlier proof of concept stopped after one reflection, evaluated a single selection episode, and used the M1 revision prompt for every mutation. The new adapter uses GEPA's native Pareto parent selection, independent mutation sampling, strict development improvement criterion, and validation ranking. Two selection episodes let specialists in different periods compete. GEPA's component selector can update both instructions and notes in one structured call. The adapter connects its public `ReflectionLM` hook to the existing journaled OpenRouter request, revision schema, and evidence validation. Native merging is optional upstream and disabled here. Each child in this study has one recorded parent, and multiple parents can produce descendants in the same generation. [Pinned GEPA source](https://github.com/gepa-ai/gepa/tree/8b0ce6cd99a234f6b74daf37558a2ac0ce18f975)

GEPA's default reflection prompt asks for reusable patterns across examples. M1 asks for a measured weakness and a corresponding change. The latter focuses a revision on one observed failure, which might limit changes supported jointly by several episodes. The `reflective` prompt asks for reusable patterns, preserves successful reasoning, and considers negative and sparse evidence across episodes. Both prompt modes receive the same compact development evidence, use the same output schema, and spend one call per mutation attempt. The proposed first paid block uses `--gepa-reflection m1` to isolate the optimizer. A second, separately approved block can change that flag to `reflective` and hold the other settings fixed. The synthetic worker produces scripted replies in both modes, so prompt effectiveness requires real inference.

## Synthetic verification

```sh
python -m pip install -r requirements-lock.txt '.[gepa]'
python -m scripts.gepa_research synthetic --output "$new_synthetic"
python -m scripts.gepa_research synthetic --gepa-reflection m1 --output "$new_prompt_control"
python -m pytest -q --no-cov -m 'not integration'
```

The pinned engine runs on M1's deterministic synthetic fixture at seed 172. It produced two siblings from A0, then one descendant from each sibling. The native parent indices were `[[null], [0], [0], [2], [1]]`. Best selection fitness rose from 0.939 to 1.811 percentage points over the two generations. The observed work was 40 proposal and four reflection calls for GEPA, 32 and four for M1, and 40 and zero for A0. M1 skipped one previously tried researcher. GEPA counted 24 metric evaluations, including eight cached parent episodes with no additional proposal dispatch. A separate synthetic evaluation loaded the frozen researcher for each arm and ran one episode after search. M1 and GEPA each scored 1.593 percentage points and A0 scored zero. The scripted hypotheses verify lineage, replay, accounting, and data separation. Real model quality and historical utility remain open.

## Historical comparison protocol

Use the four pre-registered half-year episodes below. Each has its own chronological prefix and at least 200 preceding SPY sessions for warmup. Adjacent prefixes must agree on their shared observations.

| Purpose | Start | End |
| --- | --- | --- |
| Reflection and development comparison | 2021-01-04 | 2021-06-30 |
| Reflection and development comparison | 2021-07-01 | 2021-12-31 |
| Select a researcher | 2022-01-03 | 2022-06-30 |
| Select a researcher | 2022-07-01 | 2022-12-30 |

GEPA sees development traces and selection scores. M1 sees the same development evidence in its revision prompt and uses its existing incumbent-versus-challenger selection gate. Both arms apply the M1 validity, score gain, and token gates against A0 when freezing the researcher for independent evaluation. Each candidate gets one model draw per episode in the evolving arms. GEPA reuses that draw when it revisits a parent. Distinct proposals for the same strategy can reuse deterministic receipts. Each arm has its own receipt cache and journal. A0 repeats the fixed researcher as a baseline for sampling variation. A structurally invalid or incomparable episode gets GEPA fitness −1, below a valid zero. The original score and nulls are preserved in the journal.

| Arm | Research opportunities with two generations and two mutations per GEPA generation | Maximum dispatches |
| --- | --- | ---: |
| A0 | Five draws per episode with the frozen prompt | 40 proposals |
| M1 | A0 and up to four sequential challengers on all four episodes | 40 proposals + 4 revisions |
| GEPA | A0 and up to four challengers, with only development improvements evaluated on selection | 40 proposals + 4 reflections |

Each arm has a ceiling of 88 executed base or stress scenario backtests, including P0. GEPA may use fewer proposal calls when native selection rejects a mutation early. Compare generation and episode scores at equal observed cumulative resources. Report native metric calls, actual model dispatches, cached episodes, strategy repeats, actual and cached scenario evaluations, tokens, USD, and elapsed time. Report both positive and refuted hypotheses. For hypothesis quality, export the blinded pre-experiment packets and use the #171 four-part rubric with independent reviewers. A refutation is useful when the hypothesis passes all four checks and the measured result refutes its prediction. Use offered proposals as the yield denominator and keep invalid and duplicate rates visible. Run one paired block first, then consider seeds 173–174 with rotated arm order and frozen route settings if the pilot supports more spend.

The historical complete-bar universe uses information about roster coverage through 2025. A point-in-time universe and independently reserved episodes are needed for a generalization claim. Use the separate `holdout-plan` and `holdout-run` commands with genuinely unseen data chosen by the custodian. These commands require a completed search and its journaled researcher hashes. They run research proposals with the frozen instructions and publish an independent score for each arm. The search supports only the four 2021–2022 prefixes. The old 2025 audit is ineligible for a new independent test.

## Prepare and approve one paid block

Prepare the four prefixes from the existing M1 development bundle ending December 2022. Use `--retrospective-smoke` only when the supplied universe is retrospective. Keep final evaluation inputs in the custodian environment until the search finishes.

```sh
python -m scripts.gepa_research prepare --source "$m1_development_bundle" --output "$search_input"

python -m scripts.gepa_research plan --data-root "$search_input"   --approval "$search_approval" --seed 172 --generations 2 --mutations 2   --gepa-reflection m1 --feedback enriched > "$search_plan"

python -m scripts.gepa_research run --data-root "$search_input"   --approval "$search_approval" --seed 172 --generations 2 --mutations 2   --gepa-reflection m1 --feedback enriched --approved-plan-sha256 "$approved_search_digest"   --output "$new_search_output"

python -m scripts.gepa_research review --output "$new_search_output" > "$review_packets"
python -m scripts.gepa_research review --output "$new_search_output" --reviews "$votes"
```

The OpenRouter endpoint catalog listed `moonshotai/kimi-k3.1-pro-20261023` on `wafer/us`, with structured output, reasoning, and completion controls. A draft for 128 dispatches at price ceilings of $0.23 per million input tokens and $9.00 per million output tokens reserves 1,048,576 input tokens and 4,096 output tokens per call, up to 90 worker seconds per call, 134,742,016 tokens, 11,520 worker seconds, and $35.58866944 in total. The existing transport reserves the route's full published input context. The plan digest binds the input hashes, source and runtime, route, prompt mode, and budget. A route check and the prepared data hashes must be confirmed before the operator approves the digest. A timeout or unknown usage halts the comparison and leaves a partial, journal-backed report. The output directory is single-use.

For a new comparison after a rate limit, pass `--dispatch-interval-seconds` to both `plan` and `run` to space dispatch starts across all arms. Include earlier dispatch intents in the approval's `prior_dispatch_intents` when using the same aggregate budget. An unresolved intent from the previous comparison stays in its original journal.

After search researchers are frozen, plan the separately budgeted independent evaluation. Use a prepared chronological prefix per episode and repeat `--episode START END PREFIX` for additional unseen episodes.

```sh
python -m scripts.gepa_research holdout-plan --search "$new_search_output"   --episode "$start" "$end" "$heldout_prefix" --approval "$heldout_approval" > "$heldout_plan"

python -m scripts.gepa_research holdout-run --search "$new_search_output"   --episode "$start" "$end" "$heldout_prefix" --approval "$heldout_approval"   --approved-plan-sha256 "$approved_heldout_digest" --output "$new_heldout_output"
```

The workspace verification used synthetic data and mocked API requests. Historical search awaits the real 2021–2022 bundle and explicit budget approval. Keep M1 in service while the paired historical and independent results are pending.
