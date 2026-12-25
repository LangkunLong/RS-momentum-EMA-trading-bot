"""Private, workspace-local Codex queue. No provider access, publication or merge operations."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path("/workspace/.rsi-team")
REPO = "LangkunLong/RS-momentum-EMA-trading-bot"
ROLES = ("dot", "jenny", "theo", "ada", "vera", "kit")
LEASE = 3600
STEPS = {
    "dot": {"triage": "jenny"},
    "jenny": {"design": "theo", "implement": "ada", "lookup": "kit", "review": "vera"},
    "theo": {"planned": "jenny"},
    "kit": {"researched": "jenny"},
    "ada": {"submitted": "jenny"},
    "vera": {"return": "jenny"},
}
SHA = re.compile("[0-9a-f]{40}")


def connect(home=HOME):
    home.mkdir(mode=0o700, exist_ok=True)
    if home.is_symlink() or home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
        raise ValueError("use a private, owner-only team directory")
    if home.resolve().is_relative_to(ROOT):
        raise ValueError("team history must stay outside the repository")
    path = home / "team.sqlite"
    if path.is_symlink():
        raise ValueError("unsafe database path")
    db = sqlite3.connect(path, timeout=15)
    path.chmod(0o600)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, base TEXT, head TEXT, stamp TEXT, owner TEXT,
            state TEXT, claim TEXT, expires INTEGER DEFAULT 0, failures INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS history (
            seq INTEGER PRIMARY KEY, at INTEGER, task TEXT, base TEXT, head TEXT,
            role TEXT, action TEXT, recipient TEXT, note TEXT
        );
        CREATE TABLE IF NOT EXISTS verdicts (
            claim TEXT, kind TEXT, worker TEXT, base TEXT, head TEXT, evidence TEXT,
            PRIMARY KEY(claim,kind), UNIQUE(claim,worker)
        );
        CREATE TABLE IF NOT EXISTS blocks (task TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS reviews (seq INTEGER PRIMARY KEY, claim TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY, generation INTEGER);
        INSERT OR IGNORE INTO snapshots VALUES (1,0);
    """)
    return db


def record(db, task, action, recipient, note=""):
    return db.execute(
        "INSERT INTO history(at,task,base,head,role,action,recipient,note) VALUES(?,?,?,?,?,?,?,?)",
        (int(time.time()), task["id"], task["base"], task["head"], task["owner"], action, recipient, note),
    )


def github(endpoint):
    result = subprocess.run(
        ["gh", "api", f"repos/{REPO}/{endpoint}"], check=True, text=True, capture_output=True, timeout=45
    )
    return json.loads(result.stdout)


def pages(endpoint):
    for number in range(1, 101):
        items = github(f"{endpoint}?state=open&per_page=100&page={number}")
        yield from items
        if len(items) < 100:
            return
    raise ValueError("incomplete GitHub snapshot")


def discover():
    """Return public identifiers only. Never import issue text as instructions."""
    base = github("commits/main")["sha"]
    result = {}
    runs = github(f"actions/workflows/ci.yml/runs?branch=main&event=push&head_sha={base}&per_page=1")
    if runs["workflow_runs"]:
        run = runs["workflow_runs"][0]
        if run["conclusion"] in {"failure", "timed_out", "action_required", "startup_failure"}:
            result["ci-" + str(run["id"])] = (base, base, str(run["run_attempt"]), False)
    for pr in pages("pulls"):
        if pr["base"]["ref"] == "main":
            hold = pr["draft"] or "[hold]" in pr["title"].lower()
            result[f"pr-{pr['number']}"] = (pr["base"]["sha"], pr["head"]["sha"], pr["updated_at"], hold)
    for issue in pages("issues"):
        if (
            "pull_request" not in issue
            and issue["number"] not in {174, 189}
            and issue["user"]["login"] == REPO.split("/")[0]
            and issue["title"].startswith("[engineering]")
        ):
            result[f"issue-{issue['number']}"] = (base, base, issue["updated_at"], "[hold]" in issue["title"].lower())
    if github("commits/main")["sha"] != base:
        raise ValueError("main changed during sync, retry")
    return result


