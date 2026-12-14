# Support Escalation Factory

An AI support and churn-risk resolution factory that triages `SupportTicket` signals, routes high-ARR or high-churn-risk accounts to an executive save track, checks empathy via `HoldoutVerification`, and captures recurring lessons via `CompoundLearning`.

## What it demonstrates

- **`Signal` + `accept`**: `accept_support_ticket` converts `SupportTicket` signals into scoped resolution `Goal`s.
- **`Route`**: deterministic plain-code routing sends `high` churn-risk or `$50k+` ARR accounts to `executive_save` and others to `standard_resolution`.
- **`HoldoutVerification` + `CompoundLearning`**: hidden holdout checks verify empathy policy outside the agent's context while `CompoundLearning` archives resolution lessons.
- **Custom skill via `pydantic_ai_harness.Skills`**: loads `skills/empathy-resolution/SKILL.md`.
- **Conditional `Checkpoint(when=...)`**: pauses for human CS approval only when `credit_usd > 500`.

## Run offline

```bash
uv run pytest tests/test_non_software_examples.py -k support_escalation
```
