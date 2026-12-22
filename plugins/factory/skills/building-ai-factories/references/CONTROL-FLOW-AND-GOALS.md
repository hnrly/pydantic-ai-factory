# Control Flow, Goals & Signals

## Factory Definition & Static Validation

`Factory` validates all station names, input/output type compatibility, rework targets, and route targets at declaration time — raising `FactoryDefinitionError` with every problem listed at once.

```python
from pydantic_ai_factory import Factory, Rework

factory = Factory(
    name="claims",
    stations=(intake_station, review_station, payout_station),
    rework=(
        Rework(review_station, limit=2, identical_failure_limit=2),
        Rework(payout_station, to=review_station, limit=1, on_limit="escalate"),
    ),
    version="1",
)
```

### `Rework` Options

| Parameter | Purpose |
|---|---|
| `station` | Station whose gate failure triggers rework. |
| `to` | Optional earlier station to send work back to (defaults to the same station). |
| `limit` | Maximum rework attempts before stopping. |
| `identical_failure_limit` | Circuit breaker stopping early when the exact same failure reasons repeat. |
| `on_limit` | `"halt"` (default), `"continue"`, or `"escalate"` (pauses for human judgement). |

Rework applies only to `"failed"` judgements — never to `"did_not_run"` errors.

## Structured Control Flow

Keep linear station chains as the default. When branching, fan-out, or nested loops are genuinely needed, use the three statically-validated primitives:

### 1. Deterministic Forward Branching (`Route`)

```python
from pydantic_ai_factory import Factory, Route

factory = Factory(
    "triage",
    [classify, deep_review, publish],
    routes=[
        Route(
            from_=classify,
            choose=lambda out, ev: publish if out.payload.low_risk else deep_review,
            targets=(deep_review, publish),
            allow_end=False,  # set True if choose() may return None to finish early
        )
    ],
)
```

`choose(output_artifact, evidence)` must be pure plain Python and return a declared target station (or `None` when `allow_end=True`). Returning an undeclared target errors the run. Routes are recorded on `factory.shape().routes`.

### 2. Concurrent Fan-Out / Fan-In (`Parallel`)

`Parallel` is itself a `Station` that runs branch stations concurrently on the same input and returns their combined outputs as a `dict[str, Any]` keyed by branch station name (or passes that mapping to a `gate=`):

```python
from pydantic_ai_factory import Factory, Parallel

diligence = Parallel(
    name="diligence",
    branches=(market_station, technical_station, financial_station),
    gate=all_tracks_complete,
)
factory = Factory("vc-memo", [diligence, write_memo])
```

### 3. Nested Sub-Factories (`Factory.as_station()`)

Turn any `Factory` into a reusable `Station` inside a parent `Factory` (with its own internal rework, routes, and gates):

```python
sub_station = inner_factory.as_station(name="refine_section")
outer_factory = Factory("report", [outline, sub_station, publish])
```

## Evolving Factories Safely (`VersionedFactory`)

When changing a factory's shape while older runs are still waiting for human approval, wrap the new `current` factory and any `previous` versions in `VersionedFactory`:

```python
from pydantic_ai_factory import VersionedFactory, compare_shapes

diff = compare_shapes(v1.shape(), v2.shape())
vf = VersionedFactory(current=v2, previous=(v1,))

# New runs start on v2; resume routes waiting runs by run.factory_digest
done = vf.resume_sync(waiting_v1_run.approve(by="reviewer"), store=store)
report = vf.drain_status_sync(store)
assert report.drained  # safe to retire v1 once zero active runs remain
```

## Goals & Harness `Goal` Composition

A plain string becomes a `Goal(objective=...)` when the first station takes `Goal` or `str`. Construct `Goal` explicitly to attach measurable `Criterion` records, constraints, `out_of_scope`, `owner`, and `scope_key`:

```python
from pydantic_ai_factory import Criterion, Goal

goal = Goal(
    "Generate a quarterly compliance report.",
    criteria=(
        Criterion(
            id="citations",
            description="Every finding cites a policy section.",
            check_type="deterministic",
            severity="hard",
        ),
        "Executive summary under 300 words.",
    ),
    constraints=("Use only approved data sources.",),
    out_of_scope=("Remediation PRs.",),
    owner="compliance-lead",
    scope_key="q4-audit",
)
```

Project a factory `Goal` into Pydantic AI Harness's native `Goal` capability for in-agent verification loops:

```python
harness_goal_cap = goal.as_capability(verify=my_verify_fn)
```

## Signals & Intake

`Signal[T]` represents external work arriving from a webhook, schedule, or another factory's `Outcome`. Supply `accept=` on `Factory` to turn signals into a `Goal` or `Declined(reason)`:

```python
from collections.abc import Sequence
from typing import Any
from pydantic import BaseModel
from pydantic_ai_factory import Declined, Factory, Goal, MemoryStore, Signal


class Alert(BaseModel):
    service: str
    severity: str
    summary: str


def accept_alert(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    high = [s.payload for s in signals if isinstance(s.payload, Alert) and s.payload.severity == "sev1"]
    if not high:
        return Declined("no sev1 alerts")
    alert = high[0]
    return Goal(f"Investigate {alert.service}: {alert.summary}", scope_key=alert.service)


factory = Factory("incident", [triage, mitigate], accept=accept_alert)
store = MemoryStore()

goal = factory.intake_sync([Signal(Alert(service="api", severity="sev1", summary="5xx spike"), source="pagerduty")], store=store)
if isinstance(goal, Goal):
    run = factory.run_sync(goal, store=store)
    # Completed intake runs emit a stored Signal[Outcome] at run.outcome_signal
```
