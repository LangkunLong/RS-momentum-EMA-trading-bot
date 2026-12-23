# Historical score landscape

The study ran against GitHub `main` at `752d37e4dfcf73ed740338ba6e397dcf955e7a7f`. It uses the authorized 2020 warmup and 2021–2022 development prefix of the supplied complete-bar v2 source. The four half-years include the dates used for development and selection in #172. Here they are all retrospective diagnostics. The 2021–2022 M1 development window resets P0 and each candidate once at the start and runs continuously. It overlaps the half-years and supplies a sensitivity check, not an additional independent sample. [#172 comparison protocol](../gepa-comparison.md#historical-comparison-protocol)

## Market input and replay

The extraction authenticated the uploaded manifest, SQLite database, identity map and price provenance against the published hashes. The full database was materialized briefly in private staging for SQLite's read-only attachment. Two bounded `SELECT … WHERE date <= 2022-12-30` projections exported only price and membership rows through the cutoff. Identity records were filtered and clipped by the repository's existing cutoff rule. Only the feed and adjustment labels entered derived provenance. The exported price CSV and fundamentals were unused. The backtester received solely the derived bundle. The temporary full SQLite file was removed before the sweep started. Audit-period records and outcomes were outside the projection and evaluator inputs.

The derivative has 402,192 price rows for 532 symbols, including three non-tradable references, across 756 SPY sessions from 2020-01-02 to 2022-12-30. It contains 503 membership rows and six eligible identity rows. The underlying cohort was screened by full-period bar availability through 2025. The prefix eliminates access to later prices during evaluation, while the retrospective roster remains a limitation. Price provenance declares Alpaca SIP with split adjustment. [M1 input amendment](../price-volume-m1-spec.md#input-amendment-complete-bar-subset-2026-12-18)

| Input or derivative | SHA-256 |
| --- | --- |
| Source manifest | `0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc` |
| Source database | `8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d` |
| Source identity map | `74549a183868eb15c927933d89d7c50c04b2eb4df6f5ee707e1cadbe8a6d35` |
| Source price provenance | `3bdb14b3ec1ff74ca9ef5ad50788f2a4ef4243a30460963be9eea264f167905e` |
| Derived manifest | `2523fb7f10c11defa4c7597664670662480ecc9818c2c16a14003d7b0c78d7f7` |
| Derived database | `67539643712826e89c6726dd1fb00ea0ae2b1473344f5f95a44f12b17de18004` |
| Derived identity map | `834d3ce22b359534eff4374556b284ffb6e4adfeadeb9fceb8085a7cee408933` |
| Derived price provenance | `5bb4c0a505032807b7fe14572bf6e394dd0f3a7092d083ac514022cc80349950` |
| Cutoff extraction script | `cad45f83a6e2769f26b8d6332aae3401353e3320e1d36218b767bc958c670a16` |

From the repository root, use the supplied filenames and a new output directory. The recorded runtime is Python 3.12.14, pandas 2.2.3, NumPy 2.3.5 and SQLite 3.53.1. The artifact summaries retain the per-panel data, source and receipt digests. The grid process reuses the tested P0 and neighbor receipts after verifying the archived receipt digest, runtime, evaluator source, input hashes, panel and cost conventions. Every scoring alternative uses the same receipts.

```sh
research=docs/current-research/strategy-scoring-177
prefix="$WORKSPACE/issue177-development"
pin=$(PYTHONPATH=. python "$research/development_prefix.py" \
  --manifest "$UPLOADS/bundle_manifest.json" \
  --database-archive "$UPLOADS/pit_bundle_sqlite.zip" \
  --metadata-archive "$UPLOADS/pit_price_identity_map.zip" --output "$prefix")
PYTHONPATH=. python "$research/landscape.py" --development "$prefix" \
  --manifest-sha256 "$pin" --neighbors-only --output "$WORKSPACE/issue177-neighbors" --jobs 2
PYTHONPATH=. python "$research/landscape.py" --development "$prefix" \
  --manifest-sha256 "$pin" --reuse "$WORKSPACE/issue177-neighbors" \
  --panel 2021-h1 --panel 2021-h2 --output "$WORKSPACE/issue177-grid" --jobs 2
```

## What the one-step sweep found

Each row has 11 one-field changes, excluding P0. All 55 candidate-window pairs were comparable and met the activity condition in both costs. M1 set 40/55 (72.7%) to zero. Drawdown failed for 32/55, including 11 candidates with positive worst-scenario gain. Each panel contains the same legal changes under a separate capital path.

| Window | M1 zero / positive | Active feasible / drawdown fail | Distinct outcomes among zeros | M1 median / max (pp) | Worst signed CAGR gain min / median / max (pp) | Unique M1 / signed / feasibility keys |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 H1 | 9 / 2 | 2 / 9 | 9 | 0 / 60.69 | −8.59 / +4.09 / +60.69 | 3 / 11 / 11 |
| 2021 H2 | 11 / 0 | 6 / 5 | 11 | 0 / 0 | −32.15 / −10.51 / −1.41 | 1 / 11 / 11 |
| 2022 H1 | 7 / 4 | 4 / 7 | 7 | 0 / 11.61 | −5.38 / −2.18 / +11.61 | 5 / 11 / 11 |
| 2022 H2 | 8 / 3 | 5 / 6 | 5 | 0 / 5.28 | −1.59 / +1.06 / +5.28 | 4 / 8 / 8 |
| Pooled 2021–2022 | 5 / 6 | 6 / 5 | 5 | 2.85 / 16.05 | −4.13 / +2.85 / +16.05 | 7 / 11 / 11 |

The reference changes with the panel. P0's matched drawdown limits in base/stress were 18.33/18.77% in 2021 H1, 9.78/10.14% in 2021 H2, 17.48/18.66% in 2022 H1, 1.81/1.95% in 2022 H2, and 24.74/28.15% over the pooled interval. Costs are already embedded in net return. Over the pooled panel P0 turned over 28.54× starting equity in base and 27.88× in stress, with modeled friction of $2,854 and $6,969, respectively. The two cost simulations can change sizing and realized activity, so their turnover can differ.

The 2021 H1 results reproduce the two examples reported in #172. All 11 legal candidates were active. Nine failed both drawdown guards. Five of those nine had a positive CAGR gain in both cost scenarios. M1 correctly withheld improvement credit and produced the same scalar for nine different outcomes. In 2021 H2, all 11 legal changes lost CAGR against P0 in both scenarios. Six met the drawdown guard. M1 tied all 11 at zero even though signed worst gains ranged from −32.15 to −1.41 percentage points. For a uniform two-action draw without replacement, the chance of two M1 zeros was 65.5% in 2021 H1 and 100% in H2. This is an exact random-action reference for the bounded task, independent of how A0 or GEPA actually proposed actions. [Issue #172 KT follow-up](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172#issuecomment-8003147208)

| 2021 H1 candidate | Base / stress CAGR gain (pp) | Base / stress drawdown change (pp) | M1 gain (pp) |
| --- | ---: | ---: | ---: |
| Volume 1.75× | +17.69 / +17.06 | +3.96 / +3.75 | 0 |
| 50-session breakout | −8.59 / −8.43 | +6.30 / +6.95 | 0 |
| 60-session breakout | +15.59 / +15.73 | +0.92 / +0.67 | 0 |
| 20-session exit | +60.69 / +61.19 | −7.41 / −7.81 | +60.69 |

The 20-session exit gained 28.13 total-return points versus P0 in base in H1, compared with 60.69 points when annualized. Base turnover fell from 9.56× to 5.34× starting equity and the closed-trade count fell from 24 to 11. The same change lost 9.79 and 7.68 CAGR points under base and stress in H2, with worse drawdown in both. Across the 11 policies, the two halves had seven strict sign reversals and eight changes in feasibility. Their Spearman rank correlation for signed gains was 0.36. This is observed within a retrospectively selected universe. Both 2021 halves had SPY above its 200-day average throughout, so that binary regime label does not by itself explain the reversal. P0's base exposure reached 98.1% and 98.6% in those halves, falling to 2.4% in 2022 H2 when only three sessions started in the favorable regime. In the latter window, both exit variants reproduced P0's financial outcome and the 40-, 50- and 60-session breakouts formed a second group of identical outcomes. A richer score correctly preserves these genuine ties.

Base and stress agreed on the sign of the matched gain for all 55 one-step comparisons. Stress alone failed the drawdown guard once, for the 50-session breakout in 2021 H2. Its base drawdown fell 0.07 pp and stress drawdown rose 0.25 pp. A base-only risk check would have missed that difference. Across the five panels the 10-session breakout had positive M1 in two of the four non-overlapping half-years and also in the overlapping pooled window. No one-step change was positive in both GEPA development halves. The pooled result should not be used to bypass that instability.

Signed gain and all three penalty weights chose the same one-step leader as feasibility-first in every panel. In H2 2021 this identifies the least negative candidate, a 30-session breakout, while M1 correctly withheld improvement credit for every action. Rank differences mattered below first place. In 2022 H2, signed gain ranked the risk-breaching member above the feasible member in 15 of 30 feasible/infeasible pairs. Penalty weights 0.5, 1 and 2 reduced that count to 14, 12 and 12. Feasibility-first yields zero such inversions by construction. The difference matters to an optimizer that receives multiple candidate outcomes or compares partial progress.

## Exhaustive reference on the two GEPA development halves

Each grid includes P0 and all 89 alternatives. The grid answers a different question from the 11-action episode. Its multi-field alternatives were unavailable in a single researcher action. The 2022 halves and the pooled window were used for one-step sensitivity.

![The 2021 H1 and H2 grids showing signed CAGR gain versus drawdown change. M1 gives zero credit to points below the horizontal axis or beyond the drawdown limit.](historical-landscape.png)

| 2021 window | M1 zero / positive | Active feasible / drawdown fail | Positive gain with drawdown failure | M1 median / Q75 / max (pp) | Worst signed CAGR gain min / median / max (pp) | Unique M1 / signed / feasibility keys |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| H1 | 52 / 37 | 37 / 52 | 18 | 0 / 46.65 / 109.00 | −20.73 / +10.59 / +109.00 | 38 / 89 / 89 |
| H2 | 75 / 14 | 51 / 38 | 2 | 0 / 0 / 16.03 | −38.23 / −12.14 / +16.03 | 15 / 89 / 89 |

All grid receipt pairs completed and were active. M1 collapsed 127/178 alternatives to zero across the two windows. All 52 H1 zero outcomes and all 75 H2 zero outcomes were distinct within their respective panels. H1's 52 zeros all failed both drawdown guards. In H2, 37 zero candidates met both drawdown guards but had a nonpositive worst gain. Four H2 grid candidates failed only the stress drawdown guard. Across the two grids, six candidates' gains changed sign between base and stress, and all six were outside the one-field neighborhood. These differences help explain why both cost scenarios and a multi-field reference are useful for research design.

In H2 the grid found 14 positive M1 results while the legal one-step action set had zero. Ten configurations had positive M1 in both halves, all with a 20-session exit as part of a multi-field change. This is a descriptive result from the inspected grid. H1's leading configuration lost 23.58 pp in worst matched CAGR and breached both drawdown guards in H2. Across matched grid rows, signed-gain rank correlation was 0.39, 45 gains reversed sign, and feasibility changed for 38 policies. The grid reveals why one may need different benchmark tasks for #178 without establishing that any strategy is a forward improvement.

The scalar variants and feasibility-first selected the same first-place configuration in each grid. The distinction below first place remained material. In H2, signed gain ranked a drawdown-breaching alternative above a feasible one in 383 of 1,938 cross-status comparisons. Penalty weights 0.5, 1 and 2 left 362, 332 and 293 such inversions. A single scalar penalty therefore still trades off drawdown and return. The feasibility-first order preserves the guard precedence and gives a distance-to-feasibility signal for infeasible results.

The sweep executed 432 distinct scenario backtests. The verification recomputed the original M1 utility for every paired receipt, checked 432 receipt identities and confirmed byte-equivalent canonical contents for all 48 reused scenario receipts. The evaluator-only evidence ZIP contains the full evaluator receipts, per-scenario metrics, score summaries, development manifest and a flat score CSV. It is retained outside Git. SHA-256 `76f6ee5da987ae3c6f97e7c80223eb919c95dd624cc3c0cc82e0c042958f942b`.

## Interpretation for #178

The strategy scorer should distinguish a positive but infeasible result, a negative result that meets both guards, an inactive result, a tied economic outcome, and a non-comparable result. The strategy evidence is useful even when the measured-improvement gate retains P0. Keep a typed guard state alongside the signed gain and cost-specific loss distances. An outer-loop candidate can learn to avoid a regression or make a better falsifiable proposal without generating a positive M1 improvement in a given task. Whether the researcher actually learns or becomes more sample-efficient is a separate matched comparison. This study contains no researcher inference or live trading. Keep full-grid receipts evaluator-only. [Scoring contract v0.1](contract-v0.1.md) · [Issue #178](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/178)
