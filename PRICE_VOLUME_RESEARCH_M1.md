# Price/volume recursive research M1

M1 is a bounded historical research controller. It does not place trades or promote a trading policy. The trusted evaluator uses the saved price/membership bundle in read-only mode, keeps the fixed P0 rules and costs, and reports incomplete holdings as incomplete.

## Frozen research contract

- P0 is breakout 20 sessions, volume at least 1.5 times the previous 20-session mean, and exit after a previous-10-session low break, membership removal, or SPY regime turn-off. A0 is the frozen researcher instruction in `core/price_volume_agents.py` with empty notes.
- Each proposal changes exactly one allowed field. The evaluator measures policies on development (2021–2022), selection (2023–2024), audit (2025), and full (2021–2025) panels with base and stress costs. All panels use the same saved inputs and fixed dates.
- Research utility is the lower of the base/stress CAGR gains over P0, floored at zero, only when the proposal has a closed trade and no greater drawdown in either scenario. Each agent's ResearchScore averages exactly two proposals.
- A revised agent is accepted only with a complete, valid selection score at least 0.0001 higher than its incumbent and selection input-plus-output token use no more than 1.25 times the incumbent. Cached input tokens are reported separately.
- Accepted instructions and research notes are sent to the next generation's actual proposal and self-revision calls. Self-revision receives development receipts and a selection verdict, never selection scores or audit outcomes.
- The campaign uses at most 27 dispatches. A durable dispatch intent counts before process launch. An unsettled intent blocks automatic redispatch. Missing usage or a worker/runtime/tool failure blocks further inference.

The real worker uses the existing Codex CLI with fixed model/effort, a fresh ephemeral read-only directory outside the source checkout, structured JSON output, and disabled shell, apps, plugins, multi-agent, memories, image and web features. It receives no broker or market-data credentials. The controller checks the existing login and required CLI options without a model request; the first actual A0 proposal is the first usage-consuming call.

## Commands

Run these from the isolated implementation checkout in PowerShell:

```powershell
$taskPython = 'C:\Projects\trading_bot\RS-momentum-EMA-trading-bot\.agent-venv\Scripts\python.exe'
$taskDataRoot = 'C:\Projects\trading_bot\RS-momentum-EMA-trading-bot\.artifacts\data\development-sp500-v2'
$taskCampaign = 'C:\Users\llong\Documents\Codex\2026-12-18\i-w\work\m1-campaign'

& $taskPython price_volume_research.py inspect --data-root $taskDataRoot
& $taskPython price_volume_research.py run --data-root $taskDataRoot --output $taskCampaign
& $taskPython price_volume_research.py resume --output $taskCampaign
& $taskPython price_volume_research.py report --output $taskCampaign
```

`run` writes `events.sqlite3`, `report.json`, and `report.md` under a new output directory. `resume` revalidates source and input hashes, reuses settled responses, and never retries an intent without a settled result. `report` rebuilds the summary from the journal. Exit code 2 indicates a blocked or incomplete campaign; inspect `report.json` and the event journal for the exact reason.

The report includes proposals, measured metrics, decisions, agent hashes, model token usage, elapsed worker time, P0 coverage, and lineage. The journal retains the complete requests, responses, and evaluation receipts. It records token usage, not a dollar cost estimate. A scripted worker is useful for controller tests but is always marked as scripted and cannot support a genuine inference or agent-improvement claim.

## Limits

This uses retrospective market history and a constrained price/volume strategy grammar. It cannot establish economic validity, statistically reliable alpha, future profitability, or broker execution behavior. No dividends, borrowing, taxes, or measured historical transaction costs are included. Incomplete required P0 data blocks all inference and comparison; do not change dates, repair the saved data, drop a held position, or treat missing metrics as zero to make a run proceed.
