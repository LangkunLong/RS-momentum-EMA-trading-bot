# Recursive Agent Optimization M1 Implementation Plan

> Historical planning document. The [operating guide](m1-operation.md) and [closeout](m1-closeout.md) describe the implemented M1 and completed campaign.

> **For agentic workers:** Implement sequentially with `superpowers:executing-plans` after user review; use the subagent-driven workflow only if selected. All work below is prospective.

**Goal:** Build the smallest complete system in which agents generate real experiments, measure outcomes, revise themselves, and use accepted revisions in the next generation.

**Architecture:** A fixed local price/volume evaluator, one restricted existing Codex worker, and one durable campaign journal. The human defines baselines and the experiment contract. Agent-authored instructions/research notes evolve; model weights, data, evaluation and budgets stay fixed.

**Stack:** Existing Python/pandas/numpy, pure backtest fills, pytest/Ruff, SQLite and installed Codex CLI. No new services, provider SDKs, datasets or memory framework.

**Spec:** [price-volume-m1-spec.md](./price-volume-m1-spec.md). This plan replaces the earlier benchmark-heavy draft. The standalone twelve-case suite is removed from M1.

## The critical path

```text
1 trustworthy P0 evaluator -> 2 one real agent experiment
     -> 3 agent self-revision actually drives next generation
     -> 4 equal-budget comparison and final audit
     -> 5 real bounded campaign and go/no-go decision
```

Do not expand one component before this vertical slice works. Each milestone ends with a reviewable output and relevant tests. Real calls begin only after deterministic checks and execution authorization; all live preflights count in the campaign budget.

## Fixed scope and files

- Reuse saved OHLCV/membership/identity metadata; no new market downloads or fundamental signals. No broker actions.
- P0: 20-session breakout, 1.5x volume, 10-session exit, SPY200 regime, return63 rank, next-open fills, five positions, 20% sizing, $100k cash, base/stress costs exactly as specified.
- Agents choose exactly one legal strategy change or revise their instruction/research_notes; humans do neither for the real campaign.
- Same source/data/model/settings and external evaluation packets for every version. Three generations, planned27 calls/hard30 dispatch intents; no retries to manufacture a result.
- Keep existing CANSLIM/V5 execution paths untouched. No custom diagnostic benchmark, retrieval modes, optimizer framework, scheduling or live integration in M1.

| File | Purpose |
|---|---|
| Create `core/price_volume_research.py` | Existing-data adapter, fixed strategy, causal evaluator and utility. |
| Create `core/price_volume_agents.py` | Structured worker, revisions, campaign events and loop. |
| Create `price_volume_research.py` | Small inspect/run/resume/report CLI. |
| Create `config/price_volume_agent_baseline.json` | Exact competent A0 instruction/empty notes from spec. |
| Create `tests/test_price_volume_research.py` | Data, causality, accounting and utility checks. |
| Create `tests/test_price_volume_agents.py` | Worker, recursion, comparison, recovery and CLI checks. |
| Modify `tests/conftest.py` | Isolated synthetic-data/scripted-worker fixtures; retain legacy fixtures. |
| Create `docs/price-volume-research.md` | Run instructions, measured results and limitations. |

Reuse `core.backtest_fills.FrictionScenario/apply_friction`; do not import the coupled CANSLIM simulator/settings or fundamental validator. One append-only SQLite table, not a repository-wide migration or observability platform.

## Milestone 1: Establish a trustworthy fixed laboratory

**Files:** research module/test and fixtures. **Output:** P0 receipts and deterministic candidate comparisons, with no model call.

Interfaces:

```python
@dataclass(frozen=True)
class PolicySpec:
    breakout_sessions: int = 20
    volume_multiplier: float = 1.5
    exit_sessions: int = 10

def load_existing_data(data_root: Path) -> dict[str, object]: ...
def evaluate_policy(data: dict[str, object], policy: PolicySpec, *,
                    start: date, end: date) -> dict[str, object]: ...
def research_utility(reference: dict[str, object], candidate: dict[str, object]) -> dict[str, object]: ...
```

