---
title: Content engine
description: A launch-content factory that drafts a blog post and social posts in parallel, then checks the result against brand rules the writer never sees.
---

# Content engine

This example turns a product launch brief into a launch kit: a blog post, social posts and proof points. Two [stations](../stations.md) draft in parallel, and an editor combines their drafts.

The editor is checked by two [methodologies](../methodologies.md). [Adversarial refinement](../adversarial-refinement.md) replays its output against a blind check. [Holdout verification](../holdout-verification.md) applies brand-safety rules kept outside the writer's context. Tier 1 launches wait for a person to [approve](../approvals.md) them.

## Run it

The example's test runs it offline, on a scripted model:

```bash
uv run pytest tests/test_non_software_examples.py -k content_engine
```

## How it works

This excerpt shows the parallel drafts and the checked editor station:

```python test="skip"
drafts = Parallel("channel_drafts", [draft_blog, draft_social])

@station(
    name="brand_qa",
    gate=launch_kit_is_brand_safe,
    approval=Checkpoint(
        when=lambda out, _ev: out.payload.tier == "tier1",
        approvers=("head-of-marketing",),
        reason="Tier-1 launches require Marketing Lead sign-off before publication.",
    ),
)
async def brand_qa(ctx: StationContext[Any], channels: dict[str, Any]) -> LaunchKit: ...

return Factory(
    "content-engine",
    [drafts, brand_qa],
    rework=[Rework(brand_qa, limit=2, on_limit="escalate")],
    accept=accept_launch_brief,
)
```

- `Parallel` runs both drafting stations at once, on the same input. The next station gets a dictionary of their outputs, keyed by station name.
- `Checkpoint(when=...)` asks for approval only when the condition holds, here for tier 1 launches.
- `Rework(..., on_limit="escalate")` sends a failed kit back to `brand_qa` up to twice, then hands it to a person.
- `accept_launch_brief` turns a `LaunchBrief` [signal](../goals.md#signals) into a goal.

This excerpt is the editor agent's methodologies:

```python test="skip"
capabilities=[
    _brand_skills(),
    AdversarialRefinement(
        positive_cases=tuple(positive_cases),
        lookalike_cases=tuple(lookalike_cases),
        adversary=_brand_adversary,
        replays=2,
        min_target_hits=2,
        max_false_positives=0,
    ),
    HoldoutVerification(scenarios=tuple(holdout_scenarios)),
],
```

`_brand_skills()` loads `skills/brand-voice/SKILL.md` through the `Skills` capability of Pydantic AI Harness. Every agent in the factory reads it.

See the folder on GitHub: [examples/content-engine-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/content-engine-factory).
