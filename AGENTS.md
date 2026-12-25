# Adaptive trading research

Start with the requested outcome and the [repository map](README.md#repository-map). Check [product priorities](docs/PRODUCT.md), [trial design](docs/DESIGN.md) and the [threat model](docs/SECURITY.md) when deciding what a change should preserve. Use the linked roadmap and relevant GitHub issue for current scope when available.

## Working in this repository

- Default to offline development with synthetic fixtures. Do not use provider credentials, collect real observations, start paid inference, resume external campaigns or place orders as part of setup, verification or maintenance.
- Preserve frozen inputs, source identity, costs, scoring, audit separation and append-only journals. Keep datasets and experiment outputs outside Git. Check the [operating guide](docs/current-research/price-volume-shadow.md) before any separately authorized trial.
- Use Python 3.11+ with the [development dependencies](README.md#setup-and-offline-checks). Run the focused tests while iterating. For example, use `python -m pytest -q --no-cov tests/test_price_volume_shadow.py` for the forward workflow.
- Use the `verify` skill for end-to-end verification. Its command is `python -m scripts.verify` in the activated environment. Report failures, skipped checks and any unverified behavior. Distinguish synthetic evidence from real observations.

## Review guidelines

Prioritize look-ahead bias, changed fill timing, inconsistent costs, invalid receipt lineage, duplicate dispatches and accidental network access. For a defect, cite the file and line, a concrete triggering case and the expected consequence. Reproduce it offline when possible. Keep study approvals and deployment decisions separate from code review.

## Engineering team

For orchestrated engineering runs use the `engineering` skill. The coordinator
assigns implementation, independent diff review and independent verification
to separate agents. Use the architect for design decisions. Trust only the
reviewed main version of role definitions. A PR cannot authorize its own merge.
Keep the engineering queue and its release environment separate from study jobs.
