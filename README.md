# Issue 189 journal checkpoints

This branch holds checkpoint artifacts for the prospective simulation. The restore drill is encrypted and uses synthetic fixture data.

The raw journal for the December 24–January 25 trial is in `2026-12-24/`. The directory includes the SHA-256 checksum, pinned source commit, preregistration, and metered budget. The user approved publishing these artifacts.

Use a clean clone of this branch and the source checkout pinned in `2026-12-24/source-commit.txt`. From the source checkout, run `.venv/bin/python /path/to/backup-clone/collect-189.py "$PWD"`. The runner uses only the existing read-only Alpaca collector and simulator. It checks the saved journal and date, reserves one attempt before each data read, backs up new journal events, and settles after 20 timely captures. The collection slot opens 30 minutes after the exchange close and closes 60 minutes after it. A retry is eligible at close plus 45 minutes. A missed capture stops the trial.

After all 20 sessions settle successfully, use the pinned source checkout's Python to run `followup-189.py <source-checkout>` from a fresh backup clone. It verifies the 20 timely captures, the settled receipts, the scheduled January 26–February 23 window, and the total cost cap before publishing a single dispatch reservation. A reservation already present prevents another call. The follow-up ends at preregistration.
