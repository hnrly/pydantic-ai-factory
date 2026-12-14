---
name: inner-loop-validation
description: Run fast deterministic checks (.factory/validation.yaml) after every change and auto-fix failures before finishing.
---

# Inner-Loop Validation

Run the repository's fast deterministic checks (formatting, linting, type checking, and focused tests) before returning your final summary.

1. Check whether `.factory/validation.yaml` exists in the workspace root; its `checks` list defines the exact commands that must pass.
2. Run each check in the workspace and fix every failure at its root cause rather than weakening assertions or suppressing errors.
3. Re-run the full configured check list after your final edit so all checks pass together.
