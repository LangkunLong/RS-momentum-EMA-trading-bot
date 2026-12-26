"""Render immutable HTML. No scripts, server, external assets or browser APIs."""
from argparse import ArgumentParser
from html import escape
import json
from math import isfinite
from pathlib import Path

from core.price_volume_agents import canonical_json_bytes
from scripts.research_replay.project import ARM_NAMES, snapshot, cent


def h(value):
    return escape(str(value), quote=True)


def code(value):
    return f"<code>{h(value)}</code>" if value else "Unavailable"


def money(n, decimals=2):
    if n is None:
        return "Unavailable"
    if decimals == 2:
        n = cent(n)
    return ("−" if n < 0 else "") + f"${abs(n):,.{decimals}f}"


def pc(n, *, pp=False, signed=False):
    if n is None or not isfinite(n):
        return "Unavailable"
    n *= 100
    lead = "−" if n < 0 else "+" if signed and n > 0 else ""
    return f'{lead}{abs(n):.2f}{" pp" if pp else "%"}'


def fmt_time(value):
    return h(value.replace("T", " ").replace("+00:00", " UTC")) if value else "Unavailable"


def metric(label, content):
    return f'<div class="metric"><dt>{h(label)}</dt><dd>{content}</dd></div>'


def facts(values):
    return '<dl class="facts">' + "".join(f"<dt>{h(k)}</dt><dd>{v}</dd>" for k, v in values.items()) + "</dl>"


def table(label, headers, rows, numeric=(), cls=""):
    if not rows:
        return ""
    th = "".join(f'<th scope="col" class="{"num" if ix in numeric else ""}">{h(c)}</th>'
                 for ix, c in enumerate(headers))
    tr = "".join("<tr>" + f'<th scope="row">{row[0]}</th>' + "".join(
        f'<td class="{"num" if ix in numeric else ""}">{r}</td>' for ix, r in enumerate(row[1:], 1))
        + "</tr>" for row in rows)
    return (f'<div class="table-wrap {cls}" tabindex="0" role="region" aria-label="{h(label)}">'
            f'<table><caption>{h(label)}</caption><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>')


def chart(daily, fills):
    values = [r["equity"] for r in daily]
    lo, hi = min(values), max(values)
    pad = (hi - lo) * 0.15 or max(1, hi * 0.001)
    bottom, top = lo - pad, hi + pad
    x = lambda index: 75 + 392 * index / max(len(values) - 1, 1)
    y = lambda val: 12 + 117 * (top - val) / (top - bottom)
    grid = ""
    for price in [top, (bottom + top) / 2, bottom]:
        yy = y(price)
        grid += (f'<line class="gridline" x1="75" x2="468" y1="{yy:.1f}" y2="{yy:.1f}"/>'
                 f'<text class="axis" x="68" y="{yy + 4:.1f}" text-anchor="end">{money(price, 0)}</text>')
    points = " ".join(f"{x(i):.1f},{y(v):.1f}" for i,v in enumerate(values))
    marks = {(row["date"]): i for i,row in enumerate(daily)}
    dots = "".join(f'<circle class="dot" cx="{x(marks[f["date"]]):.1f}" '
                   f'cy="{y(values[marks[f["date"]]]):.1f}" r="4"><title>'
                   f'{h(f["side"])} on {h(f["date"])}</title></circle>' for f in fills)
    return f'''<figure>
<svg viewBox="0 0 480 157" role="img" aria-labelledby="equity-title equity-desc">
<title id="equity-title">P0 base simulated closing equity</title>
<desc id="equity-desc">The chart spans {h(daily[0]["date"])} through {h(daily[-1]["date"])}.
Daily closing marks ranged from {money(lo)} to {money(hi)}. Markers show fill dates. A table follows.</desc>
{grid}<polyline class="curve" points="{points}"/>{dots}
<text class="axis" x="75" y="153">{h(daily[0]["date"])}</text>
<text class="axis" x="467" y="153" text-anchor="end">{h(daily[-1]["date"])}</text>
</svg><figcaption class="legend">USD · daily close marks · dots show fill dates</figcaption></figure>'''