- [ ] Pin a normal isolated checkout at locally available `663a872facf170a7337b515f9c47fc5362bf5194`; inspect applicable instructions and `docs/development-checks.md`. Prefer managed worktree creation. Do not reset another checkout or “repair” the anomalous status view observed during investigation. Verify clean ordinary Git status before editing.
- [ ] Preflight existing `.agent-venv/Scripts/python.exe` for pandas/numpy/pytest/Ruff; record actual runtime/source versions. Read the actual pure-fill primitive/tests at that revision. No runtime installation or market query is assumed.
- [ ] Add failing tests for read-only price/membership/metadata loading, exact input hashing, duplicates/invalid OHLCV, zero-volume handling, identity boundaries and no fundamental/network access. Use a small synthetic price fixture and a separate 2020–2025 campaign fixture. Implement only this adapter, then run tests green.
- [ ] Add failing tests for prior-window signals, as-of membership, 200-session eligibility, ranking, next-open timing and future-prefix invariance. Implement the spec's fixed strategy, then run green.
- [ ] Test cash/fills/costs and final marking. A no-friction $20k entry at120 and full exit at90 loses $5k; a qty100/price100 base-friction roundtrip buys for$10,010 and sells for$9,990. Enforce no negative cash, exit-before-entry, no same-open re-entry, held missing data=incomplete/null full metrics, and no invented identity-event proceeds. Match exact spec metric formulas.
- [ ] Test the primary utility: P0 CAGR=(.05,.03), MDD=(.20,.21); candidate CAGR=(.08,.055), MDD=(.19,.21), >=1 closed trade =>utility .025. Worse drawdown/zero activity yields0; incomplete yields non-comparable. Always average exactly two proposals. Implement and run scoped research/fill tests; commit intentional files.

Before any real model request, run P0 on all prescribed panels/full window. Preserve a blocker if existing data cannot support them; do not add data, shorten dates or exclude losing holdings to make it pass.

## Milestone 2: Complete one agent experiment end to end

**Files:** agents module/test, A0 config. **Output:** one structured proposal, trusted evaluator receipt and attributable model usage.

```python
def invoke_codex(agent: dict[str, object], request: dict[str, object], *,
                 runtime: dict[str, object], worker_dir: Path) -> dict[str, object]: ...
def validate_strategy_proposal(value: object, *, context: dict[str, object]) -> PolicySpec: ...
```

- [ ] Freeze exact A0 text/empty notes and source/data/model/config hashes before scores. No deliberate weak baseline or edits after observing failures.
- [ ] Test structured proposals change one permitted field, bind the correct parent/context/evidence, and cannot change risk/costs/evaluator or introduce code/paths. Validate schema/size/finiteness. The worker predicts; trusted evaluate_policy measures.
- [ ] Implement the installed CLI adapter described in the spec: argv/stdin, `shell=False`, saved auth, pinned model/effort, fresh ephemeral read-only external worker root, schema JSON and usage events, tools disabled. Preserve managed requirements; fail visibly if restriction/auth/config preflight cannot work.
- [ ] Use a scripted fake process to test valid output, malformed-but-metered output, timeout, unknown usage and unexpected tool events. Retain diagnostics; no automatic retries. Assert actual calls stay within180 seconds/16KiB request/8KiB response and kill only the owned process tree. Run green and commit.

The first real A0 development request is also inference preflight and uses its first prescribed call slot, not an extra uncounted smoke test.

## Milestone 3: Close the recursive loop

**Files:** agents module/test. **Output:** accepted self-revisions actually govern subsequent research and self-revision.

```python
def validate_agent_revision(value: object, *, parent: dict[str, object],
                            evidence_ids: frozenset[str]) -> dict[str, object]: ...
def run_campaign(campaign_dir: Path, *, worker: Callable[..., dict[str, object]]) -> dict[str, object]: ...
```

