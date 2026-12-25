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
