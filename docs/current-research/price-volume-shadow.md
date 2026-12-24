# Bounded forward shadow trial

This workflow timestamps one prediction before its first market session, captures each finalized daily observation, and simulates the frozen incumbent, one proposed change and one seeded legal-neighbor control. The existing M1 evaluator runs base and stressed costs. A0 can use deterministic diagnostics linked to the preceding trial's receipts to propose the next experiment. The shadow workflow uses read-only market data and simulated fills. [Parent roadmap #174](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/174)

## Entry rules

Set `"alternative_entry": true` in the trial plan to offer the [#182 close-over-EMA crossover](alternative-entry-182.md) alongside the default breakout and its existing parameter edits. The model can change exactly one field on frozen P0. Both rules use the same volume confirmation, regime, ranking, exits, next-open fills and M1 costs. The EMA span and volume lookback both use `breakout_sessions`. The seeded control draws from the trial's allowed one-field neighbors after excluding the candidate. Omitting the flag retains the breakout proposal contract and its seeded draw. Existing journals resume on their original pinned source.

## Operating path

An approved Alpaca trial uses the exchange calendar and split-adjusted IEX daily bars for SPY and a fixed cohort of up to 20 equities. It captures 220 complete warmup sessions and freezes the next 20 sessions. The earliest capture is 30 minutes after the calendar close, including early closes. Every captured session is written to the journal with its intake time and lag after close.

For an A0 trial, the plan needs an integer `search_seed`. Preparation seals the warmup bars, fixed cohort, prospective dates, and exact A0 request in a new journal. The model step requires a separately approved OpenRouter model, route, and budget. The proposal uses M1's validated hypothesis schema and must return before the first session opens. Collection and simulation start only after the proposal is registered.

```sh
python price_volume_shadow.py prepare-alpaca --plan "$plan" --symbols SYMBOL1 SYMBOL2 --output "$trial"
python price_volume_shadow.py request --output "$trial"
python price_volume_shadow.py propose --approval "$approval" --output "$trial"
python price_volume_shadow.py collect-alpaca --output "$trial" --settle
python price_volume_shadow.py report --output "$trial"
```

Call `collect-alpaca` after each session's finalization delay. The optional `--settle` flag runs the simulation as soon as the window is complete. For a follow-up, pass `--previous "$trial"` and use a new output directory. The prior trial must be settled, end before the new window and use the same cohort and feed. The exact request contains the measured verdict, receipt hashes, candidate-minus-P0 deltas and paired diagnostic details that fit M1's 16 KiB request cap. A0 must cite the supplied feedback ID, acknowledge the measured verdict, and propose a different candidate. Only the supplied preceding trial is used. General research memory (#171) and researcher self-improvement (#172) are separate workstreams.

For saved inputs, `prepare` takes a plan containing `sessions` and a `--warmup` JSON file. Each session declares `date`, `open`, and `close`, with timezone-aware times. The warmup file contains `source`, `captured_at` and `observations`. Each observation contains `date` and `bars`, whose entries contain `ticker`, `open`, `high`, `low`, `close`, and `volume`. `observe` takes one JSON observation with an additional matching `source` field. `settle` runs independently once the entire window has been recorded.

Use `register` for an operator-authored proposal with saved inputs, or `start-alpaca` to register one with market data. Include `change`, `evidence_ids`, and `prediction` in the plan alongside the seed. The first proposal uses evidence ID `warmup` and a JSON null `prior_verdict`. A follow-up uses the preceding feedback ID and measured verdict.

Missing symbols are journaled and the session waits for a complete observation. Later dates cannot skip that gap, and a captured session cannot be replaced. Settlement requires the registered evaluator source. Incomplete comparisons, flagged price discontinuities or insufficient closed trades produce an inconclusive verdict. The first trial's results describe one fixed cohort and window. The capture-time records distinguish timely captures from backfills. Provider split adjustments may revise older bars, so corporate-action and data coverage remain part of the evaluation review.

## Proposed #189 experiment

On December 24, 2026 UTC, the configured Alpaca credentials returned HTTP 200 for the read-only exchange calendar and split-adjusted IEX daily bars for December 23 for AAPL, MSFT, NVDA and SPY. This was an access probe. The 220-session warmup and forward intake are pending approval. The checkout, workspace and #174/#189 references yielded no verifiable settled forward journal. If a custodian supplies one before launch, verify its external checksum, cohort, feed, preregistration, capture times, pinned source and all six receipt links before proposing a matched follow-up. Historical development receipts are ineligible for this trial.

| Control | Proposed setting |
| --- | --- |
| Feed and cohort | `alpaca:iex:split`. Freeze AAPL, MSFT and NVDA as the simulated universe, with SPY as the market regime reference. |
| Warmup | The last 220 complete exchange sessions through December 31, 2026 for the first window, and through February 1, 2027 for the follow-up. |
| First window | January 4–February 1, 2027. Alpaca lists 20 exchange sessions. Prepare after December 31 at 21:30 UTC. Register no later than January 4 at 14:15 UTC, ahead of the 14:30 UTC open. |
| Follow-up window | February 2–March 2, 2027. Alpaca lists 20 exchange sessions. Prepare only after the February 1 capture and settlement. Register no later than February 2 at 14:15 UTC. End this experiment after registering the follow-up. |
| Research and simulation | Frozen A0, P0, `price-volume-entry/v1`, seed 189, immediate predecessor feedback, and the existing shadow M1 `research_utility` and verdict. Base costs are 10 bps per side and stress costs are 25 bps per side. |
| Human-operated cadence | One collection command per exchange session in window 1, at the calendar close plus 30 minutes (21:30 UTC for a regular close). Retry once by close plus 60 minutes if coverage is incomplete or a read fails. Record that visit's capture time and retain any gap events. |
| Work and data cap | Two supervised warmups and two calendar reads, 20 daily reads plus up to 20 same-session retries, six scenario backtests, and two A0 calls. Budget 50 MiB for journals, reports and local checkpoints, excluding the checkout and dependencies. |
| Inference cap | One call per journal with `moonshotai/kimi-k3.1-pro-20261023` via OpenRouter `kt/mxfp4`, medium reasoning. Across both calls reserve 2,101,248 tokens, 180 worker seconds, and **$0.7708672** at the ceilings below. The public endpoints catalog matched the snapshot, controls and ceilings on December 24. |

Pin the implementation commit with `git rev-parse HEAD` and install with `python -m pip install -r requirements-lock.txt`. The journal binds the source file hashes, normalized warmup hash, cohort, calendar, grammar, and exact A0 request. The dispatch record binds A0, route and budget. Record the commit, plan and approval-file hashes, and separately approve the exact budget and route before using `propose`. Confirm the storage restore drill below before any trial collection. Credentials stay in `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` and `OPENROUTER` (or `OPENROUTER_API_KEY`).

From the pinned checkout, create these files after approval. The cap in the approval file applies to one journal. Use it for the two named journals only.

```sh
umask 077
run=/workspace/scratch/issue-189
mkdir -p "$run"
first="$run/2027-01-04"
second="$run/2027-02-02"
plan="$run/trial-plan.json"
approval="$run/approved-openrouter.json"
cat > "$plan" <<'JSON'
{"search_seed":189,"alternative_entry":true}
JSON
cat > "$approval" <<'JSON'
{
  "provider": "openrouter",
  "model": "moonshotai/kimi-k3.1-pro",
  "model_snapshot": "moonshotai/kimi-k3.1-pro-20261023",
  "endpoint": "kt/mxfp4",
  "input_tokens_per_call": 1048576,
  "output_tokens_per_call": 2048,
  "total_tokens": 1050624,
  "input_usd_per_million": "0.35",
  "output_usd_per_million": "9.00",
  "total_usd": "0.3854336",
  "seconds_per_call": 90,
  "total_worker_seconds": 90
}
JSON
git rev-parse HEAD > "$run/source-commit.txt"
(cd "$run" && sha256sum trial-plan.json approved-openrouter.json source-commit.txt > inputs.sha256)
```

Prepare the first window in the stated time range and save the exact request. Review the 20 calendar entries (January 4–8, 11–15, 19–22, 25–29 and February 1), cohort, warmup cutoff and request digest before dispatch. If approval or custody misses the cutoff, confirm a fresh future window.

```sh
python price_volume_shadow.py prepare-alpaca --plan "$plan" --symbols AAPL MSFT NVDA --output "$first"
python price_volume_shadow.py request --output "$first" > "$run/first-request.json"
```

Record the pending dispatch in durable custody, then issue `propose` once. Verify `registered_at` precedes the first open and check the candidate, prediction, control and context digest. Archive that preregistration before observation starts.

```sh
python price_volume_shadow.py propose --approval "$approval" --output "$first" > "$run/first-registration.json"
python price_volume_shadow.py collect-alpaca --output "$first"
python price_volume_shadow.py report --output "$first"
```

Run the collection command once at each scheduled capture. Use `next_session`, `coverage_gaps` and `seconds_after_close` to verify the intended session and timing. After the final capture, check all 20 sessions and their intake lags (30–60 minutes). If a session misses that deadline, preserve the journal and pause the trial as incomplete. The collection command can fetch a late bar, which would be a backfill under this plan.

```sh
python price_volume_shadow.py settle --output "$first" > "$run/first-settlement.json"
python price_volume_shadow.py prepare-alpaca --plan "$plan" --symbols AAPL MSFT NVDA \
  --previous "$first" --output "$second"
python price_volume_shadow.py request --output "$second" > "$run/second-request.json"
```

Review the paired raw receipts and report status, returns, drawdowns, trade counts, friction, signed candidate-minus-P0 deltas and any null or inconclusive results under both costs. The journal holds the `policy_evaluated` receipts, `shadow_feedback` diagnostics, and metered `worker_settled` event. Verify window 2's dates (February 2–5, 8–12, 16–19, 22–26 and March 1–2) and check that its request includes window 1's verdict, deltas, evidence ID and receipt hashes. After archiving the pending dispatch, run:

```sh
python price_volume_shadow.py propose --approval "$approval" --output "$second" > "$run/second-registration.json"
```

The reviewer records which measured result informed the second hypothesis and whether it supports the rationale for the different edit. The evidence ID and prior verdict are mechanically required. The reviewer checks the substantive connection against the underlying receipt, including an inconclusive verdict. Accept either legal entry mechanism, and preserve any invalid or unrelated response. Archive the second preregistration and stop. Any collection or model call beyond this plan requires separate approval.

### Journal custody and restart

The Cloud execution copy lives under `/workspace/scratch/issue-189`. The proposed custody location is the operator's private persistent disk at `${HOME}/research-custody/RS-momentum-EMA-trading-bot/issue-189/`, outside Codex Cloud. Transfer over the operator's authorized private file channel. The workspace and `/workspace/shared` are on the same overlay filesystem. A synthetic SQLite backup and restore passed locally, and access to a separate durable destination is still unverified. Before launch, the designated custodian must transfer a synthetic checkpoint there, verify its checksum and SQLite integrity, and restore it into a fresh working directory on the pinned revision.

With the collector or model command stopped, checkpoint after preparation, before and after dispatch, after every collection attempt and after settlement. Keep timestamped copies and the associated commit, plan, request, approval, reports and checksums. Transfer both a database copy and its checksum, then run `sha256sum -c events.sqlite3.sha256` at the custody destination.

```sh
trial="$first"  # Use "$second" for the follow-up journal.
snapshot="$run/checkpoints/${trial##*/}/$(date -u +%Y%m%dT%H%M%S%NZ)"
mkdir -p "$snapshot"
python - "$trial/events.sqlite3" "$snapshot/events.sqlite3" <<'PY'
import sqlite3
import sys
from pathlib import Path

source, target = map(Path, sys.argv[1:])
with sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True) as original:
    with sqlite3.connect(target) as backup:
        original.backup(backup)
        if backup.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise SystemExit("SQLite checkpoint failed integrity check")
PY
(cd "$snapshot" && sha256sum events.sqlite3 > events.sqlite3.sha256)
```

On restart, use the latest verified copy and pinned source, restore `events.sqlite3` into an empty directory, and run `report` before any write. With a valid registered proposal, resume at the pending session subject to its intake deadline. Repeated observations must match the committed bars. With a full window, rerun `settle`; it reuses validated scenario receipts and rechecks settled evidence.

Keep a separate durable note before each invocation of `propose`, including the trial ID, context digest and UTC time. If the latest snapshot predates a possible dispatch or the journal shows an unsettled intent, pause and reconcile the provider usage before any further dispatch. A verified, metered response can be replayed on the same journal before the opening cutoff. For an ambiguous dispatch, unknown usage, a lost journal, or an expired window, retain the evidence and seek a new decision. This prevents a restore from silently dropping a charged call.

### Run the December 24 trial follow-up from main

The follow-up runner uses the December 24 trial's pinned research source and writes the new checkpoint to the public `issue-189-journal` branch. Use it after all 20 timely sessions have settled and before the January 26 window opens.

```sh
git worktree add --detach ../issue-189-frozen-source 4931c565ed57f81b6ab6466fd0906eaffb34a738
git clone --single-branch --branch issue-189-journal \
  https://github.com/LangkunLong/RS-momentum-EMA-trading-bot.git ../issue-189-journal
python -m scripts.issue_189_followup \
  --source-checkout ../issue-189-frozen-source --journal-checkout ../issue-189-journal
```

The runner verifies the settled receipts and the shared $0.77 cap, pushes a dispatch reservation, and archives the single approved follow-up call. If a reservation already exists, use its journal to review the outcome.

### Offline checks

Install the existing CI test dependencies with `python -m pip install -r requirements-lock.txt '.[gepa]'`.

```sh
python -m pytest -q --no-cov tests/test_price_volume_shadow.py
python -m pytest -q --no-cov -m 'not integration'
```

The synthetic workflow verifies the schema opt-in, seeded EMA control, signal and next-open fill, deterministic reports, all six receipt links, an interrupted settlement restored from SQLite, rejection of altered receipt evidence, one dispatch on ambiguous restart, and a receipt-informed hypothesis for the next nonoverlapping window. The live demonstration begins only after approval.