- [ ] Define one campaign-local append-only SQLite `events(sequence INTEGER PRIMARY KEY, event_type TEXT NOT NULL, payload_json TEXT NOT NULL)` table, schema version1. Campaign-start event freezes all identities/P0/A0/periods/runtime/budget. Other events record dispatch, output/usage, policy receipt, proposed agent, accept/retain and phase completion. State/lineage is replayed from events; acceptance is one atomic event. No separate memory/retrieval service.
- [ ] Hold one output-local OS file lock across execution. Durably commit dispatch_intent before Popen, counting allowance there. Test crashes before intent, after intent/before observed launch, after response/before settlement, and during acceptance. Reserved-without-intent is undispatched; unsettled intent is uncertain and blocks further inference without redispatch. Reuse committed outputs on resume.
- [ ] Test a scripted A1 acceptance changes the exact instruction/notes in the next self-revision and research request; A2 acceptance then usesA2. Invalid/no-op/rejected revisions retain the incumbent. Use fixed evaluator receipts at a test-only monkeypatch boundary for state-transition tests; worker text never provides scores. Real synthetic evaluation is tested separately.
- [ ] Test incumbent development receipts reach self-revision; only selection verdicts are visible there; audit outcomes are absent. Fixed external evaluation packets do not grow with later agent versions. Notes evolve only from cited development evidence; no benchmark/retrieval project is needed.
- [ ] Implement three cycles with actual agent-generated revision artifacts. Record every acceptance/retention, next-agent hash and skipped undispatched slots. Run recursion/replay tests green; commit.

## Milestone 4: Make the improvement claim testable

**Files:** agents module/test, CLI and usage doc. **Output:** automated baseline-versus-final campaign and a compact auditable report.

```python
def campaign_report(campaign_dir: Path) -> dict[str, object]: ...
def main(argv: list[str] | None = None) -> int: ...
```

- [ ] Implement the exact27-call protocol: A0 development/selection2each; three revisions plus candidate development/selection2each; A0/final audit2each; two sequential full-period experiments per arm. Policy proposals come from real worker outputs. No default human-authored strategy sweep.
- [ ] Test acceptance at >=.0001 selection ResearchScore gain, complete/comparable proposals, zero critical validity violations and <=1.25x selection input+output tokens. Two proposal denominator, duplicate/invalid/no-op outcomes and no forced acceptance remain explicit. A0 selection or P0 incompleteness blocks comparison; null never becomeszero. Runtime/unknown usage/dispatch blocks further inference. Audit incompleteness is inconclusive; final=A0 means repeated-A0 variation.
- [ ] Test audit remains withheld until final freeze. Test equal-budget sequential transfer with branch-local measured first-result feedback, legal parents and all proposals reported. Transfer dates overlap earlier panels and cannot be marketed as a new holdout.
- [ ] Expose inspect/run/resume/report. A new run directory is required; protect source/input and legacy runtime paths. Bind fixed2021–2025 campaign dates and resolved read-only input root; resume revalidates identity. Keep the interface small; no settings UI, service scheduler or config DSL.
- [ ] Run an end-to-end scripted-worker campaign using the real synthetic evaluator, then resume/report without redispatch. It may reject every revision; acceptance paths are already tested separately. Clearly mark scripted outputs as test evidence. Export report.json plus a short Markdown summary and retain raw event/request/response evidence; add CSV only when actually needed.
- [ ] Document exact baselines, mutable agent surface, score/guardrails, usage, hash lineage and limits. Run tests/lint/compile; commit.

Example commands from the isolated implementation checkout:

```powershell
& $taskPython price_volume_research.py inspect --data-root $taskDataRoot
& $taskPython price_volume_research.py run --data-root $taskDataRoot --output $taskCampaign
& $taskPython price_volume_research.py resume --output $taskCampaign
& $taskPython price_volume_research.py report --output $taskCampaign
```

## Milestone 5: Run the bounded proof and make the next decision

- [ ] Run focused research/agent/CLI and existing pure-fill regressions, Ruff and compilation. Follow repository Python3.11/3.13 requirements; state unavailable checks honestly. No such implementation checks have run during planning.
- [ ] After execution authorization, run the frozen real campaign with existing saved data and existing Codex access. No manual prompt repair or changed gate after results. Record actual accepted-agent hashes, all policy receipts and model usage; preserve external blockers honestly.
- [ ] Independently review the integrated loop for causal metrics, actual recursive state use, fixed controls, hidden audit and duplicate dispatch. Fix introduced defects, not unrelated legacy systems.
- [ ] Report: did the loop operate; did a distinct final agent beat A0 on held-back research utility; what did optimization cost; did sequential research improve strategy results; what remains unproven? If no improvement, say so. If promising, propose the next small milestone using the existing market feed for forward shadow evidence. No trading promotion or deployment is implied.

