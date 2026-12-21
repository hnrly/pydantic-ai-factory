---
title: Compartmentalized Review
description: Three read-only review stages, each with no memory of the others, under one fixed budget.
---

# Compartmentalized Review

Compartmentalized Review checks finished work in three stages. Each stage is a fresh, read-only reviewer that sees only the work and its own instructions, never the author's conversation or the other stages. Plain code merges the findings, and the work passes only when every stage ran and no serious finding is left.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import CompartmentalizedReview, ReviewStageReport

review = CompartmentalizedReview(
    model="anthropic:claude-opus-5-5",
    team_rules=("Every release note names its version.",),
    max_revisions=1,
)
writer = Agent(
    "anthropic:claude-opus-5-5",
    name="writer",
    instructions="Write a one-line release note.",
    capabilities=[review],
)

store = MemoryStore()
result = station(writer).run_sync("Tasks can now be ticked off.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('3 review stage(s) completed, 0 blocking findings (1 total)',)

for ref in result.evidence:
    report = store.get_sync(ref, ReviewStageReport).payload
    print([stage.status for stage in report.stages], [(f.stage, f.severity, f.message) for f in report.findings])
    #> ['completed', 'completed', 'completed'] [('team_rules', 'high', 'The note does not name the version.'), ('domain_skills', 'low', 'It does not say what ticking a task off does.')]
    #> ['completed', 'completed', 'completed'] [('domain_skills', 'low', 'It does not say what ticking a task off does.')]
```

The first note did not name its version, a `high` finding from the `team_rules` stage. The writer fixed it in the same conversation, and the second review left only a `low` finding, which does not block.

Use it when finished work should be checked from several angles, including your own rules, before anyone acts on it. When the author should be able to contest a finding, use [Elephant Goldfish](elephant-goldfish.md) instead.

## Stages and rules

The default stages, `DEFAULT_STAGES`, are `general`, `domain_skills` and `team_rules`. `domain_rules` go to the stage named `domain_skills`; `team_rules` and each `*.md` file in `team_rules_dir` go to the stage named `team_rules`. Pass your own stages to change them:

```python
from pydantic_ai_factory.methodologies import CompartmentalizedReview, ReviewStage

single = CompartmentalizedReview(
    stages=(ReviewStage("regression", "Check that the fix has a test and changes nothing else."),),
)
print([stage.name for stage in single.stages])
#> ['regression']
```

Each stage is an agent named `compartmentalized_review_<stage>`, with no message history. Any workspace given to reviewers through `capabilities=` is made read-only.

## Budget

All stages share one `Budget`. The default, `DEFAULT_REVIEW_BUDGET`, allows 480 seconds: reviewers are told to wrap up at 75% and to submit at 90%. A stage with no budget left is recorded as `not_evaluated`, and one that errors or times out as `failed`. Either fails the gate.

## Merging findings

`post_filter_findings` drops findings that `scope_filter` rejects, keeps the most severe of any duplicates (same location, category and message), and ranks the rest by severity.

```python
from pydantic_ai_factory.methodologies import ReviewFinding, post_filter_findings

findings = [
    ReviewFinding(stage="general", severity="low", location="intro", message="Unclear  wording"),
    ReviewFinding(stage="team_rules", severity="high", location="Intro", message="unclear wording"),
    ReviewFinding(stage="general", severity="medium", location="appendix", message="Old figure"),
]
kept, duplicates, out_of_scope = post_filter_findings(
    findings, scope_filter=lambda finding: finding.location != "appendix"
)
print([(f.stage, f.severity) for f in kept], duplicates, out_of_scope)
#> [('team_rules', 'high')] 1 1
```

## Evidence and gate

Each review records a `ReviewStageReport`: each stage's status and findings, the merged `findings`, and counts by severity. The gate reads the last report. It fails if any stage did not complete, or any unaddressed finding is in `blocking_severities`, `critical` and `high` by default.

## Settings

| Setting | Default | Means |
|---|---|---|
| `model` | the author's model | The model the reviewers use. |
| `stages` | `DEFAULT_STAGES` | The `ReviewStage`s, run in order. |
| `domain_rules` | `()` | Rules for the `domain_skills` stage. |
| `team_rules` | `()` | Rules for the `team_rules` stage. |
| `team_rules_dir` | `None` | A folder of `*.md` rule files for the `team_rules` stage. |
| `budget` | `DEFAULT_REVIEW_BUDGET` | The `Budget` all stages share. |
| `blocking_severities` | `("critical", "high")` | Severities that fail the gate. |
| `scope_filter` | `None` | A function that returns `False` for a finding out of scope. |
| `to_text` | `None` | Turns the output into the text reviewers read. By default, non-strings become Markdown. |
| `capabilities` | `()` | Capabilities for every reviewer, made read-only. |
| `max_revisions` | 0 | How many times the author is asked to fix blocking findings. |
| `skills_dir` | `None` | A folder of skills layered over the bundled one. |
| `id` | `"compartmentalized_review"` | The capability's stable id. |

## Skills

The author, not the reviewers, is offered the bundled `compartmentalized-review` skill, and loads it when it needs it. It tells the author to make the work self-contained for each stage. Its reference, `references/three-stage-rubric.md`, is read with `read_skill_file`.

Pass `skills_dir=` to layer your own skills on top. A skill there with the same name replaces the bundled one; others are offered beside it.

```python
from pathlib import Path
from tempfile import mkdtemp

from pydantic_ai_factory.methodologies import CompartmentalizedReview

ours = Path(mkdtemp())
(ours / "compartmentalized-review").mkdir()
(ours / "compartmentalized-review" / "SKILL.md").write_text(
    "---\nname: compartmentalized-review\ndescription: Our review checklist.\n---\n\n"
    "Name the version in every release note.\n"
)
review = CompartmentalizedReview(skills_dir=ours)
```

## In the software factory

The [software factory](software-factory.md) runs it over the diff in its [Quality station](quality-station.md). `superpowers()`, `spec_kit()` and `rigorous()` use the three default stages. `default_methodologies()` uses one `general` stage, and `bug_fix()` one `regression` stage.
