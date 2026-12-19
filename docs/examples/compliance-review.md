---
title: Compliance review
description: A two-station factory for compliance review, built from the core library alone, with a plain-code gate, rework and an optional human sign-off.
---

# Compliance review

This example reviews a document for compliance. It shows that the core library and Pydantic AI are enough to build a factory for work that is not software. It imports nothing from the software factory.

It uses typed [stations](../stations.md), a plain-code [gate](../gates.md), [rework](../factories.md#rework), [holdout verification](../holdout-verification.md) and an optional [approval](../approvals.md).

## Run it

The example's tests run it offline, on Pydantic AI's `TestModel` and `FunctionModel`:

```bash
uv run pytest tests/test_compliance_reference_factory.py
```

## How it works

The factory has two stations. `assess` asks an agent for a `PolicyAssessment`. `sign_off` turns it into a `ComplianceDecision`. This excerpt is the gate on `assess`:

```python test="skip"
def _check_zero_blocking(
    artifact: Artifact[PolicyAssessment],
    _evidence: Evidence,
) -> Verdict:
    assessment = artifact.payload
    checked = set(assessment.checked_disclosures)
    missing = [d for d in assessment.required_disclosures if d not in checked]
    if missing:
        return failed(f"required disclosure(s) not checked: {', '.join(missing)}")
    blocking = [f for f in assessment.findings if f.severity == "blocking"]
    if blocking:
        codes = ", ".join(f.code for f in blocking)
        return failed(f"blocking compliance finding(s) remain: {codes}")
    return passed(f"zero blocking findings ({len(assessment.findings)} non-blocking)")
```

The gate is plain code, so a model never decides whether the assessment passes. It fails if any required disclosure was not checked, or if any finding is blocking.

This excerpt wires the stations together:

```python test="skip"
@station(
    gate=Gate(name="zero_blocking_findings", version="1", check=_check_zero_blocking),
)
async def assess(ctx: StationContext, brief: ComplianceBrief) -> PolicyAssessment: ...


@station(approval=approval)
async def sign_off(ctx: StationContext, assessment: PolicyAssessment) -> ComplianceDecision: ...


return Factory(
    name="compliance-review",
    stations=(assess, sign_off),
    rework=(Rework(station=assess, limit=2),),
)
```

- `Rework(station=assess, limit=2)` sends a failed assessment back to `assess`, up to twice.
- `approval` is a `Checkpoint` for a compliance officer when `require_human_sign_off=True`, and `False` otherwise.
- The assessor agent carries a `HoldoutVerification` scenario that checks its summary is at least ten characters long.

See the folder on GitHub: [examples/compliance-review](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/compliance-review).
