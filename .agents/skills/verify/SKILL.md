---
name: verify
description: Verify changes to this research repository end to end using lint, compilation, offline tests and the reproducible synthetic M1 campaign. Use before handing off code or diagnosing CI failures.
---

Run from the repository root. Use the existing project environment or follow the setup in README.md, including the GEPA extra.

1. Run `.venv/bin/python -m scripts.verify` on Linux or macOS, or `.venv\Scripts\python.exe -m scripts.verify` on Windows. With an activated environment use `python -m scripts.verify`.
2. If a step fails, reproduce it in isolation. Fix the cause when the task permits edits, then rerun the whole command. Never substitute provider access, remove assertions or exclude failing tests to get a pass.
3. Report the Python version, test totals, skips, demo outcome and any remaining failure. The demo compares two synthetic campaigns and removes its temporary output. Its dispatch count represents scripted calls.

For a retained report, use the README's standalone demo command with a fresh output path outside the checkout.
