# Offline research replay and paper-trace prototype (#198)

The dashboard displays one **synthetic** price-and-volume shadow trial. It is not a
paper account, an execution engine, a live dashboard or evidence of returns. It does
not collect market data, call a model, send an order or change the #189 study.

## Run the dashboard offline

Start in a trusted source checkout with the [prepared Python environment](../README.md#setup-and-offline-checks).
The generator uses the project's test data and the pinned evaluator code. It writes a
new synthetic journal; the renderer accepts a trusted, frozen copy only. Keep the
journal and rendered output outside Git.

```sh
work="$(mktemp -d)"
.venv/bin/python -m scripts.research_replay.generate "$work/fixture"
.venv/bin/python -m scripts.research_replay.render "$work/fixture/events.sqlite3" "$work/dashboard"
.venv/bin/python -m pytest -q --no-cov tests/test_research_replay.py tests/test_paper_trace.py
```

Open the generated `dashboard/rsi-bot-replay.html` in a browser. It has no scripts,
server, external assets, browser API calls or refresh. The accompanying `view.json`
is the canonical data projection. The fixed display clock is not the market close,
capture time or valuation time. No report should be used for a live or active
journal: the renderer refuses SQLite sidecars, reads immutably, and limits the
prototype to 10 MiB and 4,096 events. Duplicate JSON keys, nonfinite constants,
and malformed rows are rejected. It withholds outcomes
when manual registration does not reconstruct, session or intake timestamps are not
in order, or a gap comes after the session was captured. Before displaying outcomes,
it reruns the six frozen simulations in memory using the pinned evaluator and its
base/stress costs, in exact recorded arm/scenario order. Every recorded result,
including fills, accounting, diagnostics,
and settled feedback, must match the reconstructed evidence. This reads only the
synthetic input, makes no external calls, and does not write or re-settle the source journal.
The display supports only a maximum-drawdown decrease hypothesis. The digests check
consistency, not authenticity of an arbitrary SQLite file.

The reviewed ZIP had SHA-256
`28fc5daf11fe5e29a11add3a85b2ae8bd0031f36876a0210a68cb65afe303263`.
Its frozen demo used the evaluator at revision
[`1c2d51e`](https://github.com/LangkunLong/RSI-Bot/tree/1c2d51e9e31dfa25654bcba2f4b09390b65c69ad),
tree `86ec98986189967a5ff9ea4d1c6ec1079915098e`. The renderer also pins the
digest of the exact source-file hash map. The ZIP's journal digest was
`369c38dc20d097ac60714dc3fc468b84be5ecf9fd92bfc16151765658299d891`;
generated SQLite bytes can differ between SQLite versions. The tests assert the
receipt bindings, unchanged journal bytes and rows, and semantic golden results.
No binary or generated dashboard is checked in.

In the fixture, 20 sessions produce six evaluator receipts and settled feedback;
no follow-up ran. The candidate's drawdown improvement over P0 is 0 percentage
points in both cost scenarios, below the 1 percentage point threshold. Only the
P0/base receipt supplies the simulated ledger: $100,000.00 initial equity,
$99,960.04 ending equity, two fills, one closed trade. The comparison arms
are not accounts, and the ledger does not invent individual entry rationales.

## Paper trace contract, synthetic only

`scripts.research_replay.paper_trace` validates one local JSON bundle containing
a `decision`, an `order` (or null) and a `fills` list. A synthetic example is
constructed in [the acceptance tests](../tests/test_paper_trace.py). To inspect a
private synthetic bundle, run:

```sh
.venv/bin/python -m scripts.research_replay.paper_trace /absolute/path/to/synthetic.json
```

1. The decision names the frozen strategy and as-of input digests, decision time,
   symbol, signal, quantity and optional previous feedback digest. A hold emits no intent.
2. The same decision produces the same client order ID after a restart. There is no
   submission, state store or execution guarantee.
3. An order must match that intent, and unique fill IDs must reconcile to the same
   order, exact quantity, average price and last fill time. Identical fill redelivery
   is counted once; contradictory duplicates fail. Validation requires canonical
   decimal strings and UTC timestamps in this synthetic format.
4. Only fully filled orders produce a feedback digest and signed share delta.
   Pending/partial orders do not yield feedback; a share delta is not an account
   position or P&L. The caller supplies the prior feedback digest to check the next
   decision's linkage. The code does not select or run that next decision.

The current contract refuses authentic broker input and labels every output
`synthetic` with `broker_verified: false`. A future, separately authorized paper
integration must obtain attributable receipts from the official paper connection,
bind the broker order to a previously persisted bot intent, normalize broker
decimal and timestamp formats, reconcile exposure and demonstrate that a subsequent
decision consumed the correct feedback. Keep credentials, broker/account IDs and
authentic receipts private and outside Git. A manually placed paper trade can
verify connectivity, not that the bot converted its own strategy signal into a trade.
