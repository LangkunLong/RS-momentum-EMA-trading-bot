# EMA entry research spike

[#182](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/182) adds one opt-in entry choice to the #179 development episode. The default remains the M1 breakout. With `--alternative-entry`, frozen A0 can change `entry_rule` to `ema_cross` as its one edit, or make any original edit. A follow-up can refine a measured EMA parent in multi-step mode. The controller pins the proposal contract, requires the actual parent and edit in the prediction, and passes back the scenario receipts and verdict with their source IDs.

## Rule and reuse

The EMA signals when the previous close was at or below its EMA and the current close is strictly above its EMA. Each test uses the latest 200 valid positive-volume sessions through the signal close and seeds the EMA at the oldest close in that window. The existing `breakout_sessions` setting supplies both the EMA span and the prior-volume lookback. Only the price trigger changes when the researcher switches entry rules. The volume threshold, membership and market-regime gates, ranking, exits, next-open execution, costs and M1 profiles use the original paths.

The active code had no EMA or RSI implementation. Pandas already provides the equivalent recursive calculation with `ewm(span=…, adjust=False)`. The short recurrence operates directly on the simulator's validated window and avoids constructing a Series for each candidate signal. TA-Lib also provides EMA and RSI, with an additional dependency. This spike uses existing OHLCV and introduces no dependency. [Pandas EMA](https://pandas.pydata.org/docs/reference/api/pandas.DataFrame.ewm.html) · [TA-Lib functions](https://ta-lib.org/functions/)

## Reproduce the offline episode

From the repository root with the project dependencies installed:

```sh
python -m scripts.price_volume_entry_demo --output .artifacts/issue-182-a
python -m scripts.price_volume_entry_demo --output .artifacts/issue-182-b
cmp .artifacts/issue-182-{a,b}/episode/report.json
python price_volume_research.py episode-report --output .artifacts/issue-182-a/episode
python -m pytest -q --no-cov -m 'not integration'
```

| Experiment | Closed trades per scenario | CAGR change vs. selected parent, base / stress | M1 result vs. P0 |
| --- | ---: | ---: | --- |
| P0 → EMA crossover | 6, from 3 | −3.6850 / −3.7574 pp | Drawdown guard failed |
| EMA crossover → volume multiplier 1.75 | 3, from 6 | +3.6850 / +3.7574 pp | Tied P0 |

Slot 2 cites slot 1's rejected forecast and tests whether higher volume confirmation removes weaker EMA entries. The completed episode used six scenario backtests, including two for P0, and zero provider calls. Both independent reports matched byte for byte. Replaying the settled episode used zero new worker calls or scenario backtests. The causal test verifies an EMA crossover below the recent high, a fill at the following open despite changes to that session's close, and rejection when the crossing lacks either volume confirmation or its full warmup.

One two-slot seeded reference (`episode --alternative-entry --mode multi-step --seed 182`) sampled volume and lookback edits. It earned zero eligible M1 gain and did not try EMA.

The journal is `episode/events.sqlite3` inside each output directory. Slot 1's base-cost receipt is the `policy_evaluated` event `experiment:1:base`. Its serialized policy includes `"entry_rule":"ema_cross"`, and the experiment's `receipt_links.candidate.base.result_sha256` binds the raw receipt.

Compared with main at `8e3bc6b`, all 180 raw receipt digests matched for the original 90 policies under both cost scenarios on the unmodified #179 fixture. The P0 and A0 hashes and both evaluation profile pins matched. Historical journals and evidence files were untouched. Resuming old journals that pin source hashes uses their original revision.

## OpenRouter feasibility plan

Use the synthetic prefix from the offline run, with two slots per mode and the same controller contract, frozen A0, profiles and memory setting. The public catalog check found snapshot `moonshotai/kimi-k3.1-pro-20261023` at `kt/mxfp4` with structured outputs, 1,048,576 input tokens and listed prices of $0.30 input and $8.00 output per million tokens. The plan reserves the full context and 2,048 output tokens per call at price ceilings of $0.35 and $9.00. Four calls reserve at most 4,202,496 tokens, 360 worker seconds and $1.5417344. No inference was used to check the route. [OpenRouter endpoint catalog](https://openrouter.ai/api/v1/models/moonshotai/kimi-k3.1-pro/endpoints)

```sh
cat > .artifacts/issue-182-approval.json <<'JSON'
{
  "provider": "openrouter",
  "model": "moonshotai/kimi-k3.1-pro",
  "model_snapshot": "moonshotai/kimi-k3.1-pro-20261023",
  "endpoint": "kt/mxfp4",
  "input_tokens_per_call": 1048576,
  "output_tokens_per_call": 2048,
  "total_tokens": 4202496,
  "input_usd_per_million": "0.35",
  "output_usd_per_million": "9.00",
  "total_usd": "1.542",
  "seconds_per_call": 90,
  "total_worker_seconds": 360
}
JSON
python price_volume_research.py episode-plan --alternative-entry \
  --data-root .artifacts/issue-182-a/development-prefix --output .artifacts/issue-182-smoke \
  --start 2021-01-04 --end 2022-12-30 --slots 2 --draw-id entry-182-smoke \
  --approval .artifacts/issue-182-approval.json > .artifacts/issue-182-plan.json
```

Review the plan's route, data and source hashes, experiment contract and reservation. After explicit approval of the exact plan digest and spend, use the same flags with `episode-smoke` and `--approved-plan-sha256`. The existing transport prohibits route fallback and the paired runner stops on interruption.

Review each settled proposal against the actual parent, diff and receipt. The capability is exercised if the model voluntarily measures an EMA candidate and then submits a fresh comparable experiment that correctly uses the earlier result. Record successful baseline-only follow-ups, whether a measured parent was selected, declines to use EMA, invalid or incomplete calls, and semantic attribution errors. A positive score is unnecessary. If the worker never chooses EMA, record it as unexercised.

## Completed real-model smoke

Frozen A0 completed the approved pair at implementation commit `61e1a2b`, using the synthetic development prefix and pinned OpenRouter route above. Four calls settled for **$0.017993** against the **$1.542** cap. All four proposals were valid and comparable. The journals recorded 12 scenario backtests, including four for P0.

| Arm | First experiment | Receipt-informed follow-up | Best eligible M1 gain |
| --- | --- | --- | ---: |
| Fixed P0 | A0 chose the EMA crossover. It closed six trades per scenario versus three for P0, all at a loss. CAGR fell by 3.6850 pp at base cost and 3.7574 pp at stress cost. | A0 cited the rejected forecast and tested a 60-session breakout against P0. It produced zero trades and failed the activity guard. | 0 pp |
| Multi-step | A0 tested a 60-session breakout and recorded zero trades. | A0 cited the inactivity result and lowered P0's volume multiplier from 1.5 to 1.0. It added two trades per scenario and failed the drawdown guard. | 0 pp |

The journal rebuild verified both reports, request digests, parent and candidate identities, feedback links and raw receipt hashes. The fixed-P0 arm demonstrated voluntary EMA selection and a fresh experiment grounded in the resulting receipts. The multi-step arm used P0 for both proposals. The 60-session edit lengthens both the price and volume-reference windows. The run leaves real-model refinement of a measured EMA parent and performance on fresh markets untested. [Issue #182 smoke update](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/182#issuecomment-8015770866)

| Artifact | SHA-256 |
| --- | --- |
| Approved plan | `0c39fa8b7bf1443053b52a97500bc37eca05dd0cde071b43f6db0a85d535fca6` |
| Paired report | `4dce631a41d0db392ba76272dba8c9304e35bed4091ab25babaf6215393f237f` |

The completed run wrote `.artifacts/issue-182-smoke/comparison.json` and one `events.sqlite3` journal per mode under the same directory.

## Completion and handoff

Merged into main via [PR #188](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/pull/188). The development-only spike and approved synthetic smoke satisfy #182; #181 is closed. The next step is [#189](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/189), a separately scoped read-only prospective research cycle using the existing shadow workflow. EMA is not yet enabled in the forward proposal contract; no forward or independent efficacy claim, and no additional inference authorization.
