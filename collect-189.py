"""Run one authorized collection attempt on the #189 public backup branch."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BRANCH = "issue-189-journal"
TRIAL = "2026-12-24"
COMMANDS = ("report", "collect-alpaca", "settle")


def utcnow():
    return datetime.now(timezone.utc)


def json_file(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def publish(repo, message, *paths):
    git(repo, "add", "--", *(str(path.relative_to(repo)) for path in paths))
    if git(repo, "diff", "--name-only", "--cached"):
        git(repo, "commit", "-qm", message)
        git(repo, "push", "origin", f"HEAD:refs/heads/{BRANCH}")


def shadow(source, trial, action, timeout=60):
    if action not in COMMANDS:
        raise ValueError(f"Unsupported observation command {action}")
    return json.loads(
        subprocess.check_output(
            [sys.executable, str(source / "price_volume_shadow.py"), action, "--output", str(trial)],
            cwd=source,
            text=True,
            timeout=timeout,
        )
    )


def digest_database(trial):
    return hashlib.sha256((trial / "events.sqlite3").read_bytes()).hexdigest()


def validate_database(trial):
    database = trial / "events.sqlite3"
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as journal:
        if journal.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise SystemExit("SQLite integrity check failed")


def save_checkpoint(repo, trial, state, report):
    validate_database(trial)
    digest = digest_database(trial)
    snapshot = trial / "events.sqlite3.sha256"
    snapshot.write_text(f"{digest}  events.sqlite3\n", encoding="utf-8")
    state.update(
        state=report["status"],
        recorded_at=utcnow().isoformat(),
        observations=len(report["observations"]),
    )
    metadata = trial / "checkpoint.json"
    json_file(metadata, state)
    paths = [snapshot, metadata, trial / "events.sqlite3"]
    if report["status"] == "settled":
        settlement = trial / "settlement.json"
        json_file(settlement, report)
        paths.append(settlement)
    publish(repo, f"Checkpoint issue 189 ({report['status']})", *paths)


def check_capture_times(report):
    if any(not 1800 <= item["seconds_after_close"] <= 3600 for item in report["observations"]):
        raise SystemExit("A session missed the 30–60 minute capture window; trial requires review")


def main(source):
    repo = Path(__file__).resolve().parent
    trial = repo / TRIAL
    wanted = (trial / "source-commit.txt").read_text().strip()
    if git(source, "rev-parse", "HEAD") != wanted or git(source, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("Restore the clean, pinned research checkout")
    if git(repo, "branch", "--show-current") != BRANCH or git(repo, "status", "--porcelain"):
        raise SystemExit("Restore a clean checkout of the journal branch")
    if digest_database(trial) != (trial / "events.sqlite3.sha256").read_text().split()[0]:
        raise SystemExit("Checkpoint checksum mismatch")
    validate_database(trial)
    state = json.loads((trial / "checkpoint.json").read_text())
    report = shadow(source, trial, "report")
    if not report["registered_at"] or report["researcher_context_sha256"] != state["context_sha256"]:
        raise SystemExit("Preregistered trial identity does not match the checkpoint")
    check_capture_times(report)

    if report["status"] == "settled":
        print("Trial already settled")
        return
    if report["status"] == "awaiting_observations":
        pending = report["next_session"]
        now = utcnow()
        close = datetime.fromisoformat(pending["close"])
        first_capture = close + timedelta(minutes=30)
        last_capture = close + timedelta(hours=1)
        if now < first_capture:
            print(f"Waiting until {first_capture.isoformat()} for {pending['date']}")
            return
        if now >= last_capture:
            raise SystemExit(f"Missed capture deadline for {pending['date']}; preserve the journal and stop")
        ledger = trial / "capture-attempts.json"
        attempts = json.loads(ledger.read_text()) if ledger.exists() else []
        count = sum(attempt["session"] == pending["date"] for attempt in attempts)
        if count >= 2 or (count == 1 and now < close + timedelta(minutes=45)):
            print(f"No further attempt due for {pending['date']} at this time")
            return
        attempts.append({"session": pending["date"], "started_at": now.isoformat()})
        json_file(ledger, attempts)
        publish(repo, f"Record capture attempt {count + 1} for {pending['date']}", ledger)
        before = digest_database(trial)
        try:
            remaining = (last_capture - utcnow()).total_seconds()
            if remaining <= 0:
                raise SystemExit("Intake deadline passed before the data request")
            shadow(source, trial, "collect-alpaca", timeout=remaining)
        finally:
            if digest_database(trial) != before:
                report = shadow(source, trial, "report")
                save_checkpoint(repo, trial, state, report)
        check_capture_times(report)
        if report["next_session"] == pending:
            print(f"Coverage still incomplete for {pending['date']}; check the capture ledger")
            return

    if report["status"] == "ready_to_settle":
        if len(report["observations"]) != 20:
            raise SystemExit("Settlement requires all 20 live sessions")
        report = shadow(source, trial, "settle")
        save_checkpoint(repo, trial, state, report)
    print(f"{report['status']}: {len(report['observations'])} of 20 sessions recorded")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