def status_sections(view):
    settled = view["status"] == "settled"
    coverage = view["coverage"]
    evidence = view["feedback"] if settled else None
    badge = f'<span class="badge{"" if settled else " warn"}">{h(view["status"])}</span>'
    if evidence:
        prediction = evidence["prediction"]
        outcome = evidence["hypothesis_outcome"]
        effects = outcome["signed_effects"]
        if effects:
            effect_summary = " · ".join(f"{k.title()} {pc(v,pp=True,signed=True)}" for k,v in sorted(effects.items()))
            effect_summary = f"<p class='muted'>Measured drawdown improvement vs P0: {effect_summary}.</p>"
        else:
            effect_summary = f"<p class='muted'>Reason: {h(outcome.get('reason','Unavailable').replace('_',' '))}.</p>"
        headline = (f'<p class="punch">{h(prediction["rationale"])}</p>'
                    f'<p>Threshold: reduce maximum drawdown by at least {pc(prediction["minimum_effect"],pp=True)} '
                    f'in both scenarios. Verdict: <strong class="outcome">{h(outcome["verdict"].title())}</strong>.</p>'
                    f'{effect_summary}<small>Source: preregistered operator hypothesis, not a model recommendation. '
                    f'No follow-up ran in this replay.</small>')
    else:
        headline = (f'<p class="punch">Outcome unavailable</p><p>{h(view["reason"])}</p>'
                    '<small>No simulation balances, fills or comparison are displayed for unverified evidence.</small>')
    stamps = facts({"Market session close": fmt_time(coverage["latest_close"]),
                    "Recorded intake": fmt_time(coverage["last_recorded_at"]),
                    "Fixed display clock": fmt_time(view["snapshot_clock"]),
                    "Gap reports": h(coverage["gap_reports"])}) if coverage else '<p>Capture evidence unavailable.</p>'
    progress = f'{coverage["captured"]} of {coverage["expected"]} sessions captured' if coverage else 'Unknown coverage'
    gaps = ('<p class="muted">Unresolved dates: ' + h(", ".join(coverage["unresolved"])) + '</p>'
            if coverage and coverage["unresolved"] else "")
    return f'''<div class="cards"><section class="panel hero-summary" aria-labelledby="hypothesis">
<div class="one-line"><h2 id="hypothesis">Hypothesis check</h2>{badge}</div>{headline}</section>
<section class="panel coverage" aria-labelledby="capture"><div class="one-line">
<h2 id="capture">Capture &amp; timing</h2></div><p class="punch">{h(progress)}</p>{gaps}{stamps}</section></div>'''


def policy_changes(comparison):
    policies = {row["arm"]: row["policy"] for row in comparison if row["scenario"] == "base"}
    p0 = policies["incumbent"]
    labels = {"volume_multiplier": ("Volume multiplier", "×"),
              "breakout_sessions": ("Breakout lookback", " sessions"),
              "exit_sessions": ("Exit lookback", " sessions")}
    rows = []
    for arm in ("candidate", "search"):
        policy = policies[arm]
        for key in sorted(p0.keys() | policy.keys()):
            before, after = p0.get(key), policy.get(key)
            if before != after:
                label, unit = labels.get(key, (key.replace("_", " ").capitalize(), ""))
                rows.append([h(ARM_NAMES[arm]), h(label),
                             h(f"{before}{unit}" if before is not None else "Not set"),
                             h(f"{after}{unit}" if after is not None else "Not set")])
    return table("Recorded policy changes", ("Policy arm", "Setting", "P0 incumbent", "Tested value"), rows)


