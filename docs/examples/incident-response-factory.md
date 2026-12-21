---
title: Incident response
description: An incident triage factory that routes each alert to security containment or standard remediation, and asks for approval only on P1 incidents.
---

# Incident response

This example triages an alert and plans the response. A triage [station](../stations.md) assesses the alert. Plain code then routes it to one of two tracks: security containment, or standard remediation.

Both tracks use [compound learning](../compound-learning.md) to keep postmortem lessons across runs. Security containment also gets a [compartmentalised review](../compartmentalized-review.md) of its safety. A P1 plan waits for an incident commander to [approve](../approvals.md) it.

## Run it

The example's test runs it offline, on a scripted model. It sends a P1 security alert down one track and a P3 alert down the other:

```bash
uv run pytest tests/test_non_software_examples.py -k incident_response
```

## How it works

This excerpt is the routing:

```python test="skip"
def choose_track(output: Artifact[TriageAssessment], _ev: Evidence) -> Any:
    return (
        security_containment
        if output.payload.security_related or output.payload.severity == "P1"
        else standard_remediation
    )

return Factory(
    "incident-response",
    [triage, security_containment, standard_remediation],
    routes=[
        Route(
            from_=triage,
            choose=choose_track,
            targets=(security_containment, standard_remediation),
        ),
        Route(
            from_=security_containment,
            choose=lambda _out, _ev: None,
            allow_end=True,
        ),
    ],
    rework=[Rework(standard_remediation, limit=2, on_limit="escalate")],
    accept=accept_alert,
)
```

- A `Route` runs plain code on a station's output and picks the next station. A model never picks the route.
- `targets` lists every station the route may pick, so the factory checks that the types fit when it is built.
- The second route ends the run after security containment, so it does not fall through to standard remediation.
- `accept_alert` turns an `AlertEvent` [signal](../goals.md#signals) into a goal.

Both tracks share a plain-code [gate](../gates.md), `plan_has_rollback`, which fails a plan with no actions or no rollback steps. Each has a `Checkpoint(when=...)` that asks for approval only when the plan's severity is P1.

Every agent loads `skills/incident-triage/SKILL.md` through the `Skills` capability of Pydantic AI Harness.

See the folder on GitHub: [examples/incident-response-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/incident-response-factory).
