# #178 researcher exploration experiments

The verified historical reference shows that allowing a previous candidate to serve as a parent raised uniform search's chance of finding a positive M1 result in 2021 H2 from **0% to 11.58%** in three slots. In the paid pilot, frozen A0 earned zero in H2 under both rules and never successfully used the new parent option there. H1 fixed P0 recorded the only eligible gain in the pilot, in its first slot. In the subsequent replication, the arms tied on terminal M1 in all four pairs. These runs measured behavior and spend on two retrospective tasks. It supplies no reliable estimate of a researcher improvement effect.

## Experimental conditions

The uploaded complete-bar v2 archives matched the published #177 source hashes. The unmodified #177 exporter bounded the derived input to December 30, 2022, then removed the staged full database. The derived manifest SHA-256 matched #177 at `2523fb7f10c11defa4c7597664670662480ecc9818c2c16a14003d7b0c78d7f7`. Both experiments used the 2021 development halves and their own chronological inputs. The price prefix contained 402,192 rows from January 2, 2020 through December 30, 2022. The cohort was screened retrospectively. [Input and scorer provenance](strategy-scoring-177/historical.md#market-input-and-replay)

- **Historical reference.** Evaluate P0 and all 89 alternatives under both costs per panel. Enumerate three slots with a uniform draw among distinct untested policies reachable by one field edit. Fixed-P0 search always starts from P0. Previous-parent search can use P0 or the last candidate. All-prior search can use P0 or any earlier candidate. These are exact probabilities under the specified random policies. The grid stays in the assessor.
- **Frozen A0 pilot.** Use three slots per arm and one draw per arm in each 2021 half, with the same frozen A0 instructions, schema, detailed #171 predecessor feedback, 16 KiB request cap, and Kimi snapshot on OpenRouter KT. The experimental arm can select the latest comparable prior candidate or P0. The control can only select P0. Each step changes one field. Both arms receive only their own measured evidence. Cross-session memory is off. Within each episode the forecast uses the selected parent, and the achieved improvement and shadow rank use P0. [Approved plan](#evidence-identifiers) · [Detailed feedback](price-volume-feedback-study.md)
- **Outcomes.** The primary observation is the best eligible M1 gain within three slots. The feasibility-first shadow readout compares each completed episode with the exact uniform reference under its own access rule. Record actual parent choices, signed scenario returns, risk and activity flags, invalid or duplicate proposals, and metered resources. Treat each of the two pilot draws per condition, one per window, as descriptive evidence.

## Historical search reference

The sweep reproduced #177's 37 positive H1 configurations and 14 positive H2 configurations. All 360 scenario receipts matched the indexed identities and their paired M1 scores on verification. The 14 H2 improvements were five configurations two edits from P0 and nine configurations three edits away. All 11 one-edit changes still earned zero. Each probability below is exact over all possible draws at the stated budget, with one ticket per admissible untested configuration. Terminal gain is the mean best eligible M1 across those trajectories. [Validated exact readout](#evidence-identifiers)

| Panel | Available parents | Positive M1 by slot 2 | Positive M1 by slot 3 | Mean best M1 by slot 3 |
| --- | --- | ---: | ---: | ---: |
| 2021 H1 | P0 only | 34.55% | 49.09% | +22.39 pp |
| 2021 H1 | P0 or latest candidate | 37.29% | 52.26% | +24.20 pp |
| 2021 H1 | P0 or any earlier candidate | 37.29% | 53.11% | +24.68 pp |
| 2021 H2 | P0 only | 0.00% | 0.00% | 0.00 pp |
| 2021 H2 | P0 or latest candidate | 5.40% | 11.58% | +0.83 pp |
| 2021 H2 | P0 or any earlier candidate | 5.40% | 13.02% | +0.94 pp |

In H2, seven possible first moves gave access to at least one eligible gain in the second slot. From the first move ranked highest by #177's feasibility-first key, the exact chance of hitting a positive M1 in one further uniform choice was 6.25%. The best such chance over the 11 starting moves was 12.50%, and the first-step key and subsequent hit probability disagreed on the order of 14 of the 45 pairs with a strict comparison on both. The richer score distinguishes present return and risk effects. Treating it as a rule to keep only the best-looking experimental parent would discard some useful paths on this test. [Per-start evidence](#evidence-identifiers)

## Frozen A0 pilot

All 12 approved calls settled on the pinned route. OpenRouter metered **$0.0457948**, 61,476 input tokens, and 3,419 output tokens. Ten valid unique proposals ran 20 candidate-scenario backtests, with four shared P0 scenarios. One duplicate and one no-op consumed their slots without a new simulation.

