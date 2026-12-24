# Recursive researcher comparison on the #179 episode runner

Issue #172 compares three ways to choose researcher instructions and notes. A0 keeps the original researcher from #168. M1 proposes sequential revisions and applies its existing incumbent/challenger gates. GEPA 0.1.4 samples parents from its Pareto frontier, reflects on measured development episodes and evaluates mutations before updating the frontier. The new entry point is `scripts.researcher_comparison`. The [earlier comparison guide](gepa-comparison.md) records the two-proposal experiments and their original scores.

All researchers now use the #179 episode API. The controller supplies a frozen instruction/notes artifact and pins its full hash, task role, causal input prefix, strategy and episode profiles, model settings and context allowance in the journal. All three arms can start at P0 or build on a complete comparable strategy from earlier in that episode. The 90-policy grammar, paired-cost evaluator, enriched immediate feedback and memory-off treatment are shared. An invalid or repeated proposal uses a slot. Resume reuses settled inference and receipts. [Original M1 results](m1-closeout.md) · [#179 implementation and smoke test](inner-loop-179.md)

Both optimizers receive development traces with actual edits, forecast verdicts and measured contrasts against the parent and P0. They share the reference-relative search metric and the incumbent gate on adaptive selection. GEPA can rewrite the research method based on the evidence. Production episodes leave the choice of parent and experiment to the researcher. Experiment contracts and strategy evaluation stay controller-owned. The attribution contract identifies which prior experiment supplied a cited metric even when the next proposal starts from P0. Structured attribution failures are flagged for review and the measured strategy result still counts.

## Reference fitness qualification

`researcher-fitness/reference-win-v1` compares the best observed #177 feasibility-first ordinal key against a frozen task-local distribution of terminal keys. The score is probability of a win plus half the probability of an exact tie. It leaves the best eligible M1 improvement as a separate endpoint. Ordinal keys are compared at full precision. There are no weights on risk, return or activity. Reference policy scores, their outcome distribution and selection evidence stay out of proposal and revision prompts.

