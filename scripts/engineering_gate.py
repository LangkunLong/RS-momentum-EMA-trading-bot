"""Read GitHub's current PR and CI state. Never mutate the repo or submit a review."""

from __future__ import annotations

import argparse
import json
import re
import subprocess

REPO = "LangkunLong/RS-momentum-EMA-trading-bot"
JOBS = {
    name
    for version in ("3.11", "3.13")
    for name in (f"offline-quality-gates ({version})", f"Offline tests (Python {version})")
}


def get(path: str):
    response = subprocess.run(
        ["gh", "api", f"repos/{REPO}/{path}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(response.stdout)


def check(pr, base, head, run, jobs):
    """Fail closed on stale reviews, non-team branches and incomplete checks."""
    if (pr["base"]["sha"], pr["head"]["sha"]) != (base, head):
        return "revision changed"
    if pr["state"] != "open" or pr["draft"] or pr["base"]["ref"] != "main":
        return "not a ready PR into main"
    if pr["head"]["repo"]["full_name"] != REPO or pr["user"]["login"] != REPO.split("/")[0]:
        return "external PR"
    if not pr["head"]["ref"].startswith("codex/engineering/") and not (
        pr["number"] == 190 and pr["head"]["ref"] == "codex/cloud-maintenance"
    ):
        return "outside team branches"
    if pr["mergeable_state"] != "clean" or pr["mergeable"] is not True:
        return "GitHub does not report a clean merge"
    if not run or run["event"] != "pull_request" or run["head_sha"] != head or run["conclusion"] != "success":
        return "missing or unsuccessful PR CI"
    if not any(
        ref["number"] == pr["number"] and ref["base"]["sha"] == base and ref["head"]["sha"] == head
        for ref in run["pull_requests"]
    ):
        return "CI tested a different PR or base"
    if not JOBS.issubset({job["name"] for job in jobs if job["conclusion"] == "success"}):
        return "incomplete CI matrix"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()
    if args.pr < 1 or not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (args.base, args.head)):
        parser.error("supply a positive PR number and the full reviewed base and head SHAs")
    runs = get(f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={args.head}&per_page=1")
    run = next(iter(runs["workflow_runs"]), None)
    jobs = get(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"] if run else []
    pr = get(f"pulls/{args.pr}")
    reason = check(pr, args.base, args.head, run, jobs)
    if reason:
        raise SystemExit(f"BLOCK: {reason}")
    print(f"CI and branch checks passed for #{args.pr} {args.head} on {args.base}. CI run {run['id']}.")
    print("Agent verdicts, file scope and unresolved review threads must also be checked.")


if __name__ == "__main__":
    main()
