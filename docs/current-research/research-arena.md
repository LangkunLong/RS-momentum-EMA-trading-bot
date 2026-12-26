# Offline research arena prototype

`python -m scripts.research_arena_demo --output /path/outside/checkout/arena`
runs a provider-free capability demonstration. It does not load historical
market inputs, invoke a researcher, or change the existing study or evaluator.

Each synthetic block commits every arm's policy and prediction before the
block opens. The assessor releases its pinned, complete per-policy base and
stress receipts only at the scheduled tick. A receipt released exactly at the
next decision cutoff is not yet usable. A decision cites only its actual prior
evidence. Replaying the same output verifies the journal and does not reread
settled receipts; missing or conflicting evidence stops settlement.

Both feedback arms use the same deterministic selector: choose the frozen
policy with the highest sum over the last *k* released stressed returns, or
cash if it has no positive score. Ties use the frozen policy order. The masked
view has the same policy choices and clock but no outcome values, availability
flags, digest, or outcome-derived metadata. Fixed P0, a seeded chooser over the
same alternatives, and cash are separate controls. All outcomes are evaluated
under both cost scenarios. The example uses *k*=1 for the simple direction
and delay checks.

The small fixtures check a usable signal, a null world, a reversal, and
delayed availability. A separate smoke uses the existing unchanged
price/volume evaluator for two generated OHLCV panels, P0 and EMA, under
both real backtest cost settings, with cash zero. That smoke premeasures
assessor-only receipts; selectors cannot access them before replay release.
The journal's logical ticks are not a secure clock or isolation boundary.

The outputs count switches and stress prediction misses and sum independent
panel returns in basis points. The panels reset portfolio state: these sums
are not compound returns, drawdown, live account P&L, or proof of adaptation in
market data. A later continuous-portfolio study needs explicit carry, turnover,
risk, and fill-cost accounting, a separately frozen design, and blinded data
custody. This baseline does not generate new strategies or validate AI
learning. Treat it as a control before testing representation, memory or
researcher changes.
