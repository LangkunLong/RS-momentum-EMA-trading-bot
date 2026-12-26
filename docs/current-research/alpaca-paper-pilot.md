# One-shot Alpaca PAPER pilot (offline projection + supervised handoff)

The pilot closes an operational loop: a finalized price/volume observation produces a frozen entry idea, an independently approved one-share **paper** order may fill, matching broker evidence produces feedback, and a fresh decision uses that feedback and the reconciled holding. It does **not** execute trades, run autonomously, adapt strategy parameters, establish returns or validate the separate prospective research study. No keys, broker SDK, requests or order placement are part of the module or its tests.

## 1. Freeze a plan and collect the input

From the trusted checkout, activate the project environment. Store input and output in a private directory outside Git. Use the same exact checkout for the entire pilot.

```sh
umask 077
python -m core.price_volume_paper_pilot spec
python -m core.price_volume_paper_pilot project < "$PRIVATE/pilot.json"
```

A journal is JSON with just `plan` and the ordered `events` array. The operator preserves the original private event inputs and projected `journal_sha256` after each append. The program only reads stdin and reports to stdout; it neither persists files nor authenticates them. Compare the previously recorded digest against an unchanged prefix on restart. Do not reconstruct missing events, overwrite a reservation or fork the plan to get another order.

Plan fields:

- `pilot_id`: unique, immutable private identifier. Keep it across fresh snapshots and restarts; the broker client ID is stable for this pilot, while each changed preview requires a different exact approval. `evidence_mode`: `alpaca-paper-caller-attested` for actual connector results or `synthetic` for fabricated tests. Never relabel fixtures as connector results.
- `account_ref`: consistent, private, non-secret alias for the single independently verified **paper** account. The caller must establish account identity and the paper environment from the authenticated connector context; this module cannot.
- `cohort`: 1–5 sorted, distinct, owner-approved, tradable U.S. equity symbols in this account. SPY is a reference; SPY, QQQ and IWM are not tradable in this pilot. No options, crypto, notional or fractional orders.
- `max_limit_usd`: explicit owner-approved USD ceiling in cents, never more than $500.00. `strategy_sha256` and `source_sha256`: exact values from `spec`.

Use the authenticated Alpaca **Paper Trading** connector only in a separately authorized operation. Read the official trading calendar and capture the most recent 220 *consecutive exchange sessions* plus their immediate successor. The next eligible session might be after a holiday/weekend; never generate the dates from weekdays alone. Retain the raw calendar and explicitly translate its local `open` and `close` to zoned ISO timestamps. Read stock bars for all symbols plus SPY with explicit `timeframe=1Day`, `feed=iex`, `adjustment=split`, `currency=USD`. Verify completeness against the official calendar before passing the 220 requested rows for every symbol; the offline projection has no independent exchange-calendar oracle. Capture no sooner than 30 minutes after the last close, strictly before the next regular session opens. A current incomplete session cannot be used. Keep the split-adjusted daily native `t,o,h,l,c,v` fields; the exchange-local bar timestamp must be midnight.

In the native connector, read calendar rows from `data.result`. Use each row's `date`, regular `open` and `close`
(local New York times, e.g. 09:30 and 16:00), not extended `session_open`/`session_close` or `settlement_date`.
Read daily bars from `data.bars` with deterministic, bounded **single-symbol** requests and an explicit limit
large enough for all sessions in each request. The stock bars connector exposes `data.next_page_token` in responses
but accepts no `page_token` input. If a request returns a token or a truncated response, reject it and repeat with
disjoint, smaller calendar-date partitions; accept only if every partition is complete with a null token and the joined
rows match the expected sessions without gaps or duplicates. Ignore wrapper annotations as data. Native `n` and `vw`
may be present and are not used. Preserve each native `t` (for example,
05:00 UTC in New York winter), checking it maps to local midnight. A missing row, absent pagination evidence or
truncated response is not a complete capture.

Each `decision` event needs `kind`, `decided_at`, `market` and `account`:

