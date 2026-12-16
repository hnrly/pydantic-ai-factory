# Investment Memo Factory

An AI-native VC diligence factory that turns inbound `DealPitch` signals into skeptical, partner-ready investment memos.

## What it demonstrates

- **`Signal` + `accept`**: `accept_deal_pitch` filters `DealPitch` signals into scoped `Goal`s and declines noise.
- **`Parallel`**: fans out `market_diligence` and `financial_diligence` concurrently before memo synthesis.
- **`ElephantGoldfish` + `VerificationBeforeCompletion`**: fresh skeptical reviewers challenge the memo while fresh verification evidence is required before completion.
- **Custom skill via `pydantic_ai_harness.Skills`**: loads `skills/diligence-memo/SKILL.md`.
- **Conditional `Checkpoint(when=...)`**: pauses for Investment Committee approval only on non-pass deals of `$1M+`.

## Run offline

```bash
uv run pytest tests/test_non_software_examples.py -k investment_memo
```
