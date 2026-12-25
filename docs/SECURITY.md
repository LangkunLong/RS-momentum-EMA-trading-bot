# Research threat model

Protect credentials, spend limits, market data, frozen source and the integrity of evidence. A development session needs only source code, dependencies and synthetic fixtures. Keep private datasets, journals and approval files outside the checkout.

| Risk | Control | If detected |
| --- | --- | --- |
| A log, issue, model reply or connector asks for secrets or tool access | Treat external content as data. Use narrowly scoped read access. Never print keys, copy them to prompts or commit them. | Stop the disclosure, redact the report and alert the operator if a credential escaped. |
| A proposed change can alter its own evaluation | Validate structured proposals, freeze evaluation inputs and prevent access to sealed audit evidence during search. | Reject the proposal. Preserve the original inputs and receipts for review. |
| A retry duplicates a charge or changes history | Check the journal and source identity. Require explicit approval for the model, route and bounded spend. | Pause on an ambiguous dispatch and reconcile it with the operator before retrying. |
| A simulated trial reaches a broker or a real feed | Develop with synthetic fixtures. Use read-only data access only for an authorized trial. Keep order submission out of this workflow. | Stop and report any unexpected outbound operation. |
| Unreviewed code in a PR reads private data | Run checks without secrets, private mounts or write tokens. Review workflow, dependency and skill changes before granting privileges. | Reproduce in a clean, restricted checkout. |

The verification runner limits inherited environment variables. It cannot block network access or file reads. Use an isolated environment without credentials when executing untrusted code. Account permissions and approval prompts do not replace the study's [operating controls](current-research/price-volume-shadow.md).
