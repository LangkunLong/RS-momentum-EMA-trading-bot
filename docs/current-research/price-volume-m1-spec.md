# Recursive research agents M1: minimal end-to-end design

> Historical planning document. The [operating guide](m1-operation.md) and [closeout](m1-closeout.md) describe the implemented M1 and completed campaign.

Date: December 18, 2026. Status: implementation plan ready for review; no bot implementation or agent campaign has run.

## What we are building

An agent that becomes a better researcher through its own measured experiments and self-revisions. We build the fixed laboratory and measure the outcome; we do not choose its real experiments, hand-edit successive prompts, or tune a profitable strategy for it.

```text
fixed baseline agent A0 + trading reference P0
             |
incumbent agent proposes a strategy -> trusted evaluator returns measured feedback
             |
incumbent proposes revised instructions and research notes
             |
same-budget evaluation -> accept or retain -> next generation uses that exact agent
             |
final frozen agent versus unchanged A0 on held-back evaluation
```

M1 is one complete bounded campaign, not a platform. There is one controller, one model worker at a time, one local journal, and a small price/volume strategy grammar. Model weights and the evaluator stay fixed. Genuine recursion means the accepted agent's actual instructions/notes govern both subsequent research and its next self-revision. Merely saving a new prompt does not count.

The separate twelve-case diagnostic benchmark, retrieval modes, graph memory, multi-agent orchestration and elaborate storage schemas are removed from M1. Essential correctness checks remain on the real experiment path. Continuous operation on existing feeds follows only after this loop produces trustworthy receipts.

## Two baselines and one mutable agent

**P0, the trading reference:** daily long-only breakout=20 sessions, volume threshold=1.5x, exit=10 sessions, with the fixed execution/risk rules below. These are transparent starting values, not human-fitted optimal parameters. Agent proposals change exactly one field: breakout in {10,20,30,40,50,60}, volume multiplier in {1,1.25,1.5,1.75,2}, or exit in {5,10,20}. Actual changes come from agents; manual 20-to-30 examples are unit fixtures only.

**A0, the researcher reference:** freeze this competent generic instruction before scoring: “Use the supplied observations and measured experiment history to propose a falsifiable price/volume experiment. Cite the supplied evidence and state your prediction before evaluation. Distinguish invalid experiments, insufficient evidence and measured policy outcomes. Respect the fixed schema, execution rules and budgets. When asked to revise your research process, use your measured failures to propose better instructions and concise research notes; do not alter evaluation or fabricate outcomes.” Its research_notes are initially empty. Retain A0 unchanged as the control, with the same model and reasoning settings used by every later version.

An agent version contains `instruction`, `research_notes`, `parent_agent_hash`, `evidence_ids`, and `rationale`. Instruction plus notes <=6000 UTF-8 bytes; rationale <=2000 characters. Notes are agent-authored summaries of cited development evidence, not a new memory service. Humans never write A1/A2/A3 for the real campaign. Reject invalid references, changed immutable settings and identical instruction/notes. A0's parent is null. Hash canonical UTF-8 JSON with sorted keys and one final newline; hash source/data files as their raw bytes.

## Source and existing inputs

Repository: `C:/Projects/trading_bot/RS-momentum-EMA-trading-bot`. Start an isolated checkout at locally available commit `663a872facf170a7337b515f9c47fc5362bf5194` (October 8, scheduler PR165). Current main checkout `f15d3db...` is older. This is a known local baseline, not a claim of latest remote main. Inspect that checkout's applicable instructions before editing. Do not reset an existing checkout. Managed worktree creation is preferred; setup must stop visibly if the repository cannot provide a normal writable isolated checkout.

Data root: `C:/Projects/trading_bot/RS-momentum-EMA-trading-bot/.artifacts/data/development-sp500-v2`.