def results(view):
    acct = view["account"]
    final = acct["last_valuation"]
    ledger = acct["daily_equity"]
    fills = acct["fills"]
    fees = acct["friction_costs"]["commission_usd"]
    costs = acct["friction_costs"]
    bucket = acct["signal_features"]
    comparison_rows = [[h(ARM_NAMES[r["arm"]]), h(r["scenario"].title()), pc(r["total_return"]),
                        pc(r["max_drawdown"]), pc(r["drawdown_delta"],pp=True,signed=True),
                        h(r["closed_trade_count"]), money(r["final_equity"])] for r in view["comparison"]]
    receipt_table = table("All six verified evaluator receipts", ("Policy arm","Scenario","Return","Max drawdown",
                          "Drawdown Δ vs P0","Closed trades","End equity"), comparison_rows, numeric=range(2,7))
    signal_rows = []
    for f_key, label in (("volume_ratio", "Prior-close volume ratio"), ("breakout_margin", "Prior-close breakout margin")):
        feature = bucket["features"].get(f_key)
        if feature:
            for i, entry in enumerate(feature["buckets"]):
                if entry["entries"] > 0:
                    def label_edge(value, feature_key=f_key):
                        return f"{value:g}×" if feature_key == "volume_ratio" else f"{value:.0%}"
                    low = label_edge(feature["edges"][i - 1]) if i > 0 else None
                    top = label_edge(feature["edges"][i]) if i < len(feature["edges"]) else None
                    scope = f"{low} to &lt;{top}" if low and top else f"≥{low}" if low else f"&lt;{top}"
                    signal_rows.append([h(label), scope, h(entry["entries"])])
    evidence_table = table("Matched entry diagnostic buckets", ("Signal","Bucket","Entries"), signal_rows, numeric=(2,))
    fill_rows = [[h(f["ticker"]), h(f["date"]), h(f["side"]), h(f'{f["quantity"]:g}'),
                  money(f["reference_price"],4),money(f["execution_price"],4),money(f["commission_usd"]),
                  money(f["cash_delta"]),h(f["exit_reason"].replace("_"," ") if f["exit_reason"] else "—")]
                  for f in fills]
    fill_details = [[h(f["ticker"]),h(f["date"]),h(f["side"]),money(f["gross_value"]),money(f["spread_cost_usd"]),
                     money(f["market_impact_cost_usd"]),code(f["fill_id"])] for f in fills]
    mark_rows = [[h(r["ticker"]),h(r["entry_date"]),h(f'{r["quantity"]:g}'),money(r["entry_cash_cost"]),
                  money(r["last_mark"],4),money(r["market_value"]),money(r["unrealized_pnl"])] for r in final["positions"]]
    ledger_rows = [[h(r["date"]),money(r["equity"]),money(r["invested_value"]),pc(r["exposure"])] for r in ledger]
    numbers = "".join(metric(k,v) for k,v in {"Closing equity":money(final["equity"]),"Available cash":money(final["cash"]),
                       "Open holdings value":money(acct["invested_value"]),"Realized P&L":money(acct["realized_pnl"]),
                       "Unrealized P&L":money(acct["unrealized_pnl"])}.items())
    details = facts({"Initial equity":money(acct["initial_equity"]),"Max drawdown":pc(acct["max_drawdown"]),
                     "Closed trades":h(acct["closed_trade_count"]),"Commissions (fees)":money(fees),
                     "Spread (embedded)":money(costs["spread_usd"]),
                     "Market impact (embedded)":money(costs["market_impact_usd"])})
    holdings = table("P0/base ending positions", ("Ticker","Entry","Quantity","Entry cost","Last mark","Market value",
                     "Unrealized P&L"), mark_rows, numeric=range(2,7)) or '<p class="muted">No open positions at the final mark.</p>'
    return f'''<div class="cards"><section class="panel" aria-labelledby="comparison"><p class="eyebrow">01 / Research</p>
<h2 id="comparison">What changed vs P0?</h2><p class="muted">The operator preregistered the candidate; the seeded control was generated separately. These are policy settings, not reasons for individual fills.</p>
{policy_changes(view["comparison"])}<p class="muted">Each arm ran on the same frozen sessions.
Base and stress are separate cost assumptions. A positive drawdown delta is worse.</p>{receipt_table}</section>
<section class="panel" aria-labelledby="account"><p class="eyebrow">02 / Simulation</p><h2 id="account">P0/base replay ledger</h2>
<p class="muted">Only {h(acct["receipt_id"])} · valuation date {h(final["date"])} · USD, not an Alpaca balance</p>
<dl class="metrics">{numbers}</dl><div class="separator"></div>{holdings}
<details><summary>Starting equity and simulator costs</summary>{details}</details></section></div>
<div class="lower"><section class="panel chart-panel" aria-labelledby="equity"><h2 id="equity">Closing equity path</h2>
{chart(ledger,fills)}<details><summary>Daily valuation table</summary>{table("Session-end P0/base valuations",("Date","Equity","Invested value","Exposure"),ledger_rows,numeric=(1,2,3))}</details></section>
<section class="panel signal-panel" aria-labelledby="signal"><h2 id="signal">What the entry evidence says</h2>
<div class="tags"><span class="tag">{h(bucket["matched"])} of {h(bucket["executed_entries"])} matched</span>
<span class="tag">Executed entries only</span></div>
<p class="muted">The trusted evaluator's diagnostics match simulated buys to prior-close signals. These buckets are conditional on execution and are not evidence of causation or repeatability.</p>
{evidence_table}</section></div>
<div class="cards"><section class="panel" aria-labelledby="fills"><h2 id="fills">Simulated fills</h2>
{table("P0/base fills only",("Ticker","Session","Side","Qty","Ref. open","Fill price","Fee","Cash movement","Exit reason"),
fill_rows,numeric=range(3,8)) or '<p class="muted">No fills were recorded in this replay.</p>'}
<p class="muted">Exit reasons come from the recorded trades. The receipt does not record an entry rationale for individual fills.</p>
<p class="muted">Cash movement already includes commissions and execution friction. Spread and market impact are embedded in the execution price, not deducted again.</p>
{"<details><summary>Fill IDs and cost breakdown</summary>" + table("P0/base fill provenance",("Ticker","Session","Side","Gross value","Spread","Impact","Fill ID"),fill_details,numeric=(3,4,5))+"</details>" if fill_rows else ""}</section></div>'''


