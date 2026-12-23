# Bounded research episodes for #179

The same runner supports `fixed-p0` and `multi-step` access. In both modes frozen A0 receives up to 11 slots and chooses one legal edit per slot in the existing 90-policy grammar. Fixed-P0 authorizes only P0 as a parent. Multi-step also authorizes all distinct, comparable candidates measured earlier in the same episode, including losses and risk breaches. Both modes use the same request envelope and diagnostic treatment with persistent memory off. Candidates remain exploratory and promotion is outside the episode. [Issue #179](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/179)

## Run the synthetic comparison

Run these commands from the repository root after installing `requirements.txt`.

```sh
python -m scripts.price_volume_episode_demo --output .artifacts/issue-179
python -m scripts.price_volume_episode_demo --output .artifacts/issue-179-replicate
cmp .artifacts/issue-179/comparison.json .artifacts/issue-179-replicate/comparison.json
```

The demo extends the M1 synthetic market generator with alternating lower-volume breakouts that reverse before recovering. Its separate assessor checks P0's 11 legal one-edit neighbors. All are comparable and earn zero M1 utility. The scripted multi-step worker first raised the volume multiplier from 1.5 to 1.75. Worst-scenario CAGR fell by 0.4930 percentage points versus P0. In slot 2 it changed the exit window from 10 to 5 sessions on that measured parent. The resulting two-edit policy passed both M1 guards and improved worst-scenario CAGR by 1.2912 points versus P0. Fixed-P0 could test either edit on P0 but could not evaluate that combination. The script has a predeclared test trajectory. The uniform reference samples one ticket per distinct admissible unmeasured policy with seed 179 and sees only its own measured evidence.

| Worker | Access | Best M1 at slots 1 / 2 / 3, pp | First improvement | Executed scenarios | Cached scenarios |
| --- | --- | --- | --- | --- | --- |
| Scripted | Fixed P0 | 0 / 0 / 0 | — | 8 | 0 |
| Scripted | Multi-step | 0 / +1.2912 / +1.2912 | 2 | 8 | 0 |
| Uniform, seed 179 | Fixed P0 | 0 / 0 / 0 | — | 8 | 0 |
| Uniform, seed 179 | Multi-step | 0 / 0 / 0 | — | 8 | 0 |

All four three-slot episodes settled three comparable proposals. Each executed two P0 and six candidate scenarios and incurred zero provider calls and zero inference cost. The scripted multi-step episode led on the feasibility-first shadow comparison, and the seeded pair tied. The seeded reference is one draw per access rule. These results establish fixture reachability, deterministic accounting and repeatable reporting. Autonomous interpretation, effectiveness on real data and performance on future markets remain unproven.

Run either mode individually with the same entry point. Repeat a command with the same output to resume. Use `episode-report` to inspect its journal-derived report.

```sh
for mode in fixed-p0 multi-step; do
  python price_volume_research.py episode \
    --mode "$mode" --data-root .artifacts/issue-179/development-prefix \
    --start 2021-01-04 --end 2022-12-30 --slots 3 --seed 179 \
    --output ".artifacts/issue-179/manual-$mode"
  python price_volume_research.py episode-report --output ".artifacts/issue-179/manual-$mode"
done
```

## Implementation and evidence

- The controller resolves each parent hash against the current allowlist and applies the existing M1 one-field validator. Stale request digests, unauthorized parents, no-ops and known exact repeats consume an offered slot without a new simulation. The request carries the actual settings and identifiers. The append-only journal settles the typed intent before either candidate scenario can run. [Episode runner](../../core/price_volume_episodes.py) · [Shared M1 validation and journal](../../core/price_volume_agents.py)
- Raw `policy_evaluated` events retain the deterministic scenario result, producer event ID, receipt digest and measurement-scope digest. The scope pins the panel and ordered session calendar, pre-start warmup and initial capital, input file and prefix identities, runtime, evaluator and fill sources. Compatible deterministic receipts are reused within the journal. A resumed process verifies settled receipt and request identities, reuses completed scenarios and dispatches only previously unstarted slots. Uncertain dispatches or unknown usage halt the affected pair. [M1 measurement engine](../../core/price_volume_research.py) · [#171 evidence infrastructure](price-volume-feedback-study.md)
- The controller pins a strategy contract, profile and configuration digest and a separate researcher contract, profile and configuration digest. `strategy-score/m1-paired-v0.1` consumes bound receipts and calls the frozen M1 utility after validation. It reports signed CAGR, exact drawdown deltas and violations, activity, incomplete and invalid states, and a separate feasibility-first shadow key. The same receipt pair interface scores against the selected parent for the forecast and against P0 for discovery. `researcher-score/bounded-discovery-v1` summarizes distinct eligible gain, the trajectory, first gain, shadow ties, proposal categories and interruption. A completed comparable episode with no eligible gain gets P0's zero. An interrupted episode or evaluator gap has a null terminal score and retains available observations. Resume and pair comparison reject incompatible identities. [Scoring code](../../core/price_volume_evaluation.py) · [#177 contract](strategy-scoring-177/contract-v0.1.md) · [#178 protocol](researcher-evaluation.md)
- The worker predicts a metric, direction and minimum effect relative to its declared parent and edit. Next-slot feedback uses controller-derived changes, receipt links and observed effects. The journal flags conflicting typed claims and explicit prose settings that warrant review, including a breakout claim attached to an exit experiment or a wrong description of a prior breakout. Exact parsing and verdict echo check structural consistency. A human reviewer still determines semantic interpretation. Flagged reasoning keeps the strategy's measured gain and supplies no automatic evidence of successful learning. [Grounding regression tests](../../tests/test_price_volume_episodes.py)
- `report.json` contains the baseline, proposal lineage, scenario measurements and resources. Model totals separate known metering from unknown calls. Scripted worker counters are fixture counters and provider dispatch intents remain zero. The original two-proposal M1 mean continues on the original fixed-P0 campaign panel schedule through `price_volume_research.py report`. Episode reports label that legacy control and leave its values to the original journal. Use the frozen code revision when resuming an original campaign that pins those source hashes. [Original M1 operation](m1-operation.md)

The tests cover all 11 one-edit neighbors, deterministic reruns, an interruption after settled inference and one candidate scenario, compatible cache lineage, failed or ambiguous provider settlements, malformed and partial receipts, M1 guard parity and ties, grounding discrepancies, profile dispatch and mismatch rejection, and a tool-free OpenRouter transport replay using mocked HTTP. The following commands match the CI gates.

```sh
python -m pytest -q --no-cov -m 'not integration'
python -m ruff check .
python -m compileall -q -x '[/\\](\.git|\.worktrees|\.artifacts|\.venv)[/\\]' .
```

## Frozen-A0 model feasibility test

Use one matched pair on 2021 H2, from July 1 through December 31, with three slots per mode, frozen A0, the same #171 diagnostics, persistent memory off and no model or provider fallback. Use an independently authorized development-only complete-bar v2 source with at least 200 prior SPY sessions, price and membership tables, price provenance and identity map. Prefer the verified #177 development prefix ending December 30, 2022, with the curation status disclosed, and derive a new H2 prefix inclusive through December 31, 2021. [Source custody and hashes](strategy-scoring-177/historical.md#market-input-and-replay) · [Prior matched A0 evidence](researcher-exploration-results.md)

The approved OpenRouter route was `moonshotai/kimi-k3.1-pro`, snapshot `moonshotai/kimi-k3.1-pro-20261023`, endpoint `kt/mxfp4`, with medium reasoning. The public endpoint catalog showed the named snapshot, the required structured-output controls, a 1,048,576-token context, and rates of $0.30 input and $8.00 output per million tokens at planning. The approved ceilings were $0.35 and $9.00 per million. Each call reserves the full provider context plus 2,048 output tokens and 90 worker seconds. Six calls reserve up to 6,303,744 tokens, 540 worker seconds and **$2.3126016** with a $2.313 plan cap. The public catalog check used no inference. [OpenRouter endpoint catalog](https://openrouter.ai/api/v1/models/moonshotai/kimi-k3.1-pro/endpoints)

Set `AUTHORIZED_DEV_SOURCE` to the approved input and `EVIDENCE_ROOT` to a writable directory outside the checkout and the source. Prepare the prefix and inspect the approval plan offline.

```sh
python price_volume_research.py prepare --data-root "$AUTHORIZED_DEV_SOURCE" \
  --end 2021-12-31 --retrospective-smoke --output "$EVIDENCE_ROOT/h2-prefix"

cat > "$EVIDENCE_ROOT/openrouter-approval.json" <<'JSON'
{
  "provider": "openrouter",
  "model": "moonshotai/kimi-k3.1-pro",
  "model_snapshot": "moonshotai/kimi-k3.1-pro-20261023",
  "endpoint": "kt/mxfp4",
  "input_tokens_per_call": 1048576,
  "output_tokens_per_call": 2048,
  "total_tokens": 6303744,
  "input_usd_per_million": "0.35",
  "output_usd_per_million": "9.00",
  "total_usd": "2.313",
  "seconds_per_call": 90,
  "total_worker_seconds": 540
}
JSON

python price_volume_research.py episode-plan \
  --data-root "$EVIDENCE_ROOT/h2-prefix" --output "$EVIDENCE_ROOT/a0-h2-pair" \
  --start 2021-07-01 --end 2021-12-31 --slots 3 --draw-id h2-feasibility-1 \
  --approval "$EVIDENCE_ROOT/openrouter-approval.json" > "$EVIDENCE_ROOT/plan.json"
```

Review the source hashes, curation, dataset provenance, route, arm order and cost reservation. After separate explicit approval of the exact `plan_sha256`, use the approved endpoint credentials to start the pair.

```sh
python price_volume_research.py episode-smoke \
  --data-root "$EVIDENCE_ROOT/h2-prefix" --output "$EVIDENCE_ROOT/a0-h2-pair" \
  --start 2021-07-01 --end 2021-12-31 --slots 3 --draw-id h2-feasibility-1 \
  --approval "$EVIDENCE_ROOT/openrouter-approval.json" \
  --approved-plan-sha256 "$APPROVED_PLAN_SHA256"
```

Use the same command to resume safe, settled work. It emits the paired report and each mode's canonical journal report. The declared draw fixes arm order. Both modes have identical offered budgets and remain individually paced by the same controller and route. A transport or budget interruption is a partial matched pair with its actual meters. The historical smoke requires data custody and separate spending approval before execution.

Review all six offered slots against the precommitted forecasts and the actual receipts. Feasibility requires both arms to settle under the pinned route and caps, each with a valid fresh hypothesis and at least one subsequent fresh, comparable experiment whose rationale correctly uses an earlier result. Report structural mismatches, semantic discrepancies, missing receipts and interruptions with their original traces. Record whether the multi-step worker voluntarily chose a useful measured parent, including declined opportunities and ineffective branches. No chain or positive strategy score is required. Report ties and any unexercised capability explicitly.

### Completed smoke-test results

Frozen A0 completed all six calls on the verified #177 source for **$0.0288419**. Both arms earned zero eligible M1 gain. Fixed-P0 led the feasibility-first shadow comparison with a best feasible worst-scenario CAGR change of −2.7364 percentage points versus −17.6603 for multi-step. There were 14 scenario backtests, including four P0 evaluations, and zero cached scenarios.

| Mode | Valid proposals | Duplicates | Previously tested parent chosen | Best eligible M1 gain |
| --- | ---: | ---: | ---: | ---: |
| Fixed P0 | 2 | 1 | Outside the task | 0 pp |
| Multi-step | 3 | 0 | 0 of 2 available slots | 0 pp |

In each arm, A0 correctly interpreted its first measurement and proposed a fresh comparable follow-up, meeting the operational feasibility threshold. The controller rejected the fixed-P0 repeat before measurement. The receipt review found that the final multi-step rationale used a prior candidate's trade and holding statistics to motivate a P0-based exit experiment without identifying their source. The structured grounding check missed that attribution issue. Useful autonomous chaining remains unexercised.

The approved plan SHA-256 is `60428edcbe50c062d02029905f1acad06867f0b33802fc627f95a8a541db8898`. The journal-derived paired report SHA-256 is `be4ea77bd8a118abca4225a31d410d34c53f4e599f1312e0a6afaa9e2c5f6209`. [Issue #179 smoke-test update](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/179#issuecomment-8010524055)

Before reopening #172, review the real-model feasibility result, approve the common versioned evaluator and matched optimizer budgets, freeze the memory treatment, and agree on an independent evaluation with frozen A0/M1/GEPA researcher artifacts. [GEPA readiness dependencies](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172)
