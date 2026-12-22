# M1 closeout

M1 completed its operational milestone on the supplied historical data. The bounded research loop produced model-authored hypotheses, evaluated them with the existing backtester, used measured results to propose follow-ups and a researcher revision, and ran the audit after freezing the final researcher. The revision did not improve the selection score, so A0 remained in use. This closes the engineering milestone. Evidence of sustained researcher improvement remains a separate milestone. [M1 operating guide](m1-operation.md) · [Tracking issue #168](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/issues/168)

## Completed campaign

| Item | Recorded result |
| --- | --- |
| Model and route | Kimi K3.1 Pro snapshot `moonshotai/kimi-k3.1-pro-20261023` through OpenRouter on Wafer US |
| Campaign | 17 model dispatches and one revision generation. All 16 strategy proposals passed structural validation. The revision also passed validation. |
| Budget | $6.00 approved. $5.74464 reserved. OpenRouter reported $0.1931702736. |
| Dataset | Complete-bar S&P 500 v2. SQLite SHA-256 `8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d`. |
| Frozen campaign source | `70d4b1d` |
| Panels | Development in 2021–2022, selection in 2023–2024, and audit in 2025. Base and stress costs were 10 and 25 basis points per side. |
| Reproduction | The six P0 receipts matched the separate historical engineering replay. Re-running the supported sequential follow-up reproduced both scenario receipts byte for byte. Resuming reproduced the report with the dispatch count still at 17. |

The first A0 sequential proposal increased the volume multiplier from 1.50 to 1.75. Its predicted gain was at least one percentage point of CAGR in both scenarios. Measured CAGR fell 0.55 points in the base scenario and 0.56 points under stress. Kimi cited the rejected receipt and instead tested a 30-session breakout window against the original 20-session rule with all other settings fixed. The measured CAGR differences were +3.91 and +3.72 points. These results apply to the development panel and the supplied roster.

Kimi drafted a revision using its development evidence. Both A0 and the candidate scored zero on selection. The candidate also used 6,251 selection tokens against the allowed 4,872.5. The controller retained A0. The final audit compared two samples of the same instruction set, and both scored zero. In the deterministic fixture campaign, an accepted revision did govern later research. In the model-authored historical campaign, the gate correctly retained the incumbent.

The complete-bar roster was selected using availability through December 2025. The prepared research input excluded audit-period records, and the audit requests received the frozen development packet. The retrospective roster selection still limits inference about the research policy or future market performance. This work was confined to simulation. Any promotion, broader strategy grammar, general-purpose framework, or live integration needs its own evidence and approval.

## Failures and corrections

- The first GPT-OSS attempt returned `inconclusive` in a field requiring JSON `null` for initial proposals. Its baseline failed structural validation. The controller now binds request-specific values in the output schema. A second GPT-OSS attempt produced valid requests before the model switch. Its last in-flight call timed out, leaving its charge unknown. Both attempts have separate journals. The original Codex CLI failure described in #170 remains unresolved.
- The Kimi run exposed a missing P0 summary in the sequential request packet. The backtester still used the correct P0 receipts and the follow-up received the measured predecessor. Commit `26aabea` restores the baseline summary for future runs. The frozen historical campaign was preserved and resumed on its original revision. [Original M1 implementation](https://github.com/LangkunLong/RS-momentum-EMA-trading-bot/pull/170)

## Evidence retained outside Git

The campaign directory is `/workspace/m1-kimi-historical` in the execution workspace. Use `price_volume_research.py report` to read the journal-derived report. The original data, journal, and provider request/response evidence stay in the workspace.

| File | SHA-256 |
| --- | --- |
| `report.json` | `ab0b18020578a489a3237cfa03db556a62034ee77aaebe2a78f9b6f58c6ae3d1` |
| `events.sqlite3` | `1feabd970d3ffcdb9026caafc60a78ae2c58d14b293e17ace08c9d9e0a4dc211` |
| `receipt-reproduction.json` | `4b9f278431236afa0ec29ef8c2f8df247cf23571082fc906e236ea5bb5bb008a` |

A separate policy-effectiveness study should use a point-in-time universe and multiple untouched market episodes, with a frozen rubric, paired baselines, and comparable resources. The M1 audit establishes the operation of the frozen review path on this input. The design and operating guide document the criteria for later work. [M1 design](price-volume-m1-spec.md) · [Evidence and acceptance](m1-operation.md#evidence-and-acceptance)
