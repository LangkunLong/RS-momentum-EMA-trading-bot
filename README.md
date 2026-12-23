# Adaptive Trading Research System

An autonomous, continually adapting trading research system that learns from market observations, conducts controlled experiments, and improves both its trading strategies and its research methodology over time.

## Project goal

The ultimate objective is to operate on **newly arriving live market data**: identify changing market conditions, generate falsifiable hypotheses, evaluate candidate strategy changes, learn from both successes and failures, and improve the research process itself.

Historical data is our reproducible experimental testbed for validating the research and recursive improvement system, not the final optimization target. The goal is to develop a research process that generalizes to new market conditions rather than a strategy optimized permanently for a past historical period.

The trading bot is the first real-world application of a broader autonomous systems optimization initiative. We favor leveraging existing open-source tools, model-agnostic interfaces, and proven optimization techniques over duplicating existing frameworks. The [parent roadmap (#174)](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/174) is the source of truth for project objectives, milestones, and scope.

## Target research loop

1. Observe point-in-time market data and relevant historical experimental evidence.
2. Formulate a concrete hypothesis and design a controlled experiment.
3. Execute the experiment using an independently controlled evaluator.
4. Analyze results, including failures, uncertainty, and actionable diagnostic feedback.
5. Refine subsequent hypotheses and, when evidence supports it, improve the research policy.
6. Independently validate candidate strategy changes against the incumbent before any promotion.
7. Repeat as new market evidence becomes available, under explicit resource and risk constraints.

## Roadmap

| Milestone | Status |
| --- | --- |
| [#168: Establish a functioning research loop (M1)](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/168) | Operational; independent acceptance review pending |
| [#171: Improve experimental diagnostics and evidence-driven research](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/171) | Feedback baseline merged; broader retrieval remains open |
| [#172: Evaluate GEPA for researcher optimization](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172) | [Paused after historical evaluation](docs/current-research/gepa-comparison.md#historical-results-and-pause) |
| [#173: Simplify the active repository](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/173) | Cleanup merged |
| Broader research capabilities and long-horizon context | Planned |
| [Forward-market research](docs/current-research/price-volume-shadow.md) | Bounded observation and simulation with frozen A0 |
| Independently validated paper-trading integration | Planned |
| Reusable optimization components and a second application | Planned, where justified by evidence |

## Current implementation

M1 is a working, bounded historical research loop: a deterministic price/volume evaluator, a single research controller, an approved OpenRouter model transport, and an append-only SQLite campaign journal. A real model-authored campaign demonstrated hypothesis generation, experimental evaluation, and feedback-informed refinement. The attempted revision of the research policy was rejected, so the original researcher (A0) remains the baseline. Sustained researcher self-improvement, live-market adaptation, and trading performance that generalizes have not yet been demonstrated.

The forward workflow freezes the cohort, market feed, and prospective window. It uses M1's frozen A0 to propose one policy change and the deterministic evaluator to compare it with P0 and a seeded control. A follow-up can use receipt-linked diagnostics from the preceding settled trial. Research memory (#171) and researcher self-improvement (#172) remain separate workstreams.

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
- `price_volume_shadow.py`: prepare the evidence, preregister one proposal, collect observations, simulate, and inspect results.
- `scripts/`: complete-bar derivation and offline scripted demonstration.
- `tests/`: synthetic fixtures and M1 evaluator, controller and dataset-builder tests.

Git does not preserve external datasets or journals; their custody and backups must be verified separately. The frozen campaign source and historical tracked materials remain available in Git history.