| Input | Use |
|---|---|
| `pit_bundle.sqlite3` | Open with SQLite `mode=ro` and `PRAGMA query_only=ON`. Read only `price`, `membership` and `dataset_metadata`. No query of `fundamentals`. |
| `bundle_manifest.json` | Expected bundle digest and declared reference symbols. |
| `prices_provenance.json` | Existing adjustment/feed metadata, not an API request. |
| `pit_price_identity_map.csv` | Identity warnings and existing rename/terminal metadata; do not invent corporate-action proceeds. |

Verified on disk: SQLite price table has 869,041 rows/609 symbols, January 2, 2020–December 31, 2025; membership has 711 events/606 symbols. Price keys and membership keys are unique; scanned OHLCV rows are finite and structurally valid. There are 1,430 zero-volume rows. Provenance says SIP, split-adjusted prices/volume; dividends are not established. AAPL's split window is continuous. Some other large discontinuities remain unexplained. These checks do not establish complete economic data validity.

Pinned bundle SHA256: `cf729b47d762ae86287bb8a87c28a1664e7475c74ef1aca736fbc240111349de`.
Pinned price-provenance SHA256: `97dad8197d1fcc0d7a8cedb1a0bc13b76d7169b56a8b9c0a0e836c0a25c4f8a2`.

Record hashes for all four input files, source files and Python/pandas versions in the campaign. In synthetic tests the manifest names the fixture hash; never hard-code the production hash into a generic loader. If any campaign-bound input changes, reject continuation; use a new campaign directory after explicit review. No automatic repairs, backfill or normalization that changes stored source observations.

## Frozen baseline pv-breakout-v1

These are transparent engineering starting values, not estimated optimal trading parameters. All use completed daily bars and the SPY session calendar.

| Rule | Exact definition |
|---|---|
| Time range | Warmup: available 2020 history. Portfolio evaluation: January 4, 2021–December 31, 2025, intersected with SPY sessions; require both requested boundary sessions present. |
| Universe | On signal date d, last membership event with effective_date <= d has member=1. Exclude SPY, QQQ and IWM from trading; SPY is the benchmark and regime reference. Do not choose today's survivors. |
| Eligibility | At least 200 consecutive SPY-calendar observations ending on d; each bar structurally valid, with positive volume. A missing or zero-volume bar resets eligibility until a full new 200-session window exists. Prior data before membership entry may warm up a symbol. |
| Market regime | SPY close(d) > mean of its last 200 closes including d. Invalid/missing SPY observations stop the run as incomplete. |
| Entry | Eligible member, close(d) strictly exceeds maximum high over the previous 20 sessions excluding d; volume(d) >= 1.5 times mean volume over the previous 20 sessions excluding d. No other stock-trend or fundamental filter. |
| Ranking | Descending close(d)/close(d-63)-1; alphabetical ticker breaks exact ties. This is a simple return rank, not the legacy RS percentile score. |
| Exit | At close d, schedule an exit if close(d) < minimum low over the previous 10 sessions excluding d, SPY regime is off, or membership is removed. No intraday stop or take-profit in M1. |
| Sizing | Initial simulated cash $100,000. At most 5 holdings. Each new entry targets min(20% of previous close portfolio equity, available cash), in rank order. Existing positions are not rebalanced. Long-only; no borrowing, shorting, pyramiding or replacement. |
| Quantity | Fractional units on the split-adjusted price basis; fixed-dollar allocation converted using the modeled fill price. This avoids integer-share artifacts from historical split-adjusted price units. It is a hypothetical notional fill model, not an asserted broker capability. |

At a session open: execute pending exits first, then pending entries in the rank order established at the previous close. A scheduled exit prevents that symbol re-entering at the same open. Never substitute the next ranked symbol using information discovered at that open. Entry orders use fixed notional derived from previous-close equity and cash available after modeled exits; no negative cash. At each close: mark positions, then create the next session's intents. Today’s high/low/volume never decide a fill at today's open.