The assessor measures all 90 policies in both cost scenarios using the pinned strategy profile. Conventional search chooses uniformly among distinct untested strategies reachable in one edit from an authorized parent. It has the same offered slots and scenario allowance as a researcher. The three-slot comparison enumerates every legal path. The five-slot comparison uses 8,192 deterministic trajectories with seeds starting at 172. A second bank starts at 8,364. Both banks use the same legal search and count one ticket per reachable policy. No bank uses model inference. Oracle measurement is recorded as assessor work. [Strategy score contract](strategy-scoring-177/contract-v0.1.md) · [Researcher fitness rationale](researcher-evaluation.md#a-gepa-compatible-researcher-fitness-hypothesis)

An episode that settles all slots and produces no rankable proposal from its own outputs earns a fitness of zero. Interrupted inference, uncertain usage and missing or incompatible measurements yield a missing comparison and stop the matched campaign. P0 remains the zero fallback for achieved improvement in a comparable episode. A positive reference score may reflect smaller losses within the M1 drawdown limit even when eligible discovery is zero. Tied market outcomes remain tied. A high reference score on retrospective tasks cannot establish independent researcher improvement.

To reproduce the calibration, prepare chronological prefixes from the verified M1 bundle ending December 2022. Then run the reference command for each half-year and role. The manifest digest should come from the authorized prefix. Keep full receipts in the assessor directory.

```sh
python -m scripts.gepa_research prepare --source "$authorized_2022_prefix" \
  --output "$search_prefixes" --retrospective-smoke

python -m scripts.researcher_comparison reference \
  --data-root "$search_prefixes/development-h2" --output "$assessor" --manifest-sha256 "$manifest_sha256" \
  --role development --start 2021-07-01 --end 2021-12-31
```

The assessor writes `qualification.json` with M1 zero mass, key counts, saturation, paired tie probability and sensitivity to the second reference bank for both access rules and budgets. Use `reference-multi-step-3.json` or `reference-multi-step-5.json` to pin the chosen horizon before optimization.

### Historical development results

The assessor recalculated 360 base/stress scenarios on the two authorized 2021 half-years with zero inference. The table reports probabilities for uniform multi-step search. The conditional tie rate describes two independent conventional trajectories that both earned zero M1 gain.

| Development task | Slots | Positive eligible M1 discovery | Distinct shadow keys at zero M1 | Shadow tie among two zero-M1 draws | Fitness at or beyond 0.05 / 0.95 | Largest fitness shift in alternate bank |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 H1 | 3 exact | 53.11% | 27 | 9.95% | 9.60% | 0.0050 |
| 2021 H1 | 5 seeded | 73.88% | 24 | 9.29% | 9.83% | 0.0143 |
| 2021 H2 | 3 exact | 13.02% | 51 | 9.84% | 10.06% | 0.0058 |
| 2021 H2 | 5 seeded | 29.88% | 46 | 12.08% | 11.12% | 0.0069 |

Fixed-P0 search earned zero on every H2 trajectory at both horizons. Chained H2 search increased the eligible-hit rate at five slots while the shadow rank still separated 87.92% of pairs tied at zero. Its five-slot zero-M1 trajectories ranged from 0.0004 to 0.6169 in fitness. H2 loses some rank resolution at five slots and the upper tail saturates slightly more. Freeze five slots for the primary historical comparison because eligible discovery is reachable more often in both development windows and zero-M1 trajectories retain useful rank resolution. Keep three slots as the exact conformance control. Selection observations were reserved from the horizon decision.

## Offline optimizer verification

```sh
python -m pip install -r requirements-lock.txt '.[gepa]'
python -m scripts.researcher_comparison synthetic --output "$offline"
python -m pytest -q --no-cov -m 'not integration'
```

The three-slot control uses the #179 chained fixture on adjacent development and selection windows. Scripted A0 and each successive rewrite use distinct policies and the same episode runner. A0 and the first rewrite both achieve zero M1 gain. Their reference fitness rises from 0.0528 to 0.4958. The second rewrite reaches 0.9607 and discovers a positive eligible gain. GEPA's parent indices are `[[null], [0], [1]]`. GEPA and M1 each consume 18 proposal and two reflection dispatches and execute 48 scenario backtests. A0 uses the same 18 proposal slots and 48 scenario backtests. All calls are scripted. The actual selection transition and restart behavior are covered by tests. This demonstrates the interface and acceptance path on known answers. Real-model research quality remains unproven.

A five-slot seeded conformance episode also settled on 2021 H2 using the artifact-aware runner and historical prefix. It executed 12 scenario backtests with zero provider calls. With zero eligible M1 gain it still received a reference fitness of 0.3308. Its evidence shows that the historical packet, slot limit and reference bindings work together.

## Matched historical protocol

| Role | Tasks and draw schedule |
| --- | --- |
| Development | 2021-01-04–2021-06-30 and 2021-07-01–2021-12-31. Only these traces reach reflection. |
| Adaptive selection | 2022-01-03–2022-06-30 and 2022-07-01–2022-12-30. Selection contributes fixed task scores. |
| Independent | At least four nonoverlapping, custodian-reserved point-in-time windows, with two matched draws per frozen arm and identical episode length. The original 2025 audit and its prices are excluded, including from warmup. |

The pre-audit historical prefix is retrospective because the complete-bar roster was screened using later coverage. Search results on it establish feasibility. Historical independent data meeting the policy is currently unavailable in the workspace. These four search windows and the previous M1 selection and audit windows cannot establish independent performance. The independent plan is prepared separately after the search journal freezes A0, M1 and GEPA. The custodian supplies data provenance and exact manifest digests for the independent task set then.

Each optimizer starts at A0 with two revisions, one GEPA mutation per generation, and one evaluator draw per candidate and task. GEPA can skip selection work for candidates that fail its development criterion. M1 uses its original revision loop. Both optimizers apply the existing minimum score-gain and 1.25× selection-token gates to the shared search fitness when nominating a finalist. A0 uses three draws per task to match the proposal and backtest ceilings of the evolving arms. A0 receives no revision calls. The comparison records actual costs and work so unused GEPA budget is visible. Model snapshots, route, proposal cap, memory mode, strategy policy and evaluator are common. Proposal dispatches reserve 2,048 output tokens. Reflection dispatches reserve 8,192 separately, with a single attempt per scheduled rewrite. Both use Kimi K3.1 Pro snapshot `20261023` on OpenRouter `kt/mxfp4`, medium reasoning, provider-default temperature and no provider fallback. The transport checks the route and price ceilings at dispatch.

| Proposed stage | Proposal calls | Reflection calls | Scenario backtests | Total reserved tokens | Reserved worker seconds | Maximum USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Historical search, four tasks | 180 | 4 | 432 | 193,339,392 | 16,560 | $71.1409664 |
| Independent illustration, four tasks and two draws | 120 | 0 | 288 | 126,074,880 | 10,800 | $46.2520320 |

The reservation assumes the provider's full 1,048,576-token input context for every call, 90 worker seconds per call and price ceilings of $0.35 per million input tokens and $9.00 per million output tokens. These are maximum reservations. The independent row is a resource illustration pending eligible data and its own approved digest.

Matching pairs by task and draw ID fixes the comparison schedule. OpenRouter completions are stochastic. The journal records each request, response and meter so a settled result can be replayed exactly.

The four historical references were frozen after 720 offline scenario backtests with zero provider calls. The historical search plan generated for the reviewed Cloud inputs reserves 184 dispatches and $71.1409664. Its digest is `77842459c08a0f108da2eec970901e3193ecd800d8e4e66914e3a978a09c1205`. Regenerate the plan to review any change to inputs, source, runtime, output path or budget.

Each task-manifest entry supplies these fields.

```json
{
  "name": "development-h2",
  "role": "development",
  "start": "2021-07-01",
  "end": "2021-12-31",
  "data_root": "/absolute/path/to/h2-prefix",
  "manifest_sha256": "<authorized bundle_manifest.json SHA-256>",
  "reference": "/absolute/path/to/assessor/reference-multi-step-5.json",
  "provenance": "Verified complete-bar v2 pre-audit prefix, retrospective roster"
}
```

Supply a JSON array of entries. Keep output, input and assessor paths separate. Review an executable plan before dispatching. The approval file uses the existing validated OpenRouter approval format with per-call envelopes, ceilings and aggregate caps. Use the same output path and options for plan and run to keep the plan digest stable.

```sh
python -m scripts.researcher_comparison plan \
  --tasks "$search_tasks" --output "$search" --slots 5 --draws 1 \
  --generations 2 --mutations 1 --reflection-tokens 8192 \
  --approval "$search_approval" > "$search_plan"

python -m scripts.researcher_comparison run \
  --tasks "$search_tasks" --output "$search" --slots 5 --draws 1 \
  --generations 2 --mutations 1 --reflection-tokens 8192 \
  --approval "$search_approval" --approved-plan-sha256 "$approved_search_digest"
```

Review and approve the independent plan separately. It uses the frozen researcher artifacts and the same route and proposal settings, with its own scope and spend cap.

```sh
python -m scripts.researcher_comparison independent-plan \
  --search "$search" --tasks "$independent_tasks" --output "$independent" \
  --slots 5 --draws 2 --approval "$independent_approval" > "$independent_plan"

python -m scripts.researcher_comparison independent-run \
  --search "$search" --tasks "$independent_tasks" --output "$independent" \
  --slots 5 --draws 2 --approval "$independent_approval" \
  --approved-plan-sha256 "$approved_independent_digest"
```

Task windows, budgets and evidence identities are frozen by the plan digest. An interruption leaves a partial report and journals. Inspect provider and meter status before resuming. Unsettled provider intents block redispatch. The independent evaluator receives the frozen artifacts and custodian-provided tasks. Independent data and traces never enter either optimizer.

## Decision rule

The primary endpoint is mean best eligible M1 improvement in independent tasks, comparing each matched draw with frozen A0 and the frozen M1-selected researcher. Report the task deltas, inference cost, best-so-far curves, first attainment, valid and distinct rates, invalids, duplicates, chosen measured parents and structured evidence attribution. Review the underlying receipts for semantic attribution and evidence-grounded interpretation.

Advance GEPA to adoption review only if its frozen artifact differs from both controls, its mean achieved gain exceeds each by at least 0.10 percentage points, it wins on at least 75% of the distinct independent tasks against each, and its measured inference cost stays within 125% of each control. Require at least four independent tasks and two paired draws per task. This is a preregistered engineering threshold. Four tasks still give limited statistical precision. A favorable reference score alone advances research-method evaluation and earns no achieved-improvement or adoption claim. Keep the incumbent when evidence is missing or inconclusive.

## Historical result and GEPA recovery

The approved KT search completed 144 calls and 302 scenario backtests for $0.6591215. Both GEPA reflections settled, producing serialized artifacts of 4,914 and 4,457 bytes. The earlier 4,096-byte allowance prevented both from reaching evaluation. Both M1 revisions reached selection, where overlong hypothesis rationales caused invalid proposals. Both optimizers retained A0. [Measured results and receipt identifiers](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172#issuecomment-8012991698)

The shared artifact allowance is now 5,120 bytes for A0, M1 and GEPA. Both revision prompts state that allowance, including JSON and lineage metadata. Proposal prompts state the existing 1,000-character rationale limit and the positive effect requirement. The complete episode request still fits the 16 KiB envelope. Source hashes distinguish the updated contract from the original approved run.

Offline replay loaded the two exact artifacts and exercised 40 proposal requests across all eight candidate episodes using archived decisions and receipts. The largest request was 16,166 bytes and no provider calls were made. This verifies the request envelope and evaluation path with the saved artifacts.

The recovery command freezes the original GEPA rewrites directly from their settled receipts and reuses the original GEPA incumbent scores and the frozen A0 and M1 controls. It evaluates each recovered researcher on the same development and selection tasks. A candidate needs a strict development fitness gain and must pass the original selection and token gate. Both candidates receive a fixed evaluation schedule. The recovered plan creates a new journal, makes no new reflection calls and evaluates no original controls again.

For the two recovered artifacts and four five-slot tasks, the additional upper bound is 40 proposal calls, 96 scenario backtests, 42,024,960 reserved tokens and $15.417344 on the pinned route. The original search, exact artifacts, current source, route and budget are included in a new plan digest. Review and approve that digest and cap before dispatch.

```sh
python -m scripts.researcher_comparison gepa-recovery-plan \
  --search "$search" --output "$recovery" --approval "$recovery_approval" > "$recovery_plan"

python -m scripts.researcher_comparison gepa-recovery-run \
  --search "$search" --output "$recovery" --approval "$recovery_approval" \
  --approved-plan-sha256 "$approved_recovery_digest"
```

### Completed recovery

Both saved GEPA rewrites completed all four historical tasks. The recovery settled 40 new KT calls, ran 90 scenario backtests, and cost $0.1894423. All 20 selection proposals were valid and both rewrites met the selection token gate. The two invalid development proposals exceeded the rationale limit. Both rewrites fell below A0 on mean development and selection fitness, so the runner retained A0. [Recovery report and receipt identifiers](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172#issuecomment-8014312722)

| Researcher | Mean development reference fitness | Mean selection reference fitness | Mean best eligible M1 gain on selection |
| --- | ---: | ---: | ---: |
| A0 | 0.766 | 0.669 | +10.001 percentage points |
| GEPA rewrite 1 | 0.690 | 0.190 | +0.110 percentage points |
| GEPA rewrite 2 | 0.650 | 0.415 | +5.917 percentage points |

The approved recovery plan digest is `106462dcc732f833b0730498c03f8b6e5899452cf3a828e3aba8ffda098191d4`. The journal-derived report SHA-256 is `aed73ecbdcc997d02f5e4cf9e1a205309833d0f4e6c258a63d57e41dd050d07e`.

The result settles the advancement decision for these two rewrites on the registered 2021–2022 tasks. Each researcher had one draw per task, and the archived incumbent used the earlier prompt contract and evidence allocation. Keep A0 in service and prioritize qualification of the strategy search space and evaluation design. Independent point-in-time tasks and repeated matched A0 draws are needed before reconsidering GEPA adoption.