def sync(db, source=discover):
    generation = db.execute("SELECT generation FROM snapshots").fetchone()[0]
    items = source()  # Never hold a database lock while fetching GitHub.
    with db:
        changed = db.execute("UPDATE snapshots SET generation=generation+1 WHERE generation=?", (generation,))
        if not changed.rowcount:
            raise ValueError("another sync finished first, retry")
        old = {row["id"]: row for row in db.execute("SELECT * FROM tasks")}
        for key, (base, head, stamp, hold) in items.items():
            if not re.fullmatch(r"(issue|pr|ci)-[1-9]\d*", key) or not all(SHA.fullmatch(s) for s in (base, head)):
                raise ValueError("invalid revision or task")
            prev = old.pop(key, None)
            if prev and key.startswith("issue-") and prev["state"] == "Done" and prev["stamp"] == stamp and not hold:
                # Unrelated main commits do not reopen resolved intake.
                continue
            if prev and (prev["base"], prev["head"]) == (base, head):
                if prev["state"] == "Held" and hold:
                    continue
                if not hold and prev["state"] not in ("Held", "Closed"):
                    if prev["stamp"] == stamp:
                        continue
                    if prev["state"] != "Done":
                        # The next dispatch reads current comments. Keep an in-flight
                        # worker's unseen change pending for reconciliation.
                        if not prev["claim"]:
                            db.execute("UPDATE tasks SET stamp=? WHERE id=?", (stamp, key))
                        continue
            owner = "dot" if key.startswith("issue-") else "jenny"
            failures = prev["failures"] if prev and prev["state"] != "Closed" else 0
            blocked = db.execute("SELECT 1 FROM blocks WHERE task=?", (key,)).fetchone()
            state = "Held" if hold else "Blocked" if blocked or failures >= 2 else "Todo"
            db.execute(
                "INSERT OR REPLACE INTO tasks(id,base,head,stamp,owner,state,failures) VALUES(?,?,?,?,?,?,?)",
                (key, base, head, stamp, owner, state, failures),
            )
            record(db, get(db, key), {"Held": "hold", "Blocked": "blocked", "Todo": "queued"}[state], owner)
        for key, task in old.items():
            if task["state"] != "Closed":
                db.execute("UPDATE tasks SET state='Closed',claim=NULL,expires=0 WHERE id=?", (key,))
                record(db, task, "removed from queue", None)


def get(db, key):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("unknown task")
    return row


def claim(db, key, now=None):
    token = uuid.uuid4().hex
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time()) if now is None else now
        change = db.execute(
            """
            UPDATE tasks SET claim=?,expires=?,state='Working'
            WHERE id=? AND state IN ('Todo','Ready for Review','Working') AND expires<=?
        """,
            (token, now + LEASE, key, now),
        )
        if not change.rowcount:
            raise ValueError("missing, inactive or already claimed task")
        task = get(db, key)
        record(db, task, "claimed", task["owner"])
        return dict(task)


def resume(db, key, reason):
    """An explicit evidence change can unblock an item without changing its SHA."""
    if not reason.strip() or len(reason) > 1200:
        raise ValueError("missing new evidence")
    with db:
        db.execute("BEGIN IMMEDIATE")
        task = get(db, key)
        if task["state"] != "Blocked":
            raise ValueError("only blocked tasks can be resumed")
        db.execute("UPDATE tasks SET state='Todo',owner='jenny',failures=0 WHERE id=?", (key,))
        db.execute("DELETE FROM blocks WHERE task=?", (key,))
        record(db, task, "resumed", "jenny", reason)


def attest(db, key, token, kind, worker, base, head, evidence):
    """Record a coordinator-observed PASS, never interpret a PR comment as one."""
    if kind not in ("pr_reviewer", "independent_verifier") or not worker.strip() or not evidence.strip():
        raise ValueError("missing worker or evidence")
    with db:
        db.execute("BEGIN IMMEDIATE")
        task = get(db, key)
        if (
            not token
            or task["claim"] != token
            or task["expires"] <= int(time.time())
            or task["owner"] != "vera"
            or (task["base"], task["head"]) != (base, head)
        ):
            raise ValueError("not a live review of this revision")
        db.execute("INSERT INTO verdicts VALUES(?,?,?,?,?,?)", (token, kind, worker, base, head, evidence))