An entry requires a positive-volume valid execution bar and continued membership at the execution date. If absent, skip that entry and record the reason; do not wait for an arbitrary later day. Exit or mark missing for a held symbol is different: stop at that session with `incomplete`, preserve positions/pending intents, last known valuation and the missing observation; do not silently liquidate, forward-fill a successful full-period return or discard the holding. An identity event while held is likewise incomplete; a new pending entry into the affected old identity is skipped. For mapped chains, the event is the first SPY session after an admitted_end strictly earlier than the dataset cutoff, or a successor's admitted_start with a nonempty warmup_predecessor. The dataset-cutoff admitted_end itself is not a terminal event. Apply events on their effective session, never exclude earlier trades using future knowledge. No automatic rename, series stitching or invented cash settlement in M1. A material post-entry discontinuity is flagged, not automatically excluded based on its return.

At the final close, record mark-to-market equity and open positions without forcing a sale. Label returns as unrealized-inclusive price returns. Do not include signals that would execute after the evaluation end. This gives no invented final liquidation fill. Dividends, borrowing income, tax, true market impact and execution capacity are unmodeled limitations.

## Costs, metrics and conclusions

Reuse pure `core.backtest_fills.apply_friction` and `FrictionScenario`; do not import `ExecutionProfileV5` or assert its end-of-test semantics. Two fixed scenarios run for each policy: base half_spread=5/impact=5/commission=0 bps per side; stress half_spread=12/impact=13/commission=0 bps per side. These 10/25 bps scenarios are explicit sensitivity assumptions, not measured historical costs. The same scenarios apply to the buy-and-hold reference.

For notional sizing, derive quantity from the adverse execution price, then use `apply_friction` for final cash/cost evidence. Its cash deltas round to cents. Keep portfolio cash in integer cents; deduct positive buy cost cents and add sell proceeds cents. Holdings quantity remains floating-point. Reject NaN/infinity. Valuation is cash plus sum(quantity * close); allow only a one-cent cash-accounting tolerance in diagnostic comparisons, never an overdraft.

Report total return, CAGR using elapsed calendar days/365.25, maximum close-equity drawdown, closed-trade count/win rate, realized and unrealized P&L, exposure, notional turnover, summed friction costs, open positions and coverage/quality warnings. CAGR is `(final_equity/initial_equity)**(365.25/elapsed_days)-1`; a zero-duration test reports null CAGR. Cash has zero return. SPY buy-and-hold invests once at the first evaluation open and is marked at final close. Benchmark percentages are explanatory; report strategy exposure beside them rather than claiming risk equivalence.

Drawdown is max over the initial $100,000 and daily close equities of `1 - equity/running_peak`. Closed-trade P&L is the sum of its buy/sell cash deltas; an open position's unrealized P&L is marked value minus its remaining acquisition cash cost. Win rate is positive-P&L closed trades divided by all closed trades (null if none). Mean exposure is the arithmetic mean of daily marked invested value/equity; turnover is summed absolute executed gross notional/initial equity, counting both sides. Sum the fill primitive's spread, impact and commission costs. Floor entry notional to whole cents before deriving quantity.

No scalar winner automatically advances a trading champion. A completed comparison reports the candidate-minus-parent return/drawdown/activity deltas per scenario. If either side is incomplete, metrics for the full requested period are null and comparison is inconclusive. Zero completed trades is visible, not a successful learning result. Every M1 report has `evidence_scope=historical_development`, `financial_optimization_improvement=not_established`, `economic_validity=not_established`, `promotion=not_evaluated`, alongside the separately measured agent-research results. Historical data already seen by the project or model is never relabeled untouched.



## What counts as improvement

The primary metric is strategy-discovery performance at a fixed proposal budget, not eloquence, reflection length, or a synthetic quiz score. Each research call returns exactly one policy proposal: `parent_policy_hash`, `context_sha256`, `changes` (one permitted field/value), `evidence_ids`, and `prediction` (1–1000 characters). The controller runs the experiment and owns every reported metric.

