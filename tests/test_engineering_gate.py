"""Exercise promotion decisions without GitHub credentials."""

import pytest

from scripts.engineering_gate import JOBS, REPO, check


@pytest.fixture
def candidate():
    pr = {
        "base": {"sha": "base", "ref": "main"},
        "head": {"sha": "head", "repo": {"full_name": REPO}, "ref": "codex/engineering/issue-42"},
        "state": "open",
        "draft": False,
        "user": {"login": "LangkunLong"},
        "mergeable_state": "clean",
        "mergeable": True,
        "number": 123,
    }
    run = {
        "event": "pull_request",
        "head_sha": "head",
        "conclusion": "success",
        "pull_requests": [{"number": 123, "base": {"sha": "base"}, "head": {"sha": "head"}}],
    }
    jobs = [{"name": name, "conclusion": "success"} for name in JOBS]
    return pr, "base", "head", run, jobs


def test_current_team_candidate_passes_branch_and_ci_checks(candidate):
    assert check(*candidate) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("state", "closed"),
        ("draft", True),
        ("mergeable", None),
        ("mergeable_state", "blocked"),
        ("user", {"login": "someone-else"}),
    ],
)
def test_block_ineligible_pr(candidate, field, value):
    candidate[0][field] = value
    assert check(*candidate)


def test_wrong_base_or_new_commits_require_new_review(candidate):
    pr, base, head, run, jobs = candidate
    assert check(pr, "old", head, run, jobs)
    assert check(pr, base, "old", run, jobs)
    run["pull_requests"][0]["base"]["sha"] = "old"
    assert check(*candidate)


def test_require_pr_ci_and_all_jobs(candidate):
    pr, base, head, run, jobs = candidate
    assert check(pr, base, head, None, [])
    assert check(pr, base, head, run, jobs[:-1])
    for key, value in (("event", "push"), ("conclusion", None), ("head_sha", "old")):
        assert check(pr, base, head, {**run, key: value}, jobs)
    jobs[0]["conclusion"] = "skipped"
    assert check(*candidate)


def test_fork_or_other_branch_cannot_be_promoted(candidate):
    head = candidate[0]["head"]
    head["repo"]["full_name"] = "someone/fork"
    assert check(*candidate)
    head["repo"]["full_name"] = REPO
    head["ref"] = "issue-189-journal"
    assert check(*candidate)
