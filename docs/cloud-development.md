# Working in Codex Cloud

This workflow adapts [Boris Cherny’s cloud project setup](https://x.com/bcherny/status/2135821781680509089) to the trading research repository. Give Codex the desired outcome, the evidence it should use and the limits of the task. For example,

> Investigate whether replay after an interrupted shadow trial can duplicate a dispatch. Reproduce any bug with synthetic observations, fix the cause and show the regression test. Keep the study controls frozen.

## Start a checkout

Select this repository and the branch containing the change in Codex Cloud. The [project instructions](../AGENTS.md) describe the research constraints. GitHub provides context through issues, PRs and CI. A development checkout needs no trading or model credentials. Use a separate environment from any pinned study.

From the repository root, use the following commands for a new checkout or after dependencies change.

```sh
sh scripts/setup-codex.sh
.venv/bin/python -m scripts.verify
```

Setup requires package access. After setup, ask Codex to **use $verify** or run the second command directly. The [skill](../.agents/skills/verify/SKILL.md) covers failure triage and reporting. The runner times each step and exits on the first failure. It removes the demo after checking that both independent runs agree. To inspect the output, use the [standalone demo](../README.md#setup-and-offline-checks) with a new directory outside the checkout.

## Review and maintain

- **Review a PR.** Ask Codex to review the diff against its base using the review guidelines in `AGENTS.md`. Ask for concrete failure cases and test evidence. On GitHub, `@codex review` works when Codex code review is enabled for the repo. GitHub Actions runs offline checks on pushes and pull requests.
- **Maintain the project.** Use a Codex scheduled task against a clean copy of current `main`. Check recent CI failures, test stability, setup instructions and runtime. Reproduce a problem before changing anything. Return timings, results and a patch for review. Schedules belong to the account and are managed separately from Git.
- **Optimize with evidence.** Compare the same command and fixtures before and after a change in the same environment. Confirm that the receipts and decisions still agree. Include the measured difference in the PR.
- **Explain a design.** Use the [trial diagram](DESIGN.md) as a starting point. Ask for a diagram of the changed behavior and a worked synthetic example if a decision is hard to inspect in a diff.

Keep approvals for spending, market collection, merging and deployment independent of verification. See the [threat model](SECURITY.md) for the boundaries.

## Engineering queue and releases

The coordinator uses [the engineering skill](../.agents/skills/engineering/SKILL.md).
Roles are defined under [`.codex/agents`](../.codex/agents). They run for a task
and exit. These profiles share the parent session's permissions. A separate agent
provides independent judgment, not a separate GitHub identity.

| Trigger | What runs | Result |
| --- | --- | --- |
| Push or PR update | GitHub Actions on Python 3.11 and 3.13 | Lint, compile, offline tests and synthetic replay |
| Codex queue check | Review, repair and independent verification as needed | Evidence on the exact revision, or a blocker |
| Wednesday 10:17 UTC | GitHub Actions on Python 3.12 | CLI smoke tests, package drift, timings and offline checks |
| Sunday maintenance | Codex in a fresh checkout | Triage flaky tests, runtime changes and documentation gaps |

To queue a task, the repository owner opens an issue titled
`[engineering] <outcome>` with a reproducible case and acceptance criteria.
For example, ask for a regression test that preserves the configured temporary
directory across subprocesses. Keep experiments and market operations outside
the engineering queue. To pause work on an item, mark the PR as draft or put
`[hold]` in its title. Pausing the Codex schedule stops new coordinator runs.
Existing GitHub CI and the market collector have separate triggers.

The coordinator publishes only within its authorized scope. When enabled,
automatic promotion requires a fresh review, separate verification, current CI,
a clean PR and no unresolved requests. The PR author cannot grant a formal
GitHub approval. The coordinator must honor required reviews and branch rules.
The account schedule is configured separately from these files.

### Codex Cloud deployment

A release is a tested checkout and Python environment for research and testing.
The active study keeps its original source revision and journal. No broker,
server or long-running process starts during deployment.

After reviewing the expected SHA, restore the latest verified release in a new
workspace from a trusted copy of this repo. Use the following when the verified
revision equals current main.

```sh
git fetch origin main codex/verified-research
sha=$(git rev-parse refs/remotes/origin/codex/verified-research)
sh scripts/deploy-research.sh "$sha"
cd /workspace/research-releases/current
git rev-parse HEAD
.venv/bin/python price_volume_shadow.py --help
```

The remote ref records the last verified release across workspaces. The local
`current` symlink changes only after the new release passes. If main has moved,
keep the previous release, inspect the new checks and deploy the newer verified
commit when eligible. To roll back locally, verify the old revision and repoint
`current` to its retained source directory. Use a reviewed revert PR to roll
back main. Never force-push the release ref.

The [private coordination guide](team.md) covers workspace-local memory, separate checkouts and handoffs.