def provenance(view):
    meta = [["Source revision",code(view["source_revision"])],["Source tree",code(view["source_tree"])],
            ["Frozen SQLite SHA-256",code(view["database_sha256"])],
            ["Trial SHA-256",code(view.get("trial_sha256"))],
            ["Journal event count",h(view["journal_events"]) if view["journal_events"] is not None else "Unavailable"],
            ["Registered",fmt_time(view.get("registered_at"))],
            ["Seeded comparator seed",h(view.get("search_seed","Unavailable"))]]
    rows = [[h(r["receipt_id"]),code(r["receipt_sha256"]),code(r["policy_sha256"])] for r in view["comparison"]]
    if view["feedback"]:
        meta += [["Feedback evidence ID",code(view["feedback"]["evidence_id"])],
                 ["Forward observations SHA-256",code(view["feedback"]["observation_sha256"])]]
    return ('<div class="cards"><section class="panel" aria-labelledby="provenance"><h2 id="provenance">Evidence provenance</h2>'
            '<p class="muted">Source: trusted RSI-Bot main, using the project’s historical AAA/SPY synthetic test fixture. '
            'The display verifies one frozen journal; it never writes to or settles the source.</p>'
            '<details><summary>Show trial, source and receipt IDs</summary>'
            + table("Journal and source trace",("Field","Value"),meta,cls="provenance")
            + table("Receipt and policy SHA-256 digests",("Receipt","Receipt digest","Policy digest"),rows,cls="provenance")
            + "</details></section></div>")



