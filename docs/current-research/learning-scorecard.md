# RSI Bot learning scorecard · v0.1

**One question:** Did the researcher correctly use settled evidence to make its next choice? A rejected hypothesis can lead to a good research decision. A profitable candidate, a correct citation, or a passing CI run does not establish learning.

## Fill one card per next choice

1. **Pin the ledger.** Copy [the template](learning-scorecard-template.json) to a private location outside Git. Identify actual vs synthetic, exact source revision/feed, strategy and researcher profiles, grammar, task, draw and predecessor window. Pin predecessor request/context plus trial/observations, and next-choice request/context/response. Use exact content hashes and timezone-aware timestamps. Keep capture sealed → settled → six verified → follow-up distinct. Missing stages stay null. A declared “verified” label does not replace the original evidence.
2. **Recompute the predecessor.** Map original `incumbent → p0`, `candidate → candidate`, and `search → seeded`. Copy source-event/receipt IDs, content hashes, policy/scenario hashes, verified source/observation scope and raw metrics for **three arms × base/stress**. Attach the predecessor evidence ID, manifest reference and digest, and independent verifier ID for the independent comparison of those projections against original receipts; the checker does not open receipts or prove their authenticity. Use `null` for unavailable measurements, not zero. Remove uncollected row stubs and their links rather than filling them with placeholders. Record actual run logs/receipts separately; don't put secrets in this card.
3. **Record the decision, not just the reference.** Separate evidence IDs available to the custodian, shown to the researcher and actually cited. Copy the predecessor edit/parent and registered metric, direction, threshold and unit. Copy the next proposed and actual choice, their parent, execution/retention receipt, rationale, and a falsifiable pre-outcome prediction for an edit. For mixed fresh/repeated slots, transcribe `decision.is_repeat` for the edit identified by `execution_ref`; without that slot attribution the decision is unscorable. With no repeats or all repeats, aggregate counts establish the flag. Record “retain P0” as a decision, not a rerun or experiment; never credit an illegal, repeated, or no-op edit. Record the prospective next-window start in `phases.next_window_starts_at` for every decision, including retention.
4. **Blind the semantic adjudication.** An independent person/worker sees the exact evidence the researcher could see and the verbatim claim/action. Hide researcher identity in the review material, other verdicts, hidden downstream results and ranks. They record the exact cited fact, what it means and how it led to the actual choice; link the attestation to exact request/trial/response hashes. They judge prose and reasoning; the program checks only bindings and arithmetic. Leave `semantic_review` null until it exists. The filled example shows the attestation shape.
5. **Compare matched decisions separately.** Freeze the task, draw, cohort, predecessor, renderer/schema, route, action space, next-choice target, offered slots and caps before treatment. Both cards must agree on the predecessor registration, capture seal, settlement and six-receipt verification times. Record the same custodian evidence-freeze time in both arms, at or after six-receipt verification and strictly before either arm commits its decision or next prediction. Set the same prospective next-window start before treatment in both cards. Each decision and its follow-up timestamp must strictly precede that cutoff. For edits, its prediction must match that cutoff and be committed no later than the decision. A missing cutoff or disagreement rules out a matched contrast. Replace outcome, diagnostics, policy status, outcome-derived IDs/hashes and verdict cues with neutral placeholders in the masked prompt. The hidden receipt data lives in the custodian sidecar only: **never use the sidecar as a researcher prompt**. Check the actual rendered request for indirect cues; report any contamination, including knowing a hidden result. A masked choice does not get or lose evidence-use credit. Report available raw next-choice matches without calculating a difference when comparison gates are incomplete. Keep the independent next-choice target and any later measured follow-up outcome separate; the card does not run the next experiment.

## Read the panels separately

