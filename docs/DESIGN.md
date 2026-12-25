# How a forward trial works

The shadow CLI in `price_volume_shadow.py` delegates to `core/price_volume_shadow.py`. The CLI accepts saved observations so that tests can exercise the research lifecycle offline.

```mermaid
flowchart LR
  W[Warmup and plan] --> P[Prepare journal]
  P --> R[Register prediction before open]
  R --> O[Record finalized observations in order]
  O --> S[Settle all three arms]
  S --> F[Verify receipts and compute feedback]
  F --> N[Prepare a new nonoverlapping trial]
```

| Decision | Implementation rule | Regression to catch |
| --- | --- | --- |
| What can the researcher see? | Freeze the plan, feed, cohort and warmup. Validate the proposed change against the allowed grammar. | A candidate sees a forward bar or changes multiple fields. |
| What happens after a restart? | Read the append-only journal in `core/price_volume_agents.py`. Preserve source identity, events and dispatch records. | A retry pays twice, replaces an observation or skips a gap. |
| How are outcomes compared? | Use the same evaluator in `core/price_volume_research.py` and fill rules in `core/backtest_fills.py` for P0, the candidate and the seeded control under base and stressed costs. | An entry uses the signal close as a fill or one arm gets different economics. |
| Which evidence can shape the next proposal? | Verify the preceding settled trial, source feed, cohort, window order and six receipt links. Supply bounded feedback. | A follow-up cites an unrelated trial or a tampered receipt. |

Start with `tests/test_price_volume_shadow.py` for these transitions. For historical campaigns, preserve the separate selection and sealed audit phases described in the [M1 operating guide](current-research/m1-operation.md). The synthetic M1 demo exercises historical replay. Shadow tests cover the forward path.
