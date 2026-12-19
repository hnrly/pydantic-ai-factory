---
title: Bug factory
description: A software factory that turns a bug report signal into a goal, then finds the root cause, fixes it and keeps the lesson.
---

# Bug factory

This example turns a bug report into a fix. A typed `BugReport` arrives as a [signal](../goals.md#signals), and an accept function turns it into a [goal](../goals.md) or declines it.

The [software factory](../software-factory.md) then runs with two [methodology](../methodologies.md) packs joined: `bug_fix() | compound()`. Design has no review rounds, so a fix starts fast.

## Run it

The example's test runs it offline, on a scripted model. It sends a bug report through intake, runs the factory until it waits for approval, and checks that a signal that is not a bug report is declined:

```bash
uv run pytest tests/test_software_examples.py -k bug_factory
```

## How it works

This excerpt is the accept function and the factory:

```python test="skip"
class BugReport(BaseModel):
    issue_id: str
    summary: str
    repro: str


def accept_bug_report(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    bugs = [s.payload for s in signals if isinstance(s.payload, BugReport)]
    if not bugs:
        return Declined("expected at least one BugReport signal")
    bug = bugs[0]
    return Goal(
        objective=f"Fix {bug.issue_id}: {bug.summary}\n\nReproduction:\n{bug.repro}",
        criteria=(
            "Root cause is proven before editing code.",
            "A regression test fails before the fix and passes after.",
        ),
        scope_key=f"bug:{bug.issue_id}",
    )


return SoftwareFactory(
    model,
    workspace=workspace,
    methodologies=bug_fix(model=model) | compound(lessons_dir=lessons_dir),
    checks=checks,
    forge=forge,
    accept=accept_bug_report,
)
```

The payload's type says what kind of signal it is. `scope_key` groups runs about the same bug.

`bug_fix() | compound()` gives each station these methodologies:

| Station | Methodologies |
|---|---|
| Design | None |
| Build | [Systematic debugging](../systematic-debugging.md), [inner-loop validation](../inner-loop-validation.md), [verification before completion](../verification-before-completion.md), [code simplification](../code-simplification.md) |
| Quality | One-pass [compartmentalised review](../compartmentalized-review.md) focused on regressions, [compound learning](../compound-learning.md) |

Run it with `factory.intake_sync([Signal(BugReport(...))], store=store)`, then `factory.run_sync(goal, store=store)`.

See the folder on GitHub: [examples/bug-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/bug-factory).