Verification commands (plus the pure-fill test path verified in Milestone1):

```powershell
& $taskPython -m pytest tests/test_price_volume_research.py tests/test_price_volume_agents.py -q --no-cov -o addopts=
& $taskPython -m ruff check core/price_volume_research.py core/price_volume_agents.py price_volume_research.py tests/test_price_volume_research.py tests/test_price_volume_agents.py tests/conftest.py
& $taskPython -m py_compile core/price_volume_research.py core/price_volume_agents.py price_volume_research.py
```

## Design review

The gstack engineering review challenged goal fidelity, real recursion, weak primary metrics, unequal information, audit leakage and launch/crash gaps. The resulting design uses actual research outcomes, fixed controls and a durable dispatch fence. The final simplification removes the standalone diagnostic benchmark, retrieval modes and multi-table storage. The independent reviewer rechecked this simplified design and found no consequential gaps; no further scope expansion is needed. Document consistency checks passed. This is design review, not working-software evidence. Existing-data completeness, a clean isolated checkout and restricted authenticated inference remain execution preflights.

## Approved dataset input amendment — complete-bar subset (2026-12-18)

This amendment changes only M1's dataset input and the scope label on its results. All evaluator behavior, recursive-loop behavior, A0/P0 controls, model settings, dates, costs, scoring, and dispatch limits remain as specified above.

- The original read-only source remains `C:/Projects/trading_bot/RS-momentum-EMA-trading-bot/.artifacts/data/development-sp500-v2`; its input file hashes are preserved in the derived build receipt.
- The authoritative derived input is `C:/Users/llong/Documents/Codex/2026-12-18/kickoff-unblock-m1-with-a-complete/outputs/complete-bar-sp500-2020-2025-v2/`, SQLite bundle SHA-256 `8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d`; manifest SHA-256 `0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc`.
- Freeze the original SPY calendar from 2020-01-02 through 2025-12-31 (1,508 sessions including warmup). A tradable ticker is retained only with exactly one finite and structurally valid bar on every session, using the evaluator's existing validity helper. Zero volume is valid. Preserve SPY, QQQ, and IWM only as references and require each to cover all sessions. This one-time availability filter retained 529 tradable tickers and excluded 77; every exclusion's first date/reason is in the manifest and ticker decisions CSV. Do not use returns or P0 outcomes for selection and do not add exclusions to pass preflight.
- P0 ran on development, selection, audit, and full period under base and stress costs; all eight receipts are complete. Evidence is separate at `outputs/p0-complete-bar-preflight-v2/p0_receipts.json` (SHA-256 `3a0fea3db8b7fdf0fb19305dfc48f6ae7b74f7fa35f2389f437c8f05b106274b`). It is bound to M1 checkout revision `617f7a221f4e647ff943baa14606df186c4f869b` and exact source hashes in that receipt.
- Results are for a retrospectively filtered universe because selection used coverage through the full 2025 period. Keep audit outcomes out of agent revision. The original blocked campaign and its zero-dispatch receipts/journal remain unchanged.
- Before any model request, the manager and designated reviewer must approve the revised input and integrated M1 snapshot using `outputs/m1-complete-bar-approval-handoff.md`. No approval for inference is claimed here. The prior review finding applied to an earlier snapshot; the current revision needs its own verdict.

Derived bundle key hashes: provenance `3bdb14b3ec1ff74ca9ef5ad50788f2a4ef4243a30460963be9eea264f167905e`; identity map `74549a183868eb15c927933d89d7c50c04b2eb4df6f5f5ee707e1cadbe8a6d35`; exported prices `54e3cf11de1689a669ff20520e098f84aee4bef99f2c363ce4d51d3846dc4f98`; builder `b0ebdbad5a03e9378046806a51d7f81f724e141151ec5c7f9343c58937192287`.
