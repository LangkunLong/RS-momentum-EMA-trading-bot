# Price/volume research

This repository contains the M1 bounded historical research loop: a deterministic price/volume evaluator, a single research controller, model transports, and an append-only SQLite campaign journal. It performs historical simulation; it does not place broker orders. The frozen M1 selection and audit rules remain unchanged. The next research work is [diagnostic feedback and evidence-driven prompts](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/171) and [a GEPA feasibility comparison](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172).

The [M1 closeout](docs/current-research/m1-closeout.md) records what the historical campaign established and its limits. Its frozen campaign source is [`70d4b1d8d362ecc8c1178373b34faf3795407492`](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/tree/70d4b1d8d362ecc8c1178373b34faf3795407492); the retrospective complete-bar ticker selection limits conclusions about performance or researcher improvement. See the [operating guide](docs/current-research/m1-operation.md) for the chronology, contracts, approvals, and evidence requirements. The [design](docs/current-research/price-volume-m1-spec.md) and [implementation plan](docs/current-research/price-volume-m1-implementation-plan.md) are historical documents and may describe superseded arrangements.

## Setup and offline checks

Use Python 3.11 or newer. Create a virtual environment and install dependencies:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q --no-cov -m 'not integration'
python -m ruff check .
python -m compileall -q core scripts tests price_volume_research.py
python price_volume_research.py --help
```

On Windows, activate with `.venv\Scripts\Activate.ps1`. `requirements-lock.txt` records the pinned reference dependency set; use `python -m pip install -r requirements-lock.txt` when reproducing that environment and record the actual Python and package versions. The scripted end-to-end demonstration uses synthetic data, makes no model calls, and requires a new output directory outside the checkout:

```sh
python -m scripts.m1_offline_demo --output /absolute/path/to/new-m1-demo
```

## Data and research commands

M1 reads an existing data bundle containing `pit_bundle.sqlite3`, `bundle_manifest.json`, `prices_provenance.json`, and `pit_price_identity_map.csv`. These market inputs and campaign journals are retained outside Git. Inspect a bundle without inference:

```sh
python price_volume_research.py inspect --data-root /absolute/path/to/bundle
```

The approved historical complete-bar v2 database SHA-256 is `8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d`; its manifest SHA-256 is `0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc`. The published identities do not establish that a local copy or backup is available. The builder derives a complete-bar bundle from a saved source into a **new** directory; its receipt records identities and decisions:

```sh
python scripts/build_complete_bar_dataset.py --source /absolute/path/to/source --output /absolute/path/to/new-bundle
```

Use `prepare` to create a separate pre-audit prefix; see the [operating guide](docs/current-research/m1-operation.md) for retrospective-input restrictions and the complete `prepare`, `run`, `resume`, `audit`, and `report` commands. Real model dispatch requires a separately approved model, provider route and bounded budget. Set the appropriate OpenRouter or OpenAI environment variable only for authorized calls; `.env.example` is illustrative and is not loaded automatically. Never overwrite original bundles or campaign directories, resume a frozen campaign under changed source/runtime, or expose audit inputs to optimization.

## Repository map

- `price_volume_research.py`: inspect, prepare, run, resume, audit and report CLI.
- `core/price_volume_agents.py`: controller, campaign journal, validation and evidence lineage.
- `core/price_volume_research.py` and `core/backtest_fills.py`: data verification, causal evaluator and fill costs.
- `core/price_volume_model.py`: bounded OpenRouter and OpenAI transports.
- `scripts/`: complete-bar derivation and offline scripted demonstration.
- `tests/`: synthetic fixtures and M1 evaluator, controller and dataset-builder tests.

The pre-cleanup legacy source and tracked historical research are available at the [preserved snapshot](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/tree/archive/pre-cleanup-issue-173-9e6d6da). Git does not preserve external datasets or journals; their custody and backups must be verified separately.
