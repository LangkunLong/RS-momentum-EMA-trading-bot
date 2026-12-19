# Price/volume recursive research M1

M1 is a bounded historical research controller. It does not place trades or promote a trading policy. The trusted evaluator uses the saved price/membership bundle in read-only mode, keeps the fixed P0 rules and costs, and reports incomplete holdings as incomplete.

## Frozen research contract

- P0 is breakout 20 sessions, volume at least 1.5 times the previous 20-session mean, and exit after a previous-10-session low break, membership removal, or SPY regime turn-off. A0 is the frozen researcher instruction in `core/price_volume_agents.py` with empty notes.
- Each proposal changes exactly one allowed field. The evaluator measures policies on development (2021–2022), selection (2023–2024), audit (2025), and full (2021–2025) panels with base and stress costs. All panels use the same saved inputs and fixed dates.
- Research utility is the lower of the base/stress CAGR gains over P0, floored at zero, only when the proposal has a closed trade and no greater drawdown in either scenario. Each agent's ResearchScore averages exactly two proposals.
- A revised agent is accepted only with a complete, valid selection score at least 0.0001 higher than its incumbent and selection input-plus-output token use no more than 1.25 times the incumbent. Cached input tokens are reported separately.
- Accepted instructions and research notes are sent to the next generation's actual proposal and self-revision calls. Self-revision receives development receipts and a selection verdict, never selection scores or audit outcomes.
- The campaign normally uses at most 27 dispatches, with a hard ceiling of 30 dispatch intents. A durable dispatch intent counts before process launch. An unsettled intent blocks automatic redispatch. Missing usage or a worker/runtime/tool failure blocks further inference.

The real worker uses the existing Codex CLI with fixed model/effort, a fresh ephemeral read-only directory outside the source checkout, structured JSON output, and disabled shell, apps, plugins, multi-agent, memories, image and web features. It receives no broker or market-data credentials. The controller checks the existing login and required CLI options without a model request; the first actual A0 proposal is the first usage-consuming call.

## Approved input amendment

The approved campaign input is the v2 complete-bar bundle derived from the original
`development-sp500-v2` saved data. It freezes the 1,508 SPY sessions from
2020-01-02 through 2025-12-31, including warmup. A tradable ticker is retained
only if it has exactly one finite, structurally valid OHLCV bar on every session;
zero volume is valid. SPY, QQQ, and IWM remain references and each must cover
every session. This rule retained 529 tradable tickers and excluded 77. The
selection did not use returns or P0 results.

This is a **retrospectively filtered universe**: full-period data availability
determines which tickers are included, so results do not represent the original
unfiltered point-in-time universe. All campaign reports and summaries interpreting
results must state that limitation. The amendment leaves the P0/A0 rules, panels,
costs, evaluation, worker controls, and budgets unchanged.

The v2 database SHA-256 is
`8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d` and
its manifest SHA-256 is
`0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc`.
The bundle's `complete_bar_build_receipt.json`, `bundle_manifest.json`,
`complete_bar_ticker_decisions.csv`, and `prices_provenance.json` record the
source and derived file identities, rule, exclusions, and builder hash. The v1
bundle is an intermediate and is not the approved input. The separately saved
v2 P0 preflight has eight complete receipts and made no model calls; its receipt
SHA-256 is `3a0fea3db8b7fdf0fb19305dfc48f6ae7b74f7fa35f2389f437c8f05b106274b`.
The original campaign and its incomplete P0 evidence remain separate.

To reproduce the derivation from the frozen source, set `$taskPython` to a working
Python environment with project dependencies and provide a **new**, nonexistent
output directory. Compare its receipt and identities with the approved v2 evidence;
do not overwrite or replace the approved v2 input.

```powershell
$taskPython = 'C:\path\to\python.exe'
$taskSource = 'C:\Projects\trading_bot\RS-momentum-EMA-trading-bot\.artifacts\data\development-sp500-v2'
$taskDerived = 'C:\path\to\new-complete-bar-output'
& $taskPython scripts/build_complete_bar_dataset.py --source $taskSource --output $taskDerived
```

## Commands

Run these from the isolated implementation checkout in PowerShell. Set `$taskPython` to a working Python environment with the project dependencies. Run the campaign only after the required reviewer clearance of the pushed source and exact v2 input. The explicit data root is required: the CLI default points to the original, incomplete bundle.

```powershell
$taskPython = 'C:\Projects\trading_bot\RS-momentum-EMA-trading-bot\.agent-venv\Scripts\python.exe'
$taskDataRoot = 'C:\Users\llong\Documents\Codex\2026-12-18\kickoff-unblock-m1-with-a-complete\outputs\complete-bar-sp500-2020-2025-v2'
$taskCampaign = 'C:\Users\llong\Documents\Codex\2026-12-18\i-w\work\m1-campaign-complete-bar-v2'

& $taskPython price_volume_research.py inspect --data-root $taskDataRoot
& $taskPython price_volume_research.py run --data-root $taskDataRoot --output $taskCampaign
& $taskPython price_volume_research.py resume --output $taskCampaign
& $taskPython price_volume_research.py report --output $taskCampaign
```

`run` writes `events.sqlite3`, `report.json`, and `report.md` under a new output directory. `resume` revalidates source and input hashes, reuses settled responses, and never retries an intent without a settled result. `report` rebuilds the summary from the journal. Exit code 2 indicates a blocked or incomplete campaign; inspect `report.json` and the event journal for the exact reason.

The report includes proposals, measured metrics, decisions, agent hashes, model token usage, elapsed worker time, P0 coverage, and lineage. The journal retains the complete requests, responses, and evaluation receipts. It records token usage, not a dollar cost estimate. A scripted worker is useful for controller tests but is always marked as scripted and cannot support a genuine inference or agent-improvement claim.

## Limits

This uses retrospective market history and a constrained price/volume strategy grammar. It cannot establish economic validity, statistically reliable alpha, future profitability, or broker execution behavior. No dividends, borrowing, taxes, or measured historical transaction costs are included. Incomplete required P0 data blocks all inference and comparison; do not change dates, repair the saved data, drop a held position, or treat missing metrics as zero to make a run proceed. The approved v2 input is an explicitly documented, one-time change of research universe; it does not fix the original missing bar.
