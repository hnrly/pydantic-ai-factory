# Bug Factory

A lightweight, Warp-OFS-style software factory that turns `BugReport` signals into verified root-cause fixes and captured lessons.

## What it demonstrates

- **Typed signal intake** via `Signal(BugReport(...))` and `accept_bug_report` returning `Goal | Declined`.
- **Composable methodology packs**: `bug_fix() | compound()` combines `SystematicDebugging`, `InnerLoopValidation`, `VerificationBeforeCompletion`, single-pass regression `CompartmentalizedReview`, `CodeSimplification`, and `CompoundLearning`.
- **Zero forced design review**: skips 4-round Elephant Goldfish so bug fixes start fast.

## Run offline

```bash
uv run pytest tests/test_software_examples.py -k bug_factory
```
