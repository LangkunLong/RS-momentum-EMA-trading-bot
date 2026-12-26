# Adaptive Trading Research System

An autonomous, continually adapting trading research system that learns from market observations, conducts controlled experiments, and improves both its trading strategies and its research methodology over time.

[Research architecture](#target-system-architecture) · [Setup and offline checks](#setup-and-offline-checks) · [Dot engineering workspace](#dot-engineering-workspace)

## Project goal

The ultimate objective is to operate on **newly arriving live market data**: identify changing market conditions, generate falsifiable hypotheses, evaluate candidate strategy changes, learn from both successes and failures, and improve the research process itself.

Historical data is our reproducible experimental testbed for validating the research and recursive improvement system, not the final optimization target. The goal is to develop a research process that generalizes to new market conditions rather than a strategy optimized permanently for a past historical period.

The trading bot is the first real-world application of a broader autonomous systems optimization initiative. We favor leveraging existing open-source tools, model-agnostic interfaces, and proven optimization techniques over duplicating existing frameworks. The [parent roadmap (#174)](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/174) is the source of truth for project objectives, milestones, and scope.

## Working premise

Build the smallest working autonomous loop: observe → hypothesize → experiment → measure → learn → improve → repeat on new evidence. The trading bot is the first application, not a mandate to build a general trading framework. Use existing infrastructure and suitable open-source tools, validate one incremental capability at a time, and extend only in response to observed blockers. Historical data is an engineering testbed; prioritize getting the full workflow operating on newly arriving market data.

## What adapts, and what remains trustworthy

The system must ultimately be able to **discover and revise its own trading strategies, research methods, and risk–return decision policies** as new evidence arrives. The current price/volume grammar, P0 strategy, and M1 requirement of no worse drawdown than P0 are initial experimental controls, not permanent definitions of the best strategy.

- **Adaptive:** strategy parameters and, in later stages, indicators, entry/exit mechanisms and other strategy rules; researcher instructions, evidence use and search methods; eventually, proposals for alternative objective profiles that express different risk–return trade-offs, including condition-dependent policies.
- **Independently controlled:** causal simulation, metric definitions, data identity, experiment budgets, sealed audit evidence, and deployment safety limits. Keep objective/fitness versions explicit and frozen within each comparable campaign. The agent may propose a different objective, but must not alter the test by which its current performance or promotion is judged.
- **Validate objective changes separately:** compare candidate objective profiles using common raw receipts when compatible, or matched new experiments; predeclare independent prospective acceptance criteria, report return/risk/cost trade-offs and uncertainty, and accept a new profile only through an independently governed decision. Do not assume minimum drawdown or maximum return is universally optimal.

#179 establishes the versioned evaluation boundary using the existing M1 profile; it does not implement objective discovery or changing risk policy. Later work under #174 will scope objective adaptation separately from broader strategy representation, researcher optimization and deployment.

## Target system architecture

The system has two nested research loops and a separately controlled application/acceptance path. The diagram describes the **intended architecture**, not a claim that every component is operational or validated.

```mermaid
flowchart TB
    DATA["Market data<br/>Historical testbed / prospective observations #189"]
    P0["Incumbent strategy<br/>P0 initially"]

    subgraph INNER["INNER LOOP — strategy research · M1 (#168) and bounded episodes (#179)"]
        R["Research agent<br/>A0 or revised instructions + notes<br/>Model via OpenRouter"]
        H["Hypothesis + controlled strategy change"]
        T["Validated candidate strategy<br/>Breakout; opt-in EMA development #182"]
        B["Deterministic backtest engine<br/>Returns, drawdown, trades, costs"]
        S["Strategy evaluation · #177 / #179<br/>Versioned objective profile; M1 initially"]
        J["Experiment journal + diagnostics · #171<br/>Receipts, predictions, outcomes, usage"]
        C["Persistent memory + context · #171<br/>Retrieve relevant evidence within budget"]
        R --> H --> T --> B --> S
        B -->|raw receipts| J
        S -->|scored outcomes| J
        J --> C -->|evidence for next hypothesis| R
    end

    subgraph OUTER["OUTER LOOP — optional researcher improvement"]
        F["Researcher evaluation / fitness · #178<br/>Score a research episode + resources"]
        O["Researcher optimization · #172<br/>Custom M1 revision search vs GEPA"]
        A["Independent researcher acceptance<br/>Freeze accepted version or retain incumbent"]
        F --> O
        O -->|finalist| A
    end

    DATA -->|authorized observations| B
    DATA --> C
    P0 -->|reference policy| H
    J -->|eligible episode evidence| F
    O -->|candidate instructions + notes| R
    A -->|accepted researcher version| R

    subgraph OBJ["FUTURE — objective-policy research · #174"]
        Q["Propose alternative risk–return objectives"]
        U["Independent objective qualification<br/>Common evidence + frozen acceptance criteria"]
        Q --> U
    end
    R -.->|objective hypotheses| Q
    U -.->|approved profile for later campaign| S
    U -.->|matched episode protocol| F

    subgraph APP["APPLICATION — independent adaptation · #174"]
        V["Strategy validation<br/>Independent prospective evidence, risk + costs"]
        P["Paper trading<br/>Planned; separately authorized"]
        V -.->|after separate approval| P
    end

    S -->|candidate evidence| V
    V -.->|accepted strategy only| P0
```

- **Inner loop:** the researcher experiments on the strategy. The backtester measures what happened; strategy evaluation (#177) scores the individual outcome. Diagnostics and memory (#171) inform the next hypothesis.
- **Outer loop:** researcher evaluation (#178) measures how well an instruction/notes candidate conducts a research episode. M1's custom revision mechanism or GEPA (#172) searches for better researchers using that fitness signal. Researcher revision acceptance is separate from strategy acceptance.
- **Application:** the independent validation gate (#174) governs strategy changes and prospective deployment. Historical data is an engineering testbed; new market observations are the eventual source of continual adaptation. Dotted arrows denote planned, separately governed objective qualification, promotion or deployment, not current automated capabilities.

The deterministic measurement engine, underlying data, active objective/fitness profile, independent validation and resource limits are controller-owned. Neither the researcher nor GEPA may change the active evaluation contract during a campaign or access sealed audit evidence. Alternative objective policies are research candidates, not authority to change the benchmark or deployment limits. Independent validation traces are not fed back into optimization. No automatic live-capital deployment is implied.

## Target research loop

1. Observe point-in-time market data and relevant historical experimental evidence.
2. Formulate a concrete hypothesis and design a controlled experiment.
3. Execute the experiment using an independently controlled evaluator.
4. Analyze results, including failures, uncertainty, and actionable diagnostic feedback.
5. Refine subsequent hypotheses and, when evidence supports it, improve the research policy; future objective-policy research can propose different risk–return trade-offs for separately governed qualification.
6. Independently validate candidate strategy changes against the incumbent before any promotion.
7. Repeat as new market evidence becomes available, under explicit resource and risk constraints.

## Roadmap

| Milestone / workstream | Status and next action |
| --- | --- |
| [#168: Establish a functioning research loop (M1)](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/168) | **Closed — engineering completed.** Independent frozen-evidence review remains unverified. |
| [#173: Simplify the active repository](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/173) | **Closed — completed** |
| [#171: Diagnostics, memory and context](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/171) | **Closed — engineering and feasibility completed.** Memory reuse/restart shown; efficiency advantage unproven. |
| [#177: Strategy scoring and risk-aware evaluation](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/177) | **Closed — [research completed](docs/current-research/strategy-scoring-177/README.md)**; receipt-only feedback integrated in #179 |
| [#178: Researcher evaluation and fitness](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/178) | **Closed — [research completed](docs/current-research/researcher-evaluation.md)**; four paired A0 replications tied. Episode measurement integrated in #179 |
| [#179: Integrated inner-loop researcher](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/179) | **Closed — Stage 1 complete.** Shared fixed-P0 and multi-step runner, versioned evaluation, deterministic replay and a completed A0 smoke test. Autonomous chaining remains unexercised |
| [#172: Researcher optimization (GEPA vs M1)](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/172) | [Historical search and GEPA recovery completed](docs/current-research/recursive-researchers-172.md#historical-result-and-gepa-recovery). **Closed — integration and historical pilot completed.** Both optimizers retained A0; independent efficacy not demonstrated. Revisit only if justified. |
| [#181 / #182: Incremental strategy discovery](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/182) | **Closed — completed.** Opt-in EMA entry added to the development runner. A0 voluntarily investigated EMA and made a fresh receipt-informed follow-up; no positive eligible gain. [Results](docs/current-research/alternative-entry-182.md) |
| Adaptive objective / risk–return policy research (#174) | Future separately scoped work: propose and independently qualify versioned objective policies on common evidence; preserve external deployment limits |
| [#189: Prospective research cycle](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/189) | **Active — next step.** Extend the existing [read-only shadow workflow](docs/current-research/price-volume-shadow.md) minimally for EMA, preregister one experiment and use the settled fresh-market receipts to formulate the next experiment. Ongoing adaptation/independent promotion unproven. |
| Independently validated paper-trading integration | Planned; separately authorized |
| Reusable autonomous systems optimization framework | Planned after end-to-end evidence; second non-trading test environment where justified |

## Next step: one prospective research cycle ([#189](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/189))

**Only active task:** minimally extend the existing shadow workflow for opt-in EMA, validate it offline, prepare a separately approved prospective plan, and conduct one read-only experiment against P0 and a seeded control on newly arriving market observations. Use its settled receipts to formulate the next nonoverlapping experiment. Keep A0, current objective profile and original simulator economics frozen initially. No new indicators, full strategy DSL, more GEPA trials, memory redesign, paid inference or live/paper orders without separate review.

Phase 2 (#181/#182) is closed: all 180 original strategy/scenario receipts matched, the new development path was deterministic, and the approved four-call synthetic smoke demonstrated voluntary EMA selection and a measured follow-up ($0.017993). Both arms earned zero eligible gain; autonomous EMA-parent chaining and forward-market improvement remain unproven. [Reproduce the result](docs/current-research/alternative-entry-182.md). #183–#187 remain closed as deferred, not delivered; revisit only for a measured blocker.

**Design decision:** the research infrastructure is sufficient for an initial fresh-market test. Keep working components; prioritize the observe → hypothesize → measure → learn → repeat loop. Broaden strategies, optimize the researcher or qualify alternate objective policies only in response to evidence. Independent acceptance, unattended operations, paper deployment and framework extraction remain separate future decisions.

**Phase 1 is closed as engineering and bounded experiment work.** Independent M1 receipt/audit custody review, memory efficiency and ambiguous-provider recovery, and independent researcher improvement are deferred evidence/operational gates in [#174](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/174), not completed scientific claims. The next prospective experiment uses an authorized existing feed and keeps A0 and the current objective profile fixed initially. Objective-policy adaptation, prospective strategy acceptance and paper/live operation remain separate. No paid inference authorized by the roadmap.

## Current implementation

M1 is a working, bounded historical research loop: a deterministic price/volume evaluator, a single research controller, an approved OpenRouter model transport, and an append-only SQLite campaign journal. A real model-authored campaign demonstrated hypothesis generation, experimental evaluation, and feedback-informed refinement. The attempted revision of the research policy was rejected, so the original researcher (A0) remains the baseline. Sustained researcher self-improvement, live-market adaptation, and trading performance that generalizes have not yet been demonstrated.

The forward workflow freezes the cohort, market feed, and prospective window. With `"alternative_entry": true`, frozen A0 can propose #182's EMA crossover or a breakout parameter change. The deterministic evaluator compares the candidate with P0 and a seeded control. A0 can use receipt-linked diagnostics from the preceding settled trial to propose the next experiment. See the [#189 plan and operating commands](docs/current-research/price-volume-shadow.md). Research memory (#171) and researcher self-improvement (#172) remain separate workstreams. The deterministic cross-session memory adapter and multi-generation GEPA adapter are both merged; meaningful researcher improvement has not been established.

The [M1 closeout](docs/current-research/m1-closeout.md) records what the historical campaign established and its limits. Its frozen campaign source is [`70d4b1d8d362ecc8c1178373b34faf3795407492`](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/tree/70d4b1d8d362ecc8c1178373b34faf3795407492); the retrospective complete-bar ticker selection limits conclusions about performance or researcher improvement. See the [operating guide](docs/current-research/m1-operation.md) for the chronology, contracts, approvals, and evidence requirements. The [design](docs/current-research/price-volume-m1-spec.md) and [implementation plan](docs/current-research/price-volume-m1-implementation-plan.md) are historical documents and may describe superseded arrangements.

The #179 Stage 1 runner supports fixed-P0 and multi-step price/volume experiments on a frozen development panel. Both modes use the same raw receipt evaluator, diagnostics, versioned scoring profiles and bounded journal. The synthetic comparison demonstrated a two-change improvement. The real-model arms tied on eligible M1 gain and A0 stayed on P0. [Episode guide and smoke results](docs/current-research/inner-loop-179.md)

The #172 comparison runs frozen A0 and revised researcher artifacts through that same episode runner. M1 and GEPA use a frozen, task-matched conventional search distribution to rank candidate researchers. Independent evaluation uses the achieved-discovery endpoint and separately authorized data after the researchers are frozen. [Recursive comparison protocol](docs/current-research/recursive-researchers-172.md)

## Setup and offline checks

For Codex Cloud, see the [project workflow](docs/cloud-development.md). From the repository root in a trusted checkout, prepare Python 3.11 or newer and run the offline checks.

```sh
sh scripts/setup-codex.sh
.venv/bin/python -m scripts.verify
```

The setup script creates or reuses `.venv` and installs the same dependencies as the CI test job, including GEPA. The verifier runs Ruff, compilation, the offline test suite and two matching synthetic M1 campaigns. It removes the temporary demo files on exit. To set up manually and run individual checks, use the following commands.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt '.[gepa]'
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

The offline policy-selection arena lives in `core/selection/arena.py`. The
`core.research_arena` import and `python -m scripts.research_arena_demo` command
remain available.

For new code, add a folder when there is real code to put in it:

- `core/indicators/`: reusable calculations over observations available at the decision time.
- `core/strategies/<family>/`: entry, exit and filter rules; no fill or cost logic.
- `core/selection/`: methods that choose among existing policies, separate from the policies themselves.
- `core/evaluation/`: causal simulation, fills, costs and scoring.
- `core/data/`: data loading and point-in-time validation.
- `core/research/`: experiment orchestration, feedback and optimization.

The existing modules below stay at their current paths. Keep CLI entry points
stable and do not move source files pinned by study receipts as part of routine
folder cleanup.

- `price_volume_research.py`: data, legacy campaign and bounded episode CLI.
- `core/price_volume_agents.py`: campaign journal, validation and evidence lineage.
- `core/price_volume_episodes.py` and `core/price_volume_evaluation.py`: bounded episodes and versioned receipt scoring.
- `core/price_volume_research.py` and `core/backtest_fills.py`: data verification, causal evaluator and fill costs; the existing strategy utility and researcher score are in `core/price_volume_research.py` (#177 / #178).
- `core/price_volume_feedback.py`, `core/price_volume_feedback_memory.py`, and `core/price_volume_feedback_report.py`: receipt-linked feedback studies and persistent memory (#171).
- `core/price_volume_gepa.py`: native GEPA adapter and original two-proposal comparison (#172).
- `core/price_volume_fitness.py`, `core/price_volume_optimization.py`, and `scripts/researcher_comparison.py`: task-matched reference fitness and the shared-runner M1/GEPA comparison (#172).
- `core/price_volume_model.py`: bounded OpenRouter and OpenAI transports.
- `price_volume_shadow.py`: prepare the evidence, preregister one proposal, collect observations, simulate, and inspect results.
- `scripts/`: complete-bar derivation and offline scripted demonstration.
- [Offline research replay and paper-trace prototype](docs/research-replay.md): read-only synthetic evidence dashboard and receipt-linkage checks (#198).
- `tests/`: synthetic fixtures and M1 evaluator, controller and dataset-builder tests.

Git does not preserve external datasets or journals; their custody and backups must be verified separately. The frozen campaign source and historical tracked materials remain available in Git history.

---

## Dot engineering workspace

Dot is the single point of contact for engineering. Dot coordinates five specialist
roles on a separate cloud computer with its own copy of the public repository,
Python environment and private task board. The team can work in the background
without opening a chat. The trading system and the market collector run separately.

### What starts work?

| Trigger | What Dot checks |
| --- | --- |
| GitHub pull request event | When a PR into `main` becomes ready, changes commits or receives a review or comment, check the latest revision for work that needs attention. |
| Hourly check | Look for missed work, changes to `main`, failed or retried automated checks, and new owner-created `[engineering]` issues. Read updates on [#174](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/174) and [#189](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/189) without collecting data. |
| Direct request | Give Dot the outcome and how to tell when it is done. Dot chooses the specialists needed. |

The first two triggers are account automations. They check for changes and skip
duplicates, drafts, holds and stale revisions. The hourly check can catch a missed
event. Cloning this repository does not install the automations.

### How the team works

```mermaid
flowchart TB
    PR["GitHub PR event"] --> D
    H["Hourly check"] --> D
    U["Your request"] --> D
    subgraph Cloud["Dot's private cloud workspace"]
        D["Dot · Chief of Staff"] <--> B[("Private task board")]
        D <--> J["Jenny · Operations"]
        J <--> T["Theo · Design"]
        J <--> A["Ada · Engineering"]
        J <--> K["Kit · Lookups"]
        J <--> V["Vera · Quality"]
        V <--> R["Fresh diff reviewer"]
        V <--> X["Fresh test verifier"]
    end
    D --> P["Private Activity"]
    D <-->|"Authorized changes and check results"| G["GitHub · Issues, PRs and CI"]
```

| Role | Responsibility | What comes back to Dot |
| --- | --- | --- |
| **Dot** · Chief of Staff | Defines success, delegates, checks evidence and handles authorized GitHub writes. | A result in Activity or a question for the owner. |
| **Jenny** · Operations Lead | Checks the queue, current commit, duplicates and blockers. | The next owner and a specific action. |
| **Theo** · Research Architect | Reviews designs and existing study evidence. | Acceptance criteria and open questions. |
| **Ada** · Software Engineer | Reproduces a problem offline and makes the smallest testable fix. | A patch and synthetic regression results. |
| **Kit** · General Desk | Handles lookups and drafts. | Sources and a short answer. |
| **Vera** · Quality Lead | Compares independent review and test results for the same base and head commits. | A pass, a reproducible defect or a missing check. |

For example, if a PR changes a test, Jenny checks which commit is current.
Vera requests two temporary workers. One inspects the diff. The other independently
tests a trusted candidate with a case that should fail and a control that should
pass. Neither sees the other's verdict. If Ada fixes a defect, the new commit
needs both checks again. GitHub Actions runs its own tests separately.

### What the team remembers

- **Roles persist between assignments.** A fresh worker gets the role, objective,
  relevant revision, acceptance criteria, evidence and next action. It can pick up
  work without replaying the owner's chat or keeping six processes running.
- **The private board connects assignments.** A local SQLite database records
  owners, claims, decisions, handoffs and review evidence. Each role's worktree
  has an adjacent `memory.json` with up to 30 recent events involving that role,
  excluding claims. Workers share machine permissions.
- **Review starts fresh.** The board retains verdicts and evidence for the reviewed
  commits. New reviewers start without earlier conclusions. This does not guarantee
  deletion of a temporary worker's session by the hosting platform.
- **GitHub holds the public record.** Issues, patches, reviews and CI results
  survive a workspace reset. Private board history can be lost. Dot and Codex Cloud
  do not share a filesystem, board, chat history or credentials.

Routine updates stay in **Activity**. Dot contacts the owner when recovery fails,
a deadline is at risk or a decision is needed. Only eligible engineering changes
can proceed through [review and release checks](docs/cloud-development.md#engineering-queue-and-releases).
Those checks never authorize trades, market collection or changes to pinned trials.

See the [board and handoff guide](docs/team.md) for claims, retries and recovery.
