import tempfile
import sqlite3
import subprocess
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from scripts import team

BASE, HEAD = "a" * 40, "b" * 40
PR = "pr-93"
ITEM = {PR: (BASE, HEAD, "v1", False)}


@pytest.fixture
def outer():
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


@pytest.fixture
def db(outer):
    with closing(team.connect(outer / "team")) as db:
        team.sync(db, lambda: ITEM)
        yield db


def step(db, action, note="evidence"):
    token = team.claim(db, PR)["claim"]
    team.advance(db, PR, token, action, note)


def test_claim_race_and_restart(db, outer):
    def compete(_):
        with closing(team.connect(outer / "team")) as other:
            try:
                return team.claim(other, PR, now=10)["claim"]
            except ValueError:
                return None

    with ThreadPoolExecutor(max_workers=4) as workers:
        winners = list(filter(None, workers.map(compete, range(4))))
    assert len(winners) == 1
    team.advance(db, PR, winners[0], "renew", "test", now=20)
    with pytest.raises(ValueError):
        team.claim(db, PR, now=10 + team.LEASE)
    replacement = team.claim(db, PR, now=21 + team.LEASE)
    with pytest.raises(ValueError):
        team.advance(db, PR, winners[0], "design", "stale", now=22 + team.LEASE)
    assert team.get(db, PR)["claim"] == replacement["claim"]


def test_role_memory_is_scoped_and_survives_reopen(db, outer):
    step(db, "design", "test gap")
    step(db, "planned", "negative case")
    step(db, "implement", "bounded fix")
    with closing(team.connect(outer / "team")) as fresh:
        assert team.get(fresh, PR)["owner"] == "ada"
        assert [r["note"] for r in team.memory(fresh, "ada")] == ["bounded fix"]
        assert [r["note"] for r in team.memory(fresh, "theo")] == ["negative case", "test gap"]
        assert not team.memory(fresh, "kit")
        with pytest.raises(ValueError):
            step(fresh, "pass")


def test_revision_hold_and_closed_invalidate_work(db):
    token = team.claim(db, PR)["claim"]
    team.sync(db, lambda: ITEM)
    assert team.get(db, PR)["claim"] == token
    team.sync(db, lambda: {PR: (BASE, "c" * 40, "v2", False)})
    with pytest.raises(ValueError):
        team.advance(db, PR, token, "review", "stale")
    team.sync(db, lambda: {PR: (BASE, "c" * 40, "v2", True)})
    assert team.get(db, PR)["state"] == "Held"
    with pytest.raises(ValueError):
        team.claim(db, PR)
    team.sync(db, lambda: {})
    assert not team.board(db)


def test_review_requires_two_distinct_current_workers(db):
    step(db, "review")
    token = team.claim(db, PR)["claim"]
    with pytest.raises(ValueError):
        team.attest(db, PR, token, "pr_reviewer", "a", BASE, BASE, "old head")
    team.attest(db, PR, token, "pr_reviewer", "a", BASE, HEAD, "diff checked")
    with pytest.raises(sqlite3.IntegrityError):
        team.attest(db, PR, token, "independent_verifier", "a", BASE, HEAD, "same worker")
    with pytest.raises(ValueError):
        team.advance(db, PR, token, "pass", "insufficient")
    team.attest(db, PR, token, "independent_verifier", "b", BASE, HEAD, "negative and control")
    team.advance(db, PR, token, "pass", "verified")
    team.sync(db, lambda: ITEM)
    assert team.get(db, PR)["state"] == "Done"
    team.sync(db, lambda: {PR: (BASE, HEAD, "new-comment", False)})
    assert team.get(db, PR)["state"] == "Todo"


def test_block_and_explicit_recovery(db):
    for _ in range(2):
        step(db, "review")
        step(db, "return")
    assert team.get(db, PR)["state"] == "Blocked"
    with pytest.raises(ValueError):
        team.claim(db, PR)
    team.resume(db, PR, "new CI evidence")
    assert team.get(db, PR)["state"] == "Todo"


def test_snapshot_failure_and_concurrency(db):
    def stale():
        team.sync(db, lambda: ITEM)
        return {}

    with pytest.raises(ValueError):
        team.sync(db, stale)
    with pytest.raises(ValueError):
        team.sync(db, lambda: {"../oops": (BASE, HEAD, "bad", False)})
    assert team.get(db, PR)["state"] == "Todo"


def test_discovery_filters(monkeypatch):
    def issue(n, owner="LangkunLong"):
        return dict(number=n, user=dict(login=owner), title="[engineering] test", updated_at="now")

    def api(path):
        if path == "commits/main":
            return {"sha": BASE}
        if path.startswith("actions/"):
            return {"workflow_runs": [dict(id=991, conclusion="failure", run_attempt=2)]}
        if path.startswith("pulls?"):
            return [
                dict(
                    number=93,
                    base=dict(ref="main", sha=BASE),
                    head=dict(sha=HEAD),
                    title="[hold] draft",
                    draft=False,
                    updated_at="now",
                )
            ]
        assert path.startswith("issues?")
        return [issue(174), issue(189), issue(111, "outsider"), issue(112), dict(issue(113), pull_request={})]

    monkeypatch.setattr(team, "github", api)
    assert team.discover() == {
        "ci-991": (BASE, BASE, "2", False),
        "pr-93": (BASE, HEAD, "now", True),
        "issue-112": (BASE, BASE, "now", False),
    }