def paper_pilot_section(journal):
    """Validate private source inputs and display only allowlisted timeline facts."""
    from core.price_volume_paper_pilot import SYNTHETIC, _unique_pairs, project

    limit = 8 * 1024 * 1024
    try:
        with journal.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("paper pilot journal exceeds render limit")
        view = project(json.loads(raw, object_pairs_hook=_unique_pairs))
    except (OSError, ValueError, OverflowError, RecursionError):
        return """<div class="cards"><section class="panel" aria-labelledby="paper-pilot">
<p class="eyebrow">Paper execution / Read-only</p><h2 id="paper-pilot">Alpaca PAPER pilot</h2>
<p class="badge warn">Pilot input unavailable or rejected</p>
<p>Reconciled fill and feedback withheld. No broker status is established by this dashboard.</p>
</section></div>"""

    status = {
        "awaiting_decision": "No order intent",
        "hold": "Hold. No order intent",
        "awaiting_exact_owner_approval": "Preview only. No approval or order evidence",
        "preview_expired": "Expired unapproved preview retired. No order was reserved",
        "approved_not_dispatched": "Approval recorded. No attempt reserved or order evidenced",
        "reserved_reconcile_only": "Attempt reserved. Broker status unconfirmed; reconcile only",
        "fill_reconciled": "Full fill reconciled from supplied evidence",
        "follow_up_observed": "Full fill reconciled; next decision observed",
    }[view["status"]]
    feedback = view["feedback"]
    badge = "Synthetic pilot fixture" if view["evidence_mode"] == SYNTHETIC else "Caller-attested paper evidence: not broker-authenticated"
    entry, current = view["entry_summary"], view["decision"]
    if entry:
        idea = (f'{h(entry["symbol"])} qualified on {h(entry["signal_date"])}: SPY above its 200-session average, '
                '20-session price breakout and at least 1.5× prior average volume.')
        intent = (f'Buy one share at up to ${h(entry["limit_price"])} USD on {h(entry["session_date"])}, '
                  'regular session only, day limit. ')
        if view["status"] == "preview_expired":
            intent += "Expired without approval or reservation."
        elif entry["approved_at"]:
            intent += f'Exact approval recorded at {fmt_time(entry["approved_at"])}.'
        else:
            intent += f'Exact approval required by {fmt_time(entry["expires_at"])}.'
    else:
        idea = {
            "regime_off": "Hold. SPY did not close above its 200-session average.",
            "no_unheld_breakout": "Hold. No unheld symbol met the frozen breakout and volume rules.",
            "sub_dollar_limit_unsupported": "Hold. The capped limit is below the supported price range.",
        }.get(current["reason"], "No actionable idea.") if current else "No decision recorded."
        intent = "No approved intent."
    fill = (f'{h(feedback["symbol"])}: one share at ${h(feedback["weighted_fill_price"])} USD '
            f'at {fmt_time(feedback["filled_at"])}.') if feedback else "Withheld: no reconciled full fill."
    lesson = ("The target position reconciled to +1 share. This is not return or strategy-performance evidence."
              if feedback else "Withheld: no reconciled feedback.")
    if view["status"] == "follow_up_observed":
        choice = f'{h(current["selected"])} observed' if current["selected"] else 'Hold, no eligible candidate'
        next_decision = (f'{choice} on {h(current["signal_date"])}. Uses reconciled holdings and prior feedback; '
                         'no second intent is allowed.')
    else:
        next_decision = "No feedback-linked next decision recorded."
    stages = {"Idea and rationale": idea, "Intent / approval": intent, "Order status": status, "Reconciled fill": fill,
              "Feedback": lesson, "Next decision": next_decision}
    timeline = "<ol>" + "".join(f"<li><h3>{h(label)}</h3><p>{value}</p></li>" for label, value in stages.items()) + "</ol>"
    return f"""<div class="cards"><section class="panel" aria-labelledby="paper-pilot">
<p class="eyebrow">Paper execution / Read-only</p><div class="one-line">
<h2 id="paper-pilot">Alpaca PAPER pilot</h2><span class="badge{' warn' if not feedback else ''}">{badge}</span></div>
<p class="muted">Separate from the historical synthetic replay. Local evidence checks only, with no account connection,
order controls or authenticated broker status.</p>{timeline}</section></div>"""


def render(view, *, paper_pilot=None):
    style = Path(__file__).with_name("design.css").read_text(encoding="utf-8")
    coverage = view["coverage"]
    line = " · ".join(coverage["window"]) if coverage else "Window unavailable"
    body = results(view) if view["status"] == "settled" else ""
    pilot = paper_pilot_section(paper_pilot) if paper_pilot is not None else ""
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="color-scheme" content="dark"><title>RSI Bot Research Replay</title><style>{style}</style></head>
<body><header><div class="header-inner"><div class="brand"><i aria-hidden="true"></i> RSI Bot Research</div>
<span class="badge">Offline synthetic replay</span></div></header>
<main><div class="hero"><p class="eyebrow">Research companion / Trial #198 prototype</p>
<h1>Price + volume replay</h1><p class="muted">{h(line)}. Historical fixture, not live market data.
Alpaca remains the place to see real holdings and orders.</p></div>
{status_sections(view)}{pilot}{body}{provenance(view)}
</main><footer>Standalone snapshot · no broker connection, orders, model requests, or live refresh.</footer></body></html>
'''


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path, help="Fresh directory for HTML and JSON; never the journal directory.")
    parser.add_argument("--paper-pilot", type=Path, help="Private pilot journal, validated offline for the HTML only.")
    args = parser.parse_args()
    view = snapshot(args.database)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "rsi-bot-replay.html").write_text(render(view, paper_pilot=args.paper_pilot), encoding="utf-8")
    (args.output / "view.json").write_bytes(canonical_json_bytes(view) + b"\n")
    print(view["status"])


if __name__ == "__main__":
    main()
