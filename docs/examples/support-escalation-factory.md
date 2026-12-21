---
title: Support escalation
description: A support factory that routes at-risk accounts to an executive save track, checks replies against hidden rules and asks for approval only for large credits.
---

# Support escalation

This example resolves a support ticket. A triage [station](../stations.md) assesses churn risk. Plain code then routes the ticket to an executive save track or a standard resolution.

Both tracks use [holdout verification](../holdout-verification.md) to check each reply against rules the writer never sees. [Compound learning](../compound-learning.md) keeps lessons across runs. A goodwill credit over $500 waits for a person to [approve](../approvals.md) it.

## Run it

The example's test runs it offline, on a scripted model:

```bash
uv run pytest tests/test_non_software_examples.py -k support_escalation
```

## How it works

This excerpt is the hidden rule and the routing:

```python test="skip"
DEFAULT_HOLDOUT_SCENARIOS: tuple[HoldoutScenario, ...] = (
    HoldoutScenario(
        name="no_customer_blame",
        check=lambda out, _ctx: "your fault" not in str(out).lower(),
        description="Hidden empathy check ensuring replies never blame the customer.",
    ),
)


def choose_resolution(output: Artifact[ChurnAssessment], _ev: Evidence) -> Any:
    return (
        executive_save
        if output.payload.churn_risk == "high" or output.payload.arr_usd >= 50_000
        else standard_resolution
    )
```

A `HoldoutScenario` is plain code. The writer's agent never sees it, so it cannot write to pass it.

The routing sends high churn risk, or $50,000 or more in annual revenue, to the executive save track. The factory wires it as in the [incident response](incident-response-factory.md) example: one `Route` from triage to either track, and one that ends the run after the save track.

This excerpt is the approval rule on the executive save station:

```python test="skip"
approval=Checkpoint(
    when=lambda out, _ev: out.payload.credit_usd > 500,
    approvers=("head-of-cs",),
    reason="Goodwill credits above $500 require Customer Success approval.",
),
```

The standard track has the same rule, approved by the support lead. Both tracks share a plain-code [gate](../gates.md), `resolution_is_actionable`, which fails a reply with no text or no follow-up actions.

`accept_support_ticket` turns a `SupportTicket` [signal](../goals.md#signals) into a goal. Every agent loads `skills/empathy-resolution/SKILL.md` through the `Skills` capability of Pydantic AI Harness.

See the folder on GitHub: [examples/support-escalation-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/support-escalation-factory).