- `market`: `source` exactly from `spec`, the plan's `evidence_mode`, `captured_at`, ordered `sessions` (items with `date`, `open`, `close`; 220 lookbacks plus one next session), and `bars` (symbol to list of the 220 native daily bars).
- `account`: `evidence_mode`, `account_ref`, `observed_at`, all native long US-equity positions (at least `symbol`, `qty`, `side`, `asset_class` and `asset_id`) as `positions`, and complete `open_order_ids` (use the connector's open order list; only an actual empty list passes). The account snapshot is taken after market capture and within 60 seconds of decision. Fail closed if the connector omits/truncates a required response or the account is shared with another trading process.

The trusted P0 kernel ranks unheld symbols by 63-session return (alphabetical on ties) after requiring a strict close breakout above the prior 20 highs and volume at least 1.5 times the prior 20-session mean. SPY must close strictly above its inclusive 200-session SMA. P0's 10-session exit setting is frozen for source identity; **the pilot has no exit operation**. No breakout, an off regime, or no unheld name means hold. It does not pick another symbol to create a fill. The one selected entry preview has a buy limit at the lower of its signal close or owner cap, rounded down to cents (no sub-dollar limit). The simulator's friction, exit mechanics, and estimated backtest fills are not used as broker facts.

## 2. Owner approval and one manual attempt, separately

A preview is neither an approval nor a broker order. Show the owner the plan/cohort, verified **paper** account, symbol, exactly one whole share, exact dollar limit and maximum exposure, `day`, no extended hours, session, explicit expiry and `intent_sha256`. Obtain and preserve an explicit owner reply approving that exact preview, strategy/cohort and risk cap before any order call. The position can remain open indefinitely; the pilot does not manage or close it. No signal, no exact approval, missing capability, or stale evidence means no order.

An expired preview that was never approved or reserved may be explicitly retired without resetting the pilot. Append
`retire_expired_preview` with `kind`, the expired `intent_sha256`, and actual supervisor as-of `checked_at` at or after
the printed expiry. A later decision must be at or after that observation and use a later finalized session. Any new
preview keeps the same deterministic pilot client ID, but needs its own exact approval. Do not use retirement after
any approval or reservation or to resolve a broker order.

An `approval` event contains `kind`, `approved_at`, the exact preview `expires_at`, `intent_sha256`, and a private `owner_approval_ref` for the actual authenticated reply. The offline checker validates the exact hash/expiry, not the authenticity of this reference.

The program never invokes tools. A separately authorized, supervised caller must first confirm the regular market is open in the expected trading session, obtain a fresh unchanged account snapshot (no open orders), and look up the exact deterministic `client_order_id` using the native client-ID lookup. A definite native order-not-found is required; timeout, outage, auth errors, truncation or ambiguous response are **not** not-found. Persist a `reserve_attempt` event with `kind`, `reserved_at`, `intent_sha256`, that fresh `account`, and `client_lookup` with `client_order_id`, `result: "not_found"`, and `observed_at`. Reserve once before any external write. The reservation window runs from regular open to one minute before regular close or early close, as printed in the preview. An externally supervised caller should use the reservation immediately, never later than two minutes afterward or the preview expiry, whichever comes first. Stop if the live account or session differs.

Only the external caller may make at most one native stock-order request with the exact printed `order` fields after checking approval and the reservation synchronously. Do not change symbol, quantity, price, ID or order type; do not enter outside regular trading hours. Do not add an order executor, schedule, unattended retry or alternate transport. The projector returns `reserved_reconcile_only` on all replays: a lost response or crash after reservation must first be reconciled by the same client ID and, if known, broker order ID. Never make a second submission, mint a replacement ID, or manually clear the reservation. A definite miss after a lost response is still not evidence of a fill or permission to retry; leave it unresolved. Any cancellation or mitigation needs a separate operator decision.

## 3. Reconcile native FILL evidence, then make a fresh decision

Read back the same order by the original client ID **and** by the returned broker ID; they must agree on the approved order and final native data. Fetch an after-fill complete account snapshot with no open orders, then query all native FILL activity for the covered interval. A `receipt` event needs `kind`, `intent_sha256`, the after-fill `account`, `order_by_client_id`, `order_by_id`, and `fill_query`:

| Evidence | Minimum observed native fields or required request record |
| --- | --- |
| Both native orders | `id`, `client_order_id`, `status`, `symbol`, `asset_id`, `asset_class`, `side`, `qty`, `type`, `time_in_force`, `limit_price`, `extended_hours`, `filled_qty`, `filled_avg_price`, `created_at`, `submitted_at`, `filled_at`, `updated_at`, `replaces`, `replaced_by`, `replaced_at`, `canceled_at`, `expired_at`, `failed_at`, `order_class`. Do not invent omitted null terminal fields. Optional execution-shaping fields must be absent/null on a plain limit;
routing, advanced instructions, stop or trail terms, and native order group IDs or roles are rejected.
When a native readback supplies `expires_at`, its full-precision timestamp must not precede the fill;
both independent readbacks must agree if both supply it. Broker timestamps support up to 9 fractional digits without truncation. |
| FILL query | `activity_type: "FILL"`, `direction: "asc"`, `after` one second before regular open, `until` exactly the after-account observation time, `page_size` (1–100), `pages`. Each page has request `page_token` and returned `rows`. First token is null (native request omits it); follow with the last returned activity ID, even after a short page, to an observed empty terminal response. No query-window/filter changes between pages. |
| Native FILL row | `activity_type`, `id`, `order_id`, `symbol`, `side`, `type`, `transaction_time`, `qty`, `price`, `cum_qty`, `leaves_qty`. Preserve exact native amounts and timestamps. |
| Positions/orders | Complete contemporaneous before- and after-order snapshots. Only the target holding may change, from absent to a native long US-equity position of exactly +1 share with the same asset ID as both order readbacks. No FILL for another order in the target symbol within the queried window. |

Every FILL row in the complete query must be structurally valid before filtering by order or symbol.
Noncanonical or missing identifiers or symbols, invalid side/quantity/price/status or inconsistent timestamps make the entire
receipt unverifiable. A valid different-symbol activity can be ignored for target-fill accounting, subject to unchanged
other positions; any other order's FILL in the target symbol is rejected.

A filled status alone is insufficient. An exact duplicate FILL row is counted once; conflicting duplicate IDs or receipts are rejected. Fully filled upon settlement with one or several executions is permitted only if the cumulative quantity and leaves fields reconcile exactly to one share, both native order views agree with no conflicting cancellation, expiry, failure or replacement facts, fills were in-session and at/below the approved limit, the weighted price agrees with the broker aggregate to at least four decimal places (nearest rounding), and before/after holdings reconcile. Unknown, pending, partial, canceled, replaced, missing or mismatched results never produce full feedback. Omitted fields, inaccessible pages, unavailable authenticated account identity, and unclear timestamps are blockers, not values to infer. Verify the connector exposes the required native fields and terminal-page behavior in a supervised run; the offline tests do not establish that it does. Do not use a different broker/endpoint merely to obtain a missing field.

Once a receipt passes, append a new `decision` on a later finalized market session with a new complete account snapshot matching the reconciled holdings.
Across the entire intersection of each prior and current calendar range, both the complete set of session dates
and all regular opening and closing times must match, including any early close. Natural roll-off and future sessions
outside the previously observed ranges are allowed;
prices can legitimately restate under the fixed split-adjusted source. The same P0 kernel now excludes the filled symbol, and the decision binds the previous feedback digest. Even if another candidate appears, this one-shot pilot cannot create a second actionable intent. The report is operational evidence only; it establishes no return, learning advantage, robustness, strategy promotion or readiness for unattended use.

## Show the pilot in the existing replay dashboard

The [research replay](../research-replay.md) stays synthetic. Add the private pilot journal as a separate card in the same
offline HTML:

```sh
python -m scripts.research_replay.generate "$PRIVATE/fixture"
python -m scripts.research_replay.render "$PRIVATE/fixture/events.sqlite3" "$PRIVATE/dashboard" --paper-pilot "$PRIVATE/pilot.json"
```

Reuse a previously generated read-only fixture if available. Use a fresh private output directory each time and open its
`rsi-bot-replay.html` locally. The optional card revalidates the raw journal on each render, accepts at most 8 MiB, and
withholds fill and feedback on incomplete or invalid evidence. A reserved attempt alone is not broker status.
The card never prints account, order, asset or FILL IDs, exact approval references, or raw holdings; `view.json` stays
synthetic-only. The dashboard cannot place an order or authenticate a connector result. Keep the rendered HTML private
as it can display the selected symbol and price.

## Offline verification and current status

```sh
python -m pytest -q --no-cov tests/test_price_volume_paper_pilot.py
python -m scripts.verify
```

Fixtures use made-up AAA/BBB data, a synthetic calendar, and fictional order/FILL IDs. The full path is exercised with no broker calls. A real paper fill and fresh subsequent decision are **not** established by this work. The future operator must verify authenticated input and receipt availability, obtain the exact owner approval and risk cap, and only then run the supervised connector procedure if a genuine eligible signal exists.
