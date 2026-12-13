# Compliance Review Reference Factory

A non-software reference factory built solely on the generic `pydantic-ai-factory` core and Pydantic AI, with zero imports from `pydantic-ai-factory-software` and zero core changes.

## Pipeline

1. **`assess`** — extracts policy findings and assigns a `risk_tier` (`low`, `medium`, `high`) using a Pydantic AI `Agent` and a deterministic gate verifying every required disclosure was checked.
2. **`review`** — verifies that no `blocking` compliance findings remain before sign-off.
3. **`sign_off`** — produces the final `ComplianceDecision`, optionally pausing at a human `Checkpoint` for compliance officer approval.

## Running the tests

```bash
uv run pytest tests/test_compliance_reference_factory.py
```