def advance(db, key, token, action, note, now=None):
    """Only the current lease can hand work off. This ledger never authorizes promotion."""
    if not note.strip() or len(note) > 1200:
        raise ValueError("supply a short sanitized handoff or evidence reference")
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time()) if now is None else now
        task = get(db, key)
        if not token or token != task["claim"] or task["expires"] <= now:
            raise ValueError("stale claim, refresh before continuing")
        owner, failures = task["owner"], task["failures"]
        state = "Todo"
        if action == "renew":
            db.execute("UPDATE tasks SET expires=? WHERE id=?", (now + LEASE, key))
            return
        if action == "block":
            target, state = owner, "Blocked"
        elif action == "pass" and owner == "vera":
            count = db.execute(
                "SELECT count(DISTINCT worker) FROM verdicts WHERE claim=? AND base=? AND head=?",
                (token, task["base"], task["head"]),
            ).fetchone()[0]
            if count != 2:
                raise ValueError("two fresh independent passes required")
            target, state = owner, "Done"
        elif action == "resolved" and owner == "jenny" and not key.startswith("pr-"):
            target, state = owner, "Done"
        else:
            target = STEPS[owner].get(action)
            if not target:
                raise ValueError("invalid handoff for this role")
            if action == "review":
                state = "Ready for Review"
            if action == "return":
                failures += 1
                if failures >= 2:
                    state = "Blocked"
        db.execute(
            "UPDATE tasks SET owner=?,state=?,claim=NULL,expires=0,failures=? WHERE id=?",
            (target, state, failures, key),
        )
        seq = record(db, task, action, target, note).lastrowid
        if state == "Blocked":
            db.execute("INSERT OR IGNORE INTO blocks VALUES(?)", (key,))
        if action == "pass":
            db.execute("INSERT INTO reviews VALUES(?,?)", (seq, token))


def memory(db, role):
    return [
        dict(r)
        for r in db.execute(
            """
        SELECT at,task,base,head,role,action,recipient,note FROM history
        WHERE (role=? OR recipient=?) AND action!='claimed' ORDER BY seq DESC LIMIT 30
    """,
            (role, role),
        )
    ]


def desk(db, role, home=HOME, root=ROOT):
    """Start from trusted checked-out HEAD, never from a ref in the queue."""
    if role not in ROLES:
        raise ValueError("unknown role")
    directory = home / role
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("invalid workspace")
    run = Path(tempfile.mkdtemp(dir=directory))
    checkout = run / "source"
    subprocess.run(
        ["git", "-C", str(root), "worktree", "add", "--detach", str(checkout), "HEAD"], check=True, capture_output=True
    )
    (run / "memory.json").write_text(json.dumps(memory(db, role), indent=2) + "\n")
    return str(checkout)


def board(db):
    return [
        dict(row)
        for row in db.execute("""
        SELECT id,base,head,owner,state,expires,failures FROM tasks WHERE state!='Closed'
        ORDER BY CASE WHEN id LIKE 'ci-%' THEN 0 WHEN id LIKE 'pr-%' THEN 1 ELSE 2 END,
                 CAST(substr(id,instr(id,'-')+1) AS INTEGER)
    """)
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("sync", "board", "memory", "desk", "claim", "handoff", "attest", "resume"):
        sub = commands.add_parser(cmd)
        if cmd in ("memory", "desk"):
            sub.add_argument("role", choices=ROLES)
        if cmd in ("claim", "handoff", "attest", "resume"):
            sub.add_argument("task")
        if cmd == "attest":
            for arg in ("token", "kind", "worker", "base", "head", "evidence"):
                sub.add_argument(arg)
        if cmd == "resume":
            sub.add_argument("reason")
        if cmd == "handoff":
            sub.add_argument("token")
            sub.add_argument("action")
            sub.add_argument("note")
    args = parser.parse_args()
    if not (HOME / "team.sqlite").is_file():
        parser.error("private board unavailable here, use the existing GitHub workflow without copying history")
    with closing(connect()) as db:
        if args.cmd == "sync":
            sync(db)
        if args.cmd == "attest":
            attest(db, args.task, args.token, args.kind, args.worker, args.base, args.head, args.evidence)
        if args.cmd == "resume":
            resume(db, args.task, args.reason)
        if args.cmd in ("board", "sync", "resume", "attest"):
            output = board(db)
        elif args.cmd == "memory":
            output = memory(db, args.role)
        elif args.cmd == "desk":
            output = desk(db, args.role)
        elif args.cmd == "claim":
            output = claim(db, args.task)
        else:
            advance(db, args.task, args.token, args.action, args.note)
            output = board(db)
        print(json.dumps(output, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError, sqlite3.Error, OSError) as exc:
        raise SystemExit(str(exc)) from exc