| Panel | What the result means |
|---|---|
| Identity | Wrong scope, policy, scenario, exact link, timing or leakage = hard invalid; exclude the comparison. The base/stress hashes must differ, as must the frozen-trial and forward-observation hashes when both are present. Missing verification is not a mismatch and gives no positive evidence. |
| Strategy measurement | Raw returns/CAGR, drawdown, activity and cost are distinct. Report candidate−P0, seeded−P0 and candidate−seeded separately; do not attribute a seeded result to the candidate. The hypothesis verdict is **candidate−P0** only. `coverage_activity_eligible` only screens coverage and the activity floor; `financial_comparison_eligible` also requires nonnull CAGR, max drawdown and the registered metric in both scenarios. If seeded fails either screen, available seeded deltas are descriptive only; make no three-arm or seeded-advantage claim. A passing screen does not establish advantage. Flip the sign only for a predicted decrease, and require the registered minimum in **both** cost scenarios. 0.01 in fraction units is 1 percentage point. The repo’s drawdown convention must be carried through unchanged. Missing required P0/candidate metrics, unknown P0/candidate activity, sparse or discontinuous P0/candidate coverage, or 5/6 receipts = inconclusive for the hypothesis, never zero. |
| Action/prediction and structured use | Require legal, matching proposed/actual edit and parent, prospective prediction, correct evidence claim and resulting choice. Correct ID with wrong sign, comparator, metric, unit, tested field or change still fails. An action/interpretation failure does not erase correctly bound financial measurements. |
| Semantic evidence use | Only a properly scoped, blinded review can pass the text’s interpretation and decision link. A negative observation can support retaining P0 or a genuinely new legal test. Explicit uncertainty about unsupported inferences is good judgment, but an inconclusive observation earns no positive evidence-use credit. |
| Next choice and resources | Report match to the independent preregistered target, separately from outcome and prose; keep offered/used slots, repeats, executed/cached work, calls/tokens/spend and unknowns. Report raw matched shown/masked endpoints, exclusions and unknowns. One pair is descriptive; it cannot establish a learning gain. |

Use **pass / fail / unscorable / not applicable**, with reasons. Don't combine into one grade. A financial panel's pass means its registered arithmetic is scoreable, not the strategy is good. Do not infer returns from fixture checks or from behavior-only endpoints.

### Synthetic known-answer case

E1 tests P0’s volume multiplier **1.50 → 1.75**, predicting CAGR ≥ **+1 pp** in both scenarios. Independently expected candidate−P0: **−2.0 / −1.5 pp**, so E1 is rejected. The shown researcher can cite E1 accurately and then test **1.50 → 1.25** with a registered prediction of at least one additional closed trade, or explicitly retain P0. Neither implies 1.25 has better returns. A counterexample repeats “rejected” and cites E1 but reverses the sign or attributes seeded control gains to the candidate. Recomputed **+1.4 / +0.2 pp** also rejects the original hypothesis: both positive, only one above threshold.

### Run offline with Python 3.11+

From the repository root:

```sh
python -B -m unittest discover -s tests -p 'test_learning_scorecard.py' -v
python -B -m scripts.learning_scorecard tests/fixtures/learning_scorecard/shown-example.json
python -B -m scripts.learning_scorecard /path/to/shown.json --control /path/to/masked.json
```

The checker prints component results and reasons; exit 2 indicates hard invalid input or a mismatched pair, not a failed research hypothesis. Unfilled template sections cannot be scored. This is an offline checker for manually prepared sidecars, not a new market-data evaluator or automated study. The repository contains only the blank template and a synthetic example; keep actual sidecars, outputs and receipts outside Git. No dependency installs, model calls, network client or market inputs are required.

### Source contract

Public [LangkunLong/RSI-Bot main at cbf9d417](https://github.com/LangkunLong/RSI-Bot/commit/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390):
[grounding vs. semantic review](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_episodes.py#L315-L350),
[selected-parent vs. P0](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_episodes.py#L399-L434),
[episode accounting](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_episodes.py#L617-L646),
[P0 shadow registration](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_shadow.py#L142-L180),
[receipt verification and outcome](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_shadow.py#L419-L533),
[prediction contract](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_agents.py#L306-L341),
[required M1 comparisons](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_research.py#L789-L804),
[policy fields](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/core/price_volume_research.py#L53-L79), and
[shown/masked evaluation](https://github.com/LangkunLong/RSI-Bot/blob/cbf9d417b8ca203cffbbb6db1c5a9d3ce6c60390/docs/current-research/researcher-evaluation.md#L339-L345).
