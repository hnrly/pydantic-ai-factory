# Spec Kit Factory

A constitution-governed software factory built with `spec_kit(constitution=..., delta_mode=True)`.

## What it demonstrates

- **Spec-driven engineering**: enforces team constitution rules and OpenSpec-style delta tracking on Build via `SpecDriven`.
- **Fresh verification**: pairs `InnerLoopValidation` with `VerificationBeforeCompletion` and 3-stage `CompartmentalizedReview`.
- **Custom constitutions**: pass a list of rules, inline markdown, or a path to `CONSTITUTION.md`.

## Run offline

```bash
uv run pytest tests/test_software_examples.py -k spec_kit_factory
```
