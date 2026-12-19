---
title: Autonomous fix loop
description: A repair loop for failing CI, built from an empty methodology pack with only what a tight loop needs.
---

# Autonomous fix loop

This example repairs a failing CI run. A `CIFailure` arrives as a [signal](../goals.md#signals), becomes a [goal](../goals.md), and Build works on it in fresh-context iterations until the checks pass.

It starts the [software factory](../software-factory.md) from `bare()`, a [methodology](../methodologies.md) pack with nothing in it. It then adds only three methodologies, all to Build.

## Run it

The example's test runs it offline, on a scripted model. It sends a CI failure through intake and runs the factory until it waits for approval:

```bash
uv run pytest tests/test_software_examples.py -k autonomous_fix_loop
```

## How it works

This excerpt is the body of `build_autonomous_fix_loop`:

```python test="skip"
loop_pack = bare() | SoftwareMethodologies(
    build=(
        FreshContextLoop(
            max_iterations=max_iterations,
            require_handoff=True,
            require_complete=True,
        ),
        InnerLoopValidation(),
        VerificationBeforeCompletion(),
    ),
    risk_policy=RiskPolicy(green_lane_threshold=0.6),
)
return SoftwareFactory(
    model,
    workspace=workspace,
    methodologies=loop_pack,
    checks=checks,
    forge=forge,
    repairs=max(0, max_iterations - 1),
    accept=accept_ci_failure,
)
```

- [Fresh-context loop](../fresh-context-loop.md) runs Build as a series of fresh agent runs. Each run must leave a handoff note for the next. The gate fails until the work is marked complete.
- [Inner-loop validation](../inner-loop-validation.md) runs the factory's `checks` as Build works. It starts empty, and the factory fills it from `checks`.
- [Verification before completion](../verification-before-completion.md) asks for fresh evidence before Build says it is done.
- `repairs` caps how many times the factory sends work back to a station.

Design and Quality get no methodologies. Quality still runs `checks` in a clean room.

See the folder on GitHub: [examples/autonomous-fix-loop](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/autonomous-fix-loop).