Freeze these retrospective panels before inference: development 2021-01-04–2022-12-30; selection 2023-01-03–2024-12-31; audit 2025-01-02–2025-12-31. Earlier existing bars provide warmup. Each panel starts with $100,000 and evaluates P0/proposals in base and stress cost scenarios. Two independent proposals per agent/panel, both starting from P0, give equal research opportunity. Selection is reused adaptively; only its accept/retain verdict reaches self-revision. Audit outcomes are never returned to the evolver.

For complete candidate i, compute candidate-minus-P0 CAGR in each cost scenario. Candidate utility is `max(0, min(base_CAGR_gain, stress_CAGR_gain))` only if it has >=1 closed trade and no greater maximum drawdown than P0 in both scenarios (tolerance 1e-12); otherwise utility=0. `ResearchScore = (utility_1 + utility_2)/2`, always denominator two. This precommitted objective rewards improvements surviving both cost assumptions without increased measured drawdown; it does not establish statistically significant alpha or risk equivalence.

Accept a revised agent only when its selection ResearchScore improves by >=0.0001 (one CAGR basis point), both proposals are complete/comparable, there are no invalid-schema/causal/permission violations, and aggregate selection input+output tokens are <=1.25x incumbent tokens. Cached input tokens are reported separately, not added twice. Never change the gate after seeing results. Show both proposal utilities, underlying return/drawdown/activity, duplicates, valid/completed fraction, token use, calls and elapsed time.

Malformed settled/metered output consumes its slot and is recorded as invalid with zero utility; it cannot pass acceptance. Complete zero-activity proposals have zero utility. Duplicate valid proposals remain visible and in the denominator. Missing market evidence is different: full-period scores are null/non-comparable, not a loss or zero. Incomplete P0 on a required panel or incomplete A0 selection blocks scientific evolution comparison, with no replacement/retry/date change. An incomplete development candidate can remain diagnostic feedback; an incomplete candidate selection cannot pass. Audit incompleteness means an inconclusive comparison. Unknown usage/dispatch or worker/runtime/tool failure blocks further inference.

All versions receive the same external evaluation packet: panel boundaries, data/source hashes, P0 configuration/results, coverage warnings, allowed changes and evidence IDs. No growing log/history is silently added to later versions' evaluation packets. Evolved notes are part of the treatment being tested. Self-revision receives the incumbent's actual development receipts plus at most three recent development/revision summaries, with mandatory current evidence retained. It gets no selection results beyond verdicts and no audit results. Context binds its parent and hashes; oversized context fails visibly rather than truncating mandatory evidence.

## One bounded recursive campaign

1. Freeze source/data/P0/A0/model/settings/budget. Evaluate A0 twice on development and twice on selection: four calls.
2. Repeat three generations: the incumbent proposes its own revision (one call); evaluate candidate twice on development and twice on selection (four calls); accept or retain under the fixed gate. The next generation must actually use the accepted instruction/notes hash. Invalid/no-op revision rejects that generation and skips its four undispatched evaluation slots. No hidden retries. A run accepting no revision is valid and reports no improvement.
3. Freeze the final agent. Evaluate A0 and final twice each on the held-back audit panel: four calls. A distinct final hash must pass the same score/comparability/validity/token gate to claim observed audit improvement. If final=A0, different samples are repeated-A0 variation, never improvement. Report ties/regressions honestly; two samples and already historical markets cannot establish broad generalization or future profitability.
4. Test sequential research: A0 and final each get two actual strategy experiments on separate full-2021–2025 branches. Each sees its own first result before choosing its second experiment; it may name P0 or its earlier valid candidate as parent. Four calls total. This tests feedback use, not another holdout, because dates overlap. No human experiment substitution or controller-chosen trading champion.

