# Strategy scoring contract v0.1

**Identifier** `strategy-score/m1-paired-v0.1`. Proposed for offline review in [#177](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/177). The strategy evaluator consumes deterministic receipts for one policy and one fixed P0 on one panel. [#178](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/178) owns aggregation across proposals, episodes and budgets. Trading promotion remains a separate decision.

## Inputs and identity

| Field | Required semantics |
| --- | --- |
| `contract_id`, `profile_id` and `profile_sha256` | Version the schema/formula separately from the fixed P0, applicable guards, cost scenarios and receipt conventions. Use canonical JSON with lexically sorted keys and a final newline, as in M1, for local content hashes. |
| `panel` | ID and exact inclusive first/last SPY sessions, ordered session-calendar digest, pre-start warmup policy, and evidence scope. Each comparison begins with the fixed capital and reset state of that panel. |
| `evaluator` and `data` | Evaluator source and fill-primitive digests, execution semantics, pinned runtime, data manifest and input digests, as-of prefix digest, and universe curation flag. Keep these in the trusted evaluation envelope when legacy receipts omit them. |
| `reference_policy`, `candidate_policy` | Trusted policy ID, canonical config and hash. P0 for this profile is (20 breakout sessions, 1.5× entry volume, 10 exit sessions). Grammar validation and proposal lineage happen before scoring. A full-grid policy can be a valid offline reference configuration without being an allowed single-step proposal. |
| `reference_receipts`, `candidate_receipts` | Exactly one independently evaluated complete or explicitly incomplete receipt per strategy and scenario. Each includes receipt hash, status/reason, scenario ID and cost components, requested dates, metrics or null, and evidence links. Ordered daily equity and fills support diagnostics. |
| `scenario` | `base` uses 5 half-spread + 5 impact + 0 commission bps per side. `stress` uses 12 + 13 + 0 bps. Match full scenario identity within each pair. The evaluator applies each independently, including its effects on sizing. |

Reject duplicate or unexpected scenarios, conflicting identities, mismatched data/source/execution/initial capital/panel, untrusted digests, malformed policy bindings, and malformed metric types. A valid receipt with a missing required metric, zero elapsed days, or an incomplete scenario produces a non-comparable panel. Nonfinite supplied values, impossible domains, and contradictory status/metrics are invalid receipts. No functions trigger simulations, inference, or filesystem access outside the supplied receipts. For comparable scenarios CAGR is finite, drawdown is a finite nonnegative loss fraction in `[0,1)` on the positive equity path, and closed trades is a nonnegative integer. Numeric booleans are invalid. Missing optional paths or metadata used only for supplemental diagnostics give null diagnostics with a reason. They do not make a correctly bound complete pair non-comparable.

## Formula and ordering

For each scenario `s`, let `g_s = CAGR(candidate,s) − CAGR(P0,s)` and `d_s = MDD(candidate,s) − MDD(P0,s)`. Drawdowns are nonnegative loss magnitudes. Positive `d_s` is worse risk. Let `g = min_s(g_s)` and `v = max_s(v_s)`, where `v_s` is defined by the drawdown guard below. Retain each raw `d_s` alongside the guard outcome and violation. The tolerance is the legacy numerical guard tolerance, expressed in fraction units.

- **Activity pass** requires at least one candidate closed trade in **each** scenario. P0's activity is reported. It is not a new guard.
- **Drawdown pass** requires `MDD(candidate,s) <= MDD(P0,s) + 1e-12` in **each** scenario. Calculate the guard with that addition and comparison, then set `v_s = d_s` where the comparison fails and `v_s = 0` otherwise. A near-zero raw delta can pass the guard.
- **Legacy M1** is `max(0,g)` when both guards pass, otherwise `0`. The definitive replay check is equality to the frozen `research_utility` for valid comparable inputs. Both guards passing does not guarantee improvement.
- **Search comparisons** maximize the following tuple lexicographically, only among comparable outcomes in the same frozen profile and panel. Equal tuples are performance ties. Stable ordering by configuration hash may break scheduling ties and has no fitness meaning.

| `strategy_status` | Key | Meaning |
| --- | --- | --- |
| `active_feasible` | `[2, 0, g]` | Recognize signed progress or regressions within the existing risk and activity guards. |
| `active_infeasible` | `[1, -v, g]` | Give feedback about distance to feasibility. Use return to break equal-violation ties. |
| `inactive` | `[0, 0, 0]` | Keep financially diagnostic metrics available and withhold return-based improvement credit when activity is missing. |
| `noncomparable` | `null` | Required evidence is incomplete, absent or undefined. Unranked. |
| `invalid` | `null` | Invalid proposal or receipt/envelope. Unranked. Preserve proposal and evaluator failure provenance separately. |

Reject any promotion attempt using a search key. The key is ordinal. Its tiers and components have different meanings. Never average it, flatten it into an ad hoc weighted scalar, or treat null as zero. A scalar-only consumer may use frozen M1 as a baseline plus the typed evidence. Adopting a new scalar fitness or mapping to an adapter sentinel requires a separate, documented #178 experiment. An episode all zero under legacy M1 can still yield useful evidence. If it has no active feasible candidates, report exactly that and evaluate any recovery relative to risk limits under the same task. An inactive P0 and very small reference drawdown can make feasibility unusually restrictive. Keep that fact visible.

## Output and units

| Field | Type and direction |
| --- | --- |
| `strategy_status`, `comparable`, `reason_codes[]` | Summarize validity and availability separately from guard violations. Use stable reason codes for incomplete candidate/reference, missing metric/path, invalid proposal/receipt, scenario/input mismatch, inactive, excess drawdown, and no strict gain. Return every applicable reason and implicated scenario. Include runner/provider failure as its own observed event outside strategy scoring. Preserve incomplete date and receipt IDs. |
| `scenario_results.base`, `.stress` | Candidate/reference receipt hashes, status, CAGR, total return, MDD, closed-trade count, and exact signed deltas. Include `activity_pass`, `drawdown_pass`, reference drawdown limit, `drawdown_delta`, `drawdown_violation`, and cost assumptions. Expose a valid individual scenario when its partner is incomplete. Never emit a merged score for a partial pair. |
| `legacy_m1_utility`, `signed_worst_cagr_gain`, `max_drawdown_violation`, `search_key` | Nullable. All scores and deltas other than the ordinal tuple tier are dimensionless fractions in their respective metric units. Higher return and gain are better, lower drawdown and violation are better. `0.02` CAGR gain displays as +2 percentage points. Use full precision for ranking with display rounding only. |
| `guards`, `measured_gain_pass`, `promotion_status` | Guard values true/false or null when no full comparison. `measured_gain_pass` requires both guards and `g > 0`, the same positive in-panel result as M1. It represents historical measurement. `promotion_status` is always `not_evaluated`. Later acceptance gates may be stricter than these necessary checks. |
| `diagnostics` | Per scenario total return, daily-return downside deviation, daily empirical 95% expected shortfall, eligible session count and tail mass, exposure fraction, close drawdown path or drawdown episode evidence IDs, counted fills/trades, end-open count, turnover, friction, warnings and skipped/terminal states. Raw gains and raw signed drawdown remain visible for inactive candidates. |
| `provenance` | Contract/profile, panel and market-input identity, policy/envelope/receipt IDs and digests, source/runtime, execution conventions and append-only experiment identity. Record trust/coverage flags, duplicate/cache status and cohort retrospectivity. Cache by full evaluation identity, never by policy alone. |

The diagnostic daily return is `r_t = E_t/E_(t−1) − 1`, with initial cash before the first close and no external cash flows. Downside deviation is `sqrt(mean(min(r_t,0)^2))` across *all* observed sessions. The zero target matches the modeled cash convention. Empirical ES is mean loss across the upper 5% probability mass of `−r_t`, using fractional mass at the boundary rank. It is a daily loss fraction, can be negative if the entire selected tail has gains, and gets a low-tail-support flag when `0.05 × session_count < 10`. Ten observations of tail mass is a reporting heuristic and does not establish independence or adequacy. Turnover is gross buy plus sell notional / initial capital for the full panel. Friction is embedded in net equity already and is separately reported in USD. Neither diagnostic changes the feasibility guard or charges costs twice.

## Conformance examples

Illustrative receipt metrics use P0 CAGR `(.10, .08)` and MDD `(.20, .20)`, with tuples in base/stress order. Active examples have at least one candidate closed trade in each scenario. Decimals below are explanatory.

| Candidate CAGR / MDD | Situation | M1 | Signed `g` | Search key |
| --- | --- | ---: | ---: | --- |
| `(.12,.105) / (.20,.19)` | Feasible improvement | .02 | .02 | `[2,0,.02]` |
| `(.14,.075) / (.20,.19)` | Base gain reverses under stress | 0 | −.005 | `[2,0,-.005]` |
| `(.20,.16) / (.23,.22)` | Both drawdown guards fail | 0 | .08 | `[1,-.03,.08]` |
| `(.10,.08) / (.20,.20)` | Equal outcomes | 0 | 0 | `[2,0,0]` |
| `(.20,.16) / (.23,.22)`, no stress closed trade | Both activity and risk reasons visible | 0 | .08 | `[0,0,0]` |
| Stress receipt incomplete, base complete | Partial evidence | null | null | null |

With a penalty coefficient of 1, the drawdown breach example gets `.08 − .03 = .05`, above the feasible gain of `.02`. This illustrates why penalty scores cannot substitute for acceptance. The runner compares weights `.5/1/2` as predeclared diagnostics and excludes inactive candidates from this scalar comparison.

In the historical 2021 H1 replay, moving P0's volume multiplier to 1.75 gave +17.69 and +17.06 percentage points of CAGR gain in base and stress. It increased corresponding max drawdowns by 3.96 and 3.75 points. A 50-session breakout lost 8.59 and 8.43 points of CAGR and increased drawdowns by 6.30 and 6.95 points. Both returned M1 zero. Both retain their infeasible status under this contract, and the paired records expose the direction of the return effect and distance to the drawdown bound. [Historical replay](historical.md)

## Downstream use and version changes

For #178, pass the frozen M1, strategy status, signed gain, risk distances and evidence references together, with duplicate flags. Preserve one-step eligibility and offered-slot accounting. Downstream must choose its own repeated-episode utility, null handling, acceptance gate and budget treatment before testing a researcher. Full-grid solutions and ranks stay in an evaluator-only reference store. A proposed policy's own causal receipt may be feedback in its assigned episode. No other oracle rows, ranks, selection data or audit observations go into the researcher context.

Version any change in status/guard semantics, metric formula, units, ordering, provenance validation or missingness treatment. Register a new profile hash for changed P0, thresholds, cost settings, data conventions or panel policy. Side-by-side replay is required before migration. Existing M1 journals and numbers stay attributable to the original formula. v0.1 is suitable for shadow comparison. It requires development replay and review before any live use or integration into optimizer selection.
