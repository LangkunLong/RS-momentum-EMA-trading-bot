"""Register the one approved #189 follow-up after a verifiable live settlement."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

BRANCH = "issue-189-journal"
JOURNAL_REPOSITORY = "LangkunLong/RS-momentum-EMA-trading-bot"
SOURCE = "4931c565ed57f81b6ab6466fd0906eaffb34a738"
FIRST = "2026-12-24"
FIRST_LAST = "2027-01-25"
SECOND = "2027-01-26"
SECOND_LAST = "2027-02-23"
BUDGET_HASH = "263c43ca1b09b5181c08e7dcbb8030aa07cafb0430d50d1f8d3920eb155e6d92"
PLAN_HASH = "cc8deb22825e70d53e5e0747228be849fbbf271884e8e4bd7f567586e8f10d19"


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def shadow(source, trial, action, *extra):
    return json.loads(
        subprocess.check_output(
            [sys.executable, str(source / "price_volume_shadow.py"), action, "--output", str(trial), *extra],
            cwd=source,
            text=True,
            timeout=120,
        )
    )


def verified_events(trial):
    database = trial / "events.sqlite3"
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as journal:
        if journal.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise SystemExit("SQLite integrity check failed")
        return [
            (kind, json.loads(payload))
            for kind, payload in journal.execute("SELECT event_type, payload_json FROM events ORDER BY sequence")
        ]


def metered_call(events):
    dispatch_count = sum(kind == "dispatch_intent" for kind, _ in events)
    receipts = [payload["result"] for kind, payload in events if kind == "worker_settled"]
    if dispatch_count != 1 or len(receipts) != 1 or receipts[0]["status"] != "complete":
        raise SystemExit("Exactly one completed, metered A0 call is required")
    cost = Decimal(receipts[0]["provider_cost_usd"])
    if not cost.is_finite() or cost < 0:
        raise SystemExit("Invalid OpenRouter cost receipt")
    return cost


def publish(repo, trial, state, message):
    write_json(trial / "checkpoint.json", state)
    checksum = digest(trial / "events.sqlite3")
    (trial / "events.sqlite3.sha256").write_text(f"{checksum}  events.sqlite3\n", encoding="utf-8")
    paths = ["checkpoint.json", "events.sqlite3", "events.sqlite3.sha256", "source-commit.txt"]
    if (trial / "registration.json").is_file():
        paths.append("registration.json")
    git(repo, "add", "--", *(f"{SECOND}/{name}" for name in paths))
    git(repo, "commit", "-qm", message)
    git(repo, "push", "origin", f"HEAD:refs/heads/{BRANCH}")


def run_followup(source: Path, repo: Path) -> None:
    previous, followup = repo / FIRST, repo / SECOND
    if git(source, "rev-parse", "HEAD") != SOURCE or git(source, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("Restore the clean, pinned research checkout")
    if git(repo, "branch", "--show-current") != BRANCH or git(repo, "status", "--porcelain"):
        raise SystemExit("Restore a clean checkout of the journal branch")
    push_urls = git(repo, "remote", "get-url", "--push", "--all", "origin").splitlines()
    allowed_urls = {f"https://github.com/{JOURNAL_REPOSITORY}", f"git@github.com:{JOURNAL_REPOSITORY}"}
    if len(push_urls) != 1 or push_urls[0].removesuffix(".git") not in allowed_urls:
        raise SystemExit("The journal checkout must push to the approved GitHub repository")
    if followup.exists():
        print("A follow-up checkpoint already exists; inspect its state. No additional call was dispatched.")
        return

    budget_path, plan = previous / "approved-budget.json", previous / "trial-plan.json"
    if digest(budget_path) != BUDGET_HASH or digest(plan) != PLAN_HASH:
        raise SystemExit("The approved budget or strategy plan changed")
    if digest(previous / "events.sqlite3") != (previous / "events.sqlite3.sha256").read_text().split()[0]:
        raise SystemExit("The public checkpoint checksum did not match")

    first = shadow(source, previous, "report")
    if first["status"] != "settled" or not first["feedback"] or len(first["observations"]) != 20:
        raise SystemExit("Awaiting verified settlement of all 20 prospective sessions; no call was dispatched")
    if (first["window"][0]["date"], first["window"][-1]["date"]) != (FIRST, FIRST_LAST):
        raise SystemExit("The settled window does not match the preregistered experiment")
    if any(not 1800 <= row["seconds_after_close"] <= 3600 for row in first["observations"]):
        raise SystemExit("The first trial has late captures; no call was dispatched")
    shadow(source, previous, "settle")  # Revalidate the already settled receipts without rebuilding them.

    first_cost = metered_call(verified_events(previous))
    budget = json.loads(budget_path.read_text())
    reservation = (
        Decimal(budget["input_tokens_per_call"]) * Decimal(budget["input_usd_per_million"])
        + Decimal(budget["output_tokens_per_call"]) * Decimal(budget["output_usd_per_million"])
    ) / 1_000_000
    if first_cost + reservation > Decimal("0.77"):
        raise SystemExit("The second call would exceed the total budget")
    if datetime.now(timezone.utc) >= datetime.fromisoformat("2027-01-26T14:30:00+00:00"):
        raise SystemExit("The next window has opened; no call was dispatched")

    symbols = [symbol for symbol in first["symbols"] if symbol != "SPY"]
    draft = shadow(
        source, followup, "prepare-alpaca", "--plan", str(plan), "--previous", str(previous), "--symbols", *symbols,
    )
    evidence = first["feedback"]["evidence_id"]
    if (
        draft["status"] != "awaiting_proposal"
        or draft["prior_feedback"]["evidence_id"] != evidence
        or draft["warmup_through"] != FIRST_LAST
        or (draft["window"][0]["date"], draft["window"][-1]["date"]) != (SECOND, SECOND_LAST)
        or len(draft["window"]) != 20
    ):
        raise SystemExit("The follow-up is not bound to the settled evidence and next calendar window")

    (followup / "source-commit.txt").write_text(SOURCE + "\n", encoding="utf-8")
    state = {
        "state": "followup_dispatch_pending",
        "dispatch_reservation": uuid4().hex,
        "reserved_at": datetime.now(timezone.utc).isoformat(),
        "previous_evidence_id": evidence,
        "context_sha256": draft["researcher_context_sha256"],
        "first_call_cost_usd": str(first_cost),
        "second_call_reservation_usd": str(reservation),
    }
    publish(repo, followup, state, "Reserve the one scheduled issue 189 follow-up call")
    state["state"] = "followup_needs_review"
    try:
        registered = shadow(source, followup, "propose", "--approval", str(budget_path))
        second_cost = metered_call(verified_events(followup))
        state["second_call_cost_usd"] = str(second_cost)
        if (
            registered["status"] != "awaiting_observations"
            or evidence not in registered["preregistration"]["evidence_ids"]
            or first_cost + second_cost > Decimal("0.77")
        ):
            raise SystemExit("The follow-up failed its evidence, timing, or budget check; do not retry")
        write_json(followup / "registration.json", registered)
        state["state"] = "followup_registered"
        state["registered_at"] = registered["registered_at"]
    finally:
        verified_events(followup)
        publish(repo, followup, state, f"Checkpoint issue 189 ({state['state']})")
    print(f"Registered the receipt-grounded follow-up. Total two-call spend: USD {first_cost + second_cost}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-checkout", type=Path, required=True, help="clean checkout of the preregistered source")
    parser.add_argument("--journal-checkout", type=Path, required=True, help=f"fresh checkout of {BRANCH}")
    args = parser.parse_args()
    run_followup(args.source_checkout.resolve(), args.journal_checkout.resolve())


if __name__ == "__main__":
    main()