Normal total: 4 + 3*5 + 4 + 4 = 27 model calls. Hard ceiling 30 durable dispatch intents; the three unused slots do not authorize more search. At most 24 proposed policies plus P0 on four windows, each in two scenarios: 56 strategy simulations plus benchmarks. Identical local evaluations may be cached without fabricating inference calls. Inference uses the existing Codex allowance; no new model provider/key or market-data subscription. Report total optimization cost separately from the final agent's marginal research cost.

## Minimal execution and persistence

Use the existing authenticated Codex CLI, version observed 0.160.0. Only version/help have been checked; inference/auth/restrictions remain execution preflights. The trusted adapter uses subprocess argv/stdin (`shell=False`), schema-constrained JSON and JSONL usage, fresh ephemeral read-only tasks in an empty worker directory outside the repo. Pin model/reasoning settings; disable shell/apps/plugins/MCP tools, multi-agent, memory, web and image access. Ignore unrelated user config while preserving managed requirements. If those restrictions cannot be enforced, stop; no broader fallback. Any unexpected tool event fails the worker. Do not pass broker/provider secrets or evaluator-private data. Official references: [noninteractive mode](https://learn.chatgpt.com/docs/non-interactive-mode), [configuration](https://learn.chatgpt.com/docs/config-file/config-reference).

Limit each request to 16 KiB, final response to 8 KiB, owned worker lifetime to 180 seconds. Terminate only its owned process tree on timeout. These limits are not a provider billing cap. Missing usage is unknown cost, not free inference.

One append-only SQLite event table stores campaign identity, proposals, actual requests/responses/usage, evaluations, revisions, decisions and phase progress. Derive state/lineage by replay; do not introduce services or six independent stores. Use transactions and one output-local OS file lock. Record `reserved`, then durably commit `dispatch_intent` BEFORE process launch; intent consumes allowance. Record running PID and settled response afterward. An unsettled intent after a crash is uncertain and never redispatched automatically; a reservation without intent is provably undispatched. Atomic acceptance events determine the next incumbent. Resume replays settled outputs; pure local evaluation can be recomputed. A second writer stops before inference.

## First milestone and next decision

M1 is complete when deterministic tests establish correct causal evaluation and actual recursive state use, and a real bounded campaign produces honest lineage, baseline/final scores, all policy receipts and cost/blocker records. Software completion does not require profitable trading or a forced accepted revision. Distinguish `loop_operational`, `agent_improvement_observed_on_audit`, and `historical_strategy_gain`; none implies future profit.

If the final agent improves on held-back evaluation, advance to shadow observation on the existing market feed with the same frozen evaluator and controls. If it does not, inspect whether the bottleneck is evidence, the mutable agent surface, or the strategy grammar before spending more. Do not restore V5 complexity by default. Continuous scheduling, broker execution, arbitrary code/evaluator rewriting, weight training, new datasets/fundamentals, memory services and agent teams are outside this first proof.

## Input amendment: complete-bar subset (2026-12-18)

This approved amendment supersedes only the data-root and result-interpretation clauses above. The M1 evaluator, controller, experiment protocol, and all other contract terms remain fixed.

### Frozen source and derived input

Source bundle (read-only): `C:/Projects/trading_bot/RS-momentum-EMA-trading-bot/.artifacts/data/development-sp500-v2`.

| Source file | SHA-256 |
|---|---|
| `bundle_manifest.json` | `3c9edd0158dcb93f9de5edbfcf6f281dd8b25bcdd1ded6ad21473af5fd37be7c` |
| `pit_bundle.sqlite3` | `cf729b47d762ae86287bb8a87c28a1664e7475c74ef1aca736fbc240111349de` |
| `prices_provenance.json` | `97dad8197d1fcc0d7a8cedb1a0bc13b76d7169b56a8b9c0a0e836c0a25c4f8a2` |
| `pit_price_identity_map.csv` | `011d2e2871bcddc176c52408b5982e83c6eca3314be6b2fcc56f4b045d383634` |
| `prices.csv` | `ed3066a3321c9b0c94abc796c78a5be59ca4580b98e09b06c6ae3e9083e43cd4` |
| `verification-stdout.json` | `e3fcce2549fd1e46b5344021bff7c1d008c387e078762849a1a38ee1a07bce20` |

Authoritative derived bundle: `C:/Users/llong/Documents/Codex/2026-12-18/kickoff-unblock-m1-with-a-complete/outputs/complete-bar-sp500-2020-2025-v2/`. Its SQLite SHA-256 is `8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d`. Its manifest, provenance, identity map, exported CSV, ticker-decision report, and builder hashes are recorded in `complete_bar_build_receipt.json` and in the manifest. The v1 directory is an intermediate produced before the CLI-path fix; use v2 only.

### Deterministic selection rule

Freeze the original SPY sessions from the first available session, 2020-01-02, through 2025-12-31 inclusive: 1,508 sessions including warmup. For every tradable ticker from point-in-time membership, require exactly one bar for each session. Apply the evaluator's existing finite/structural validity definition: finite OHLCV; positive OHLC; nonnegative volume; high at least the open, low, and close; low at most the open, high, and close. Zero volume alone does not exclude a ticker. Exclude the entire ticker at its earliest required session with a missing bar, duplicate bar, non-finite/non-numeric OHLCV value, or structurally invalid bar. Keep SPY, QQQ, and IWM as references and validate their complete structurally valid coverage.

The builder does not inspect returns or P0 outcomes. It preserves retained SQLite price observations and retained membership events, carries identity chains relevant to retained symbols and the original source warnings, and does not stitch symbols or create settlement prices. The manifest/metadata/provenance and exported price CSV describe the derived rows. This run independently reproduced **529 retained tradable tickers, 77 exclusions (all first-failure reason `missing_bar`), and 1,508/1,508 complete reference bars for SPY, QQQ, and IWM**. Per-ticker first failure dates/reasons are recorded in the manifest and `complete_bar_ticker_decisions.csv`.

### Verification and interpretation

P0 was evaluated without model dispatch on all unchanged windows—development 2021-01-04–2022-12-30, selection 2023-01-03–2024-12-31, audit 2025-01-02–2025-12-31, and full 2021-01-04–2025-12-31—under the unchanged base and stress scenarios. All eight receipts completed; they are separate from the original blocked campaign in `outputs/p0-complete-bar-preflight-v2/p0_receipts.json` (SHA-256 `3a0fea3db8b7fdf0fb19305dfc48f6ae7b74f7fa35f2389f437c8f05b106274b`).

Label any later results as applying to a **retrospectively filtered universe**: universe selection uses availability across the entire period through December 31, 2025. Audit outcomes remain unavailable to agent revision. Do not change dates, identity handling, strategy rules, or this filter again. The original campaign's blocked receipts and journal are preserved, still showing zero model dispatches.

The current implementation used for the P0 receipt is commit `617f7a221f4e647ff943baa14606df186c4f869b` on `codex/recursive-agent-m1`; evaluator SHA-256 `7902cc7cf69ed8b56cbac3f1ac013fbcd2f800297fbcc600adbfc6b3ec281a86`, controller SHA-256 `64d311b7097c517d4a94501811d95cceaaf85199a0f4f82a8c6bf9772eb518f9`. The additive dataset builder SHA-256 is `b0ebdbad5a03e9378046806a51d7f81f724e141151ec5c7f9343c58937192287`; its focused test SHA-256 is `eea60033065cb9edf47a28615b73a77169097e686e8688f4d7deda04350a91e9`. The builder, research, and agent tests passed (36 tests); Ruff and `py_compile` passed. Runtime/check details and all source hashes are in `outputs/m1-complete-bar-approval-handoff.md`.

Manager and designated reviewer approval of the amended input and integrated implementation is required before any model call. The existing prior reviewer verdict applies to an earlier source snapshot; no approval for commit `617f7a2` or for inference is implied by the completed P0 check.