| Panel | Fixed P0 best M1 | Previous parent best M1 | Proposals using a non-P0 parent, fixed / previous |
| --- | ---: | ---: | ---: |
| 2021 H1 | +60.69 pp | 0 pp | 0 / 1 |
| 2021 H2 | 0 pp | 0 pp | 0 / 0 |

In H1, fixed P0 found its gain on the first proposal, before either arm had feedback. Its third proposal repeated that first policy. All three proposals in the previous-parent arm breached the drawdown guard. The third used a previously tested configuration as its parent, so the ability to build on a loss was exercised. The 60.69 pp result is the annualized worst-scenario CAGR gain in that half-year simulation.

In H2, the previous-parent arm never executed a move from a non-P0 parent. Its second response requested a setting that would have differed from the prior candidate but named P0, where the setting was already in place. The controller rejected the no-op. The next proposal was also based on P0 and finished without eligible improvement. This shows a specific parent-selection failure in the single H2 rollout. The pilot cannot estimate the average effect of chaining on A0 from one draw per arm and period. [Paid journal report](#evidence-identifiers)

The H2 shadow readout recovered a difference the zero M1 scores hide. The best feasible one-step losses were −7.90 pp for fixed P0 and −2.74 pp for previous parent. Each loss was measured from P0. The latter therefore shows a better observed strategy under the guard, with no achieved gain and no attribution to chaining. The terminal shadow win probabilities against the uniform reference for each arm's own access rule were 42.42% and 61.70%, respectively. Those reference populations differ, so keep the probabilities within their own conditions. The feasibility-first key was computed offline and did not guide the pilot. [Receipt-checked pilot readout](#evidence-identifiers)

## Scripted rehearsal

Before the approved pilot, a synthetic-only rehearsal used frozen A0's instruction artifact and the same scripted proposal rule in both arms. Across two fixture panels the fixed arm stayed at one edit from P0 and the previous-parent arm reached three. Both reached the same eligible improvement in each fixture. Each arm used three slots and six candidate-scenario evaluations per panel. Both received evidence from their own immediate predecessor. The rehearsal rejected an unrecognized parent, a parent barred by the control, a stale request digest, a two-field edit and a repeat of P0. Replaying the completed episodes made zero additional scripted-worker calls. Two independent rehearsals produced byte-identical reports. These checks were local and cost $0. [Rehearsal readout](#evidence-identifiers)

## Interpretation

The offline result quantifies opportunity created by the action set under a fixed random sampler. The paid result tests whether the current A0 workflow realizes that opportunity. It exercised chaining once in H1 and never successfully in H2. The one eligible discovery came from the first fixed-P0 action, so it cannot be attributed to the feedback policy. Neither the cost nor the observed returns support choosing a winning researcher or resuming GEPA. The follow-up below isolates parent selection from the choice of experiment. A separate model comparison would still be needed to measure reliability in a three-slot episode where A0 chooses its own edits.

## Planned comparison and added diagnostic

The verified search reference and first fixed-P0 versus previous-parent A0 pilot follow the matched comparison protocol. The parent-selection check below was added after observing the H2 no-op. It is a diagnostic with an assigned correct answer, so its results stay outside the free-choice comparison. The completed free-choice replication below repeats the original pilot with new draws and the same prompt and scoring rules. [Original Stage B protocol](researcher-evaluation.md#stage-b-matched-feasibility-block-after-review-and-budget-approval)

## Parent-selection follow-up

The receipt replay reproduced the exact H2 no-op. The model named P0 and asked to set the volume multiplier to the value P0 already used. Substituting the previous candidate's hash made the edit structurally legal and recreated P0, which had already been evaluated. Correct binding and a fresh result are therefore separate checks. The original response failed the controller check, and a hash-only correction would still fail the novelty check. [Original pilot journal](#evidence-identifiers)

The paired assay uses three stored follow-up contexts from H1 and H2. In each, A0 receives two controlled assignments, one asking it to start from P0 and one asking it to start from the previous candidate. Both ask for the same legal single-field edit for that context. The control shows the original allowed hashes and earlier receipt. The treatment adds a card identifying each hash's role and current settings. Both preserve the same detailed base and stress summaries, deltas, forecast contract, schema, and prior receipt. To maintain the shared 16 KiB limit, optional diagnostic detail blocks were removed equally from both prompts. Cross-session memory stays off.

The check passes only if the response selects the assigned parent, makes the assigned one-field change relative to it, passes the existing proposal validator, and resolves to a fresh policy. A wrongly bound response can pass the existing validator and, in one case, can even resolve to the same final settings. The primary check still marks that a failure because the hypothesis would refer to the other parent. The offline validation exercised 48 cases of correct assignment, wrong-but-legal assignment, stale context and multi-field changes across the two formats. A complete rehearsal used 12 injected responses, zero provider calls, and zero strategy backtests. [Approved paired plan](#evidence-identifiers)

### Model-backed result

| Prompt | P0 assignments passed | Previous-parent assignments passed | All assignments passed |
| --- | ---: | ---: | ---: |
| Original hash list | 3/3 | 3/3 | 6/6 |
| Labeled parent settings | 3/3 | 3/3 | 6/6 |

All 12 approved Kimi calls settled on the pinned KT route. OpenRouter metered **$0.0494608**. Every response selected the intended parent, applied the requested edit, and resolved to a fresh policy. The receipt-backed verifier matched all 12 planned request identities and recomputed all verdicts. There were zero new strategy backtests. The report SHA-256 is `984f3a918ad52b125461d49e84192ab83eb1e7bdf460f86a786d54bc0d7fe9be`. [Assay readout](#evidence-identifiers)

The parent card tied the original format. A0 can translate an explicit assignment into a valid action on these three replayed contexts. This check prescribes the experimental question, parent and edit. Autonomous choice of a useful new action remains a separate test. The earlier H2 response's proposed action would have repeated P0 even with correct binding, so the next free-choice comparison should track valid fresh follow-ups and actual use of non-P0 parents before assessing achieved M1 gain. Keep the existing scorer, research budget and detailed feedback fixed. This result gives no basis for requiring parent cards or advancing GEPA.

## Free-choice replication

The replication pins frozen A0, the original predecessor feedback, the existing parent allowlist, the same KT route and both 2021 inputs. Each arm gets two fresh three-proposal episodes per window. The fixed arm can use P0 only. The other arm can choose P0 or its latest comparable candidate. Both choose their own parent and one-field edit. The parent cards and assigned edits from the diagnostic are excluded. Cross-session memory remains off. Arm order rotates by window, draw and slot, with separate journals for each episode. The earlier pilot remains exploratory and is displayed separately. [Locked replication plan](#evidence-identifiers)

The primary measure is the matched difference in best eligible M1 gain after three proposals. Report how much gain arrived after feedback, free-choice selections of a measured non-P0 parent, comparable fresh evaluations of those choices, invalid outputs, duplicates, and meter readings. Use the previously verified uniform-search references for each access rule. Two new draws per arm in the same two windows can establish whether A0 executes a useful branch in these runs. They provide limited precision and no estimate of transfer to independent market windows.

### Replication results

All **24** calls settled and OpenRouter metered **$0.0930935** in total. There were 23 fresh comparable proposals, one duplicate, 46 candidate-scenario evaluations and four shared P0 scenario evaluations. The four fresh paired comparisons tied on terminal M1. The original pilot and the assigned-parent diagnostic are separate experiments. [Replication evidence identifiers](#evidence-identifiers)

| Window / draw | Fixed P0 best M1 | Previous-parent best M1 | Fresh non-P0 edits in previous-parent arm |
| --- | ---: | ---: | ---: |
| 2021 H1 / 1 | +60.69 pp | +60.69 pp | 0 |
| 2021 H1 / 2 | +60.69 pp | +60.69 pp | 1 |
| 2021 H2 / 1 | 0 pp | 0 pp | 0 |
| 2021 H2 / 2 | 0 pp | 0 pp | 0 |

All four H1 episodes started at zero. Each reached the same best outcome via the 20-session exit edit from P0. In H1 draw 2 the previous-parent arm also tried one fresh, eligible two-edit configuration worth +22.19 pp before returning to P0 for the best result. The previous-parent arm had eight slots with a prior candidate available and chose it once. It used P0 in all four of those H2 slots, where the verified uniform previous-parent reference had an 11.58% chance of reaching a gain in three tries. That reference describes the opportunity under a fixed sampler. The two fresh A0 draws are insufficient to estimate its own hit probability.

A receipt audit of the sole fresh branch found a concrete grounding failure. In H1 draw 2, slot 2, the submitted change was `breakout_sessions=40`, while its rationale forecast the effect of `exit_sessions=5`. The controller measured the submitted breakout change. The next response then described that receipt as an exit test. The eligible M1 gain remains valid for the policy the evaluator actually ran. These responses do not establish learning about the stated exit hypothesis. Keep structural experiment validity, actual outcome, and correct interpretation as distinct readouts. [Journal-derived proposal and receipt trace](#evidence-identifiers)

The matched replication answered the question in Stage B. Under the same A0, feedback, and three-slot budget, access changed one executed trajectory and yielded no terminal gain over the control in these four pairs. The evidence supports retaining the simple fixed-P0 control and addressing the claim-to-action mismatch before considering GEPA. The two repeated development windows provide feasibility evidence only. The canonical readout SHA-256 is `6d95c1768a294731d89da70f01a7c34bc22f0216d4326fcc5c45efa1c31ba877`.

## Reproduce the offline analysis

Run #177's cutoff exporter with the matching source files, then run its historical landscape for only the two 2021 development halves. The approved input manifest and the receipt checks are described in the #177 report. Run the script below with the path to the resulting landscape directory. It reads only the generated score indexes and enumerates the first three slots without calling a model. [#177 extraction and replay](strategy-scoring-177/historical.md#market-input-and-replay)

```python
from fractions import Fraction
from itertools import combinations
from pathlib import Path
import json
import sys

root = Path(sys.argv[1])
fields = ("breakout_sessions", "volume_multiplier", "exit_sessions")
p0 = (20, 1.5, 10)
for panel in ("2021-h1", "2021-h2"):
    rows = json.loads((root / f"{panel}.scores.json").read_bytes())
    scores = {
        tuple(row["policy"][field] for field in fields): row["scores"]["m1"]
        for row in rows
    }
    assert len(scores) == 90 and all(score is not None for score in scores.values())
    neighbors = {policy: set() for policy in scores}
    for a, b in combinations(scores, 2):
        if sum(x != y for x, y in zip(a, b)) == 1:
            neighbors[a].add(b)
            neighbors[b].add(a)

    for rule in ("fixed_p0", "previous_parent", "all_prior"):
        paths = {(): Fraction(1)}
        for slot in range(1, 4):
            next_paths = {}
            for path, probability in paths.items():
                earlier = path if rule == "all_prior" else (
                    path[-1:] if rule == "previous_parent" else ()
                )
                choices = neighbors[p0].union(*(neighbors[p] for p in earlier))
                choices.difference_update((p0, *path))
                for candidate in sorted(choices):
                    next_paths[(*path, candidate)] = probability / len(choices)
            paths = next_paths
            hit = Fraction(0)
            mean = 0.0
            for path, probability in paths.items():
                best = max(scores[p] for p in path)
                if best > 0:
                    hit += probability
                mean += float(probability) * best
            print(panel, rule, slot, f"{100 * float(hit):.2f}%", f"{100 * mean:.2f} pp")
```

## Evidence identifiers

The evaluator workspace retains the listed artifacts. Each digest identifies the exact file used in the analysis.

| Artifact | SHA-256 |
| --- | --- |
| Frozen A0 pilot plan | `808ad35862dac534baa29e31c84fe56986fe62b991855b7671f1ff9731100bbd` |
| Exact historical search readout | `4df328e9c0eb96dcd6072684eca44a0849dd7dd827b8815fdb7718d4a72fa813` |
| Frozen A0 pilot journal report | `b7623c6ef343ddbc2b5445da542e6b87fc72dd8bbc6e6262df677a78bd9cf6ec` |
| Receipt-checked pilot readout | `00df85a138e9ea8f47adeafc964ae5eaa165c7a97488d6c6ab728aa5c5356b8d` |
| Scripted rehearsal | `9cb74b1a2c035bc3fbb080c5bff46149f98f9037cd2a705b63a57a0e0075f4b6` |
| Parent-selection assay plan | `c8d0dee7683789ea40507380136f0781527d50642d9ae1d0520a3b22e7e19484` |
| Parent-selection assay results | `984f3a918ad52b125461d49e84192ab83eb1e7bdf460f86a786d54bc0d7fe9be` |
| Free-choice replication plan | `f83ee6817db5e0164c910280fc88cb1e2054824ea81f941dfa682f72fea56585` |
| Free-choice replication receipt readout | `6d95c1768a294731d89da70f01a7c34bc22f0216d4326fcc5c45efa1c31ba877` |
| Free-choice replication journal report | `2c7d7480d8d83e92ddd353724cf937e87b52e4d3c4cb70f94fce64b7021d3094` |
