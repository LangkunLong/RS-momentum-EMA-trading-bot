# Bounded forward shadow trial

This workflow timestamps one prediction before its first market session, captures each finalized daily observation, and simulates the frozen incumbent, one proposed change and one seeded legal-neighbor control. The existing M1 evaluator runs base and stressed costs. A0 can use deterministic diagnostics linked to the preceding trial's receipts to propose the next experiment. The shadow workflow uses read-only market data and simulated fills. [Parent roadmap #174](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/174)

## Current scope and next step

The existing forward workflow uses the legacy breakout proposal contract. [#182's EMA extension](alternative-entry-182.md) is implemented in opt-in development episodes only. [#189](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/189) is the sole next work package: minimally enable the same EMA-or-breakout choice in forward proposals, verify the path offline, then prepare one separately approved prospective trial and receipt-informed next hypothesis. The commands below describe the currently implemented legacy workflow; do not assume EMA is accepted here yet. No real/paper orders or new inference authorization.

## Operating path

An approved Alpaca trial uses the exchange calendar and split-adjusted IEX daily bars for SPY and a fixed cohort of up to 20 equities. It captures 220 complete warmup sessions and freezes the next 20 sessions. The earliest capture is 30 minutes after the calendar close, including early closes. Every captured session is written to the journal with its intake time and lag after close.

For an A0 trial, the plan needs an integer `search_seed`. Preparation seals the warmup bars, fixed cohort, prospective dates, and exact A0 request in a new journal. The model step requires a separately approved OpenRouter model, route, and budget. The proposal uses M1's validated hypothesis schema and must return before the first session opens. Collection and simulation start only after the proposal is registered.

```sh
python price_volume_shadow.py prepare-alpaca --plan "$plan" --symbols SYMBOL1 SYMBOL2 --output "$trial"
python price_volume_shadow.py request --output "$trial"
python price_volume_shadow.py propose --approval "$approval" --output "$trial"
python price_volume_shadow.py collect-alpaca --output "$trial" --settle
python price_volume_shadow.py report --output "$trial"
```

Call `collect-alpaca` after each session's finalization delay. The optional `--settle` flag runs the simulation as soon as the window is complete. For a follow-up, pass `--previous "$trial"` and use a new output directory. The prior trial must be settled, end before the new window and use the same cohort and feed. The exact request contains the measured verdict, receipt hashes, candidate-minus-P0 deltas and paired diagnostic details that fit M1's 16 KiB request cap. A0 must cite the supplied feedback ID, acknowledge the measured verdict, and propose a different candidate. Only the supplied preceding trial is used. General research memory (#171) and researcher self-improvement (#172) are separate workstreams.

For saved inputs, `prepare` takes a plan containing `sessions` and a `--warmup` JSON file. Each session declares `date`, `open`, and `close`, with timezone-aware times. The warmup file contains `source`, `captured_at` and `observations`. Each observation contains `date` and `bars`, whose entries contain `ticker`, `open`, `high`, `low`, `close`, and `volume`. `observe` takes one JSON observation with an additional matching `source` field. `settle` runs independently once the entire window has been recorded.

Use `register` for an operator-authored proposal with saved inputs, or `start-alpaca` to register one with market data. Include `change`, `evidence_ids`, and `prediction` in the plan alongside the seed. The first proposal uses evidence ID `warmup` and a JSON null `prior_verdict`. A follow-up uses the preceding feedback ID and measured verdict.

Missing symbols are journaled and the session waits for a complete observation. Later dates cannot skip that gap, and a captured session cannot be replaced. Settlement requires the registered evaluator source. Incomplete comparisons, flagged price discontinuities or insufficient closed trades produce an inconclusive verdict. The first trial's results describe one fixed cohort and window. The capture-time records distinguish timely captures from backfills. Provider split adjustments may revise older bars, so corporate-action and data coverage remain part of the evaluation review.