def test_clean_workspaces(db, outer):
    repo = outer / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "fixture",
        ],
        check=True,
    )
    for role in team.ROLES:
        checkout = Path(team.desk(db, role, outer / "team", repo))
        assert checkout.parent.parent.name == role
        assert (checkout.parent / "memory.json").is_file()
        assert not (checkout / "dirty").exists()
        (checkout / "dirty").touch()
    assert not (repo / "dirty").exists()
    with pytest.raises(ValueError):
        team.desk(db, "../root", outer / "team", repo)


def test_profiles():
    for role in team.ROLES:
        name = {"theo": "architect", "ada": "engineer"}.get(role, role)
        profile = tomllib.loads((team.ROOT / ".codex" / "agents" / f"{name}.toml").read_text())
        assert profile["name"] == name
        assert profile["description"].startswith(role.title())
        assert profile["developer_instructions"]


def test_issue_intake_and_desk(db):
    key = "issue-42"
    team.sync(db, lambda: {key: (BASE, BASE, "1", False)})
    for role, action in [("dot", "triage"), ("jenny", "lookup"), ("kit", "researched"), ("jenny", "resolved")]:
        work = team.claim(db, key)
        assert work["owner"] == role
        team.advance(db, key, work["claim"], action, "scoped note")
    assert team.get(db, key)["state"] == "Done"


def test_no_reset_by_comment_or_commit_after_repeated_failure(db):
    for stamp in ("v2", "v3"):
        step(db, "review")
        step(db, "return")
        team.sync(db, lambda stamp=stamp: {PR: (BASE, HEAD, stamp, False)})
    team.sync(db, lambda: {PR: (BASE, "f" * 40, "new", False)})
    assert team.get(db, PR)["state"] == "Blocked"


def test_unsafe_database_path(outer):
    with pytest.raises(ValueError):
        team.connect(team.ROOT)
    folder = outer / "unsafe"
    folder.mkdir(mode=0o700)
    (folder / "team.sqlite").symlink_to(outer / "elsewhere")
    with pytest.raises(ValueError):
        team.connect(folder)
    assert not (outer / "elsewhere").exists()


def test_lease_expiry_while_waiting_on_writer(db, monkeypatch):
    token = team.claim(db, PR, now=10)["claim"]
    # Simulate waiting for a SQLite writer until the lease expires.
    monkeypatch.setattr(team.time, "time", lambda: (11 if db.in_transaction else 9) + team.LEASE)
    with pytest.raises(ValueError, match="stale claim"):
        team.advance(db, PR, token, "renew", "no longer valid")


def test_comment_before_dispatch_does_not_requeue_completed_review(db):
    updated = {PR: (BASE, HEAD, "updated", False)}
    team.sync(db, lambda: updated)
    step(db, "review")
    token = team.claim(db, PR)["claim"]
    for kind in ("pr_reviewer", "independent_verifier"):
        team.attest(db, PR, token, kind, kind, BASE, HEAD, "checked")
    team.advance(db, PR, token, "pass", "complete")
    team.sync(db, lambda: updated)
    assert team.get(db, PR)["state"] == "Done"


def test_unrelated_main_change_preserves_block_and_resolved_intake(db):
    issue = "issue-51"

    def items(base):
        return {PR: (base, HEAD, "1", False), issue: (base, base, "1", False)}

    team.sync(db, lambda: items(BASE))
    step(db, "block", "needs authority")
    for action in ("triage", "resolved"):
        team.advance(db, issue, team.claim(db, issue)["claim"], action, "duplicate")
    team.sync(db, lambda: items("c" * 40))
    assert team.get(db, PR)["state"] == "Blocked"
    assert team.get(db, issue)["state"] == "Done"
    assert team.get(db, PR)["base"] == "c" * 40


def test_hold_does_not_clear_manual_block(db):
    step(db, "block", "missing authority")
    team.sync(db, lambda: {PR: (BASE, HEAD, "draft", True)})
    assert team.get(db, PR)["state"] == "Held"
    with pytest.raises(ValueError):
        team.resume(db, PR, "still held")
    team.sync(db, lambda: ITEM)
    assert team.get(db, PR)["state"] == "Blocked"
    with pytest.raises(ValueError):
        team.claim(db, PR)
    team.resume(db, PR, "new authorization")
    assert team.claim(db, PR)["owner"] == "jenny"


def test_audit_passes_across_repeated_reviews(db, outer):
    for stamp in ("first", "second"):
        team.sync(db, lambda stamp=stamp: {PR: (BASE, HEAD, stamp, False)})
        step(db, "review")
        token = team.claim(db, PR)["claim"]
        for kind in ("pr_reviewer", "independent_verifier"):
            team.attest(db, PR, token, kind, stamp + kind, BASE, HEAD, stamp)
        team.advance(db, PR, token, "pass", stamp)
        assert token not in str(team.memory(db, "vera"))
    with closing(team.connect(outer / "team")) as fresh:
        results = fresh.execute(
            """
          SELECT history.note,verdicts.evidence FROM history JOIN reviews USING(seq)
          JOIN verdicts USING(claim) WHERE history.task=? ORDER BY seq""",
            (PR,),
        )
        assert [tuple(r) for r in results] == [("first", "first")] * 2 + [("second", "second")] * 2
