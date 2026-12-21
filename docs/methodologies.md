---
title: Methodologies
description: A methodology is a capability whose work the factory can check.
---

# Methodologies

A [capability](https://pydantic.dev/docs/ai/capabilities/) changes what an agent does: it can give the agent tools, instructions and hooks. A methodology is a capability that can also be checked. While the agent works, it records evidence of what it did. A [gate](gates.md) then reads that evidence and decides whether the method was really followed.

That is the whole difference. On an agent of its own, a methodology behaves exactly like any other capability. Inside a [station](stations.md), the factory stores its evidence, runs its gate, and stamps its name and version on every record. To compare a factory with a coding tool, or a methodology with doing without it, see [Measuring](measuring.md).

Methodologies here are established ways of working with a name and a history outside this library. A one-off check, such as "the design mentions blank tasks", is a gate, not a methodology.

## Use one

Attach it to an agent, like any capability.

```python
from pydantic import BaseModel
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import ElephantGoldfish
from pydantic_ai_factory_software import DESIGN_GOLDFISH


class Design(BaseModel):
    summary: str
    acceptance_criteria: list[str]


designer = Agent(
    "anthropic:claude-opus-5-5",
    name="designer",
    output_type=Design,
    instructions="Write a short design.",
    capabilities=[ElephantGoldfish(goldfish=DESIGN_GOLDFISH)],
)

goal = "A to-do list web page where I can add tasks and tick them off."
result = station(designer).run_sync(goal, store=MemoryStore())
print(result.outcome, result.decision.reasons)
#> passed ('round 2 was clean: 3 goldfish found nothing blocking',)
```

[Elephant Goldfish](elephant-goldfish.md), Google's method for design-driven development, ships with the library, and `DESIGN_GOLDFISH`, the reviewers for a software design, ship with the [software factory](software-factory.md). Run `designer` in a station and its designs cannot pass until fresh reviewers have read them and found nothing blocking.

`factory.methodologies()` lists each station's methodologies before anything runs.

## Write your own

This one is behaviour-driven development, as Dan North described it: every acceptance criterion is a scenario, "Given … when … then …", so anyone can check it.

```python
import re
from dataclasses import dataclass

from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry

from pydantic_ai_factory import MemoryStore, Methodology, Verdict, failed, passed, station


class Design(BaseModel):
    summary: str
    acceptance_criteria: list[str]


class ScenarioCheck(BaseModel):
    not_scenarios: list[str]


def is_scenario(criterion: str) -> bool:
    return re.match(r"(?is)given .+ when .+ then .+", criterion) is not None


@dataclass
class BehaviourDriven(Methodology):
    name = "behaviour-driven-development"
    version = "1"
    evidence = (ScenarioCheck,)

    def get_instructions(self):
        return "Write every acceptance criterion as: Given ..., when ..., then ...."

    async def after_output_process(self, ctx, *, output_context, output):
        not_scenarios = [c for c in output.acceptance_criteria if not is_scenario(c)]
        await self.record(ctx, ScenarioCheck(not_scenarios=not_scenarios))
        if not_scenarios:
            raise ModelRetry("Rewrite these as Given/When/Then: " + "; ".join(not_scenarios))
        return output

    def judge(self, output, evidence) -> Verdict:
        if evidence.of(ScenarioCheck)[-1].payload.not_scenarios:
            return failed("some acceptance criteria are not scenarios")
        return passed("every acceptance criterion is a scenario")


designer = Agent(
    "anthropic:claude-opus-5-5",
    name="designer",
    output_type=Design,
    instructions="Write a short design.",
    capabilities=[BehaviourDriven()],
)

goal = "A to-do list web page where I can add tasks and tick them off."
result = station(designer).run_sync(goal, store=MemoryStore())
print(result.outcome, result.decision.reasons)
#> passed ('every acceptance criterion is a scenario',)
print(len(result.evidence), [str(m) for m in result.decision.methodologies])
#> 2 ['behaviour-driven-development@1']
```

The designer's first draft said "Blank tasks are not added.", which is not a scenario. The methodology asked it to try again in the same conversation, and recorded a `ScenarioCheck` each time. The station kept both, and its gate read the last.

The parts are ordinary Pydantic AI, plus three things:

| Part | What it is |
|---|---|
| `get_instructions`, `after_output_process` | Pydantic AI capability hooks. Here they tell the agent the method, and ask it to try again when it slips. |
| `name`, `version` | Stamped on every record. Change the version when the method changes. |
| `self.record(ctx, ...)` and `evidence` | What the methodology records while the agent works. Inside a station each type must be recorded, or the station did not run. |
| `judge` | Its gate: plain code over that evidence. |

`self.record` emits the evidence into the agent's event stream as an immediately dispatched `EvidenceRecorded` capability event, so it is harmless on an agent run on its own and stations collect it through `on_event` rather than shared mutable state. Every `Methodology` receives its `name` as its default Pydantic AI capability `id`.

Each round in which the methodology raises `ModelRetry` uses one of the agent's output retries. Set `output_retries` on the class to the number of rounds it needs; it is 1 unless you say otherwise. A station adds it to the agent's own budget, so the methodology's rounds and the agent's ordinary validation retries do not starve each other.

One methodology object serves every run. If yours keeps state during a run, return a fresh copy from `for_run()`, as for any Pydantic AI capability.

## Built-in methodologies and bundled skills

Every built-in methodology ships with a deepened `SKILL.md` (with `when_to_use` frontmatter, Iron Laws, and anti-rationalization tables) plus progressive `references/` guides loaded on demand via `importlib.resources` and `read_files=True` — no `skills_dir` setup required. Pass `skills_dir=...` to any methodology (or call `load_layered_skills`) to layer your own project overrides on top of the packaged defaults.

Alongside [Elephant Goldfish](elephant-goldfish.md), `pydantic_ai_factory.methodologies` ships six more domain-agnostic methodologies:

- **`CompartmentalizedReview`** runs three isolated, read-only review stages sequentially (`general`, `domain_skills`, `team_rules`) with a fixed `Budget` enforced by `BudgetGuard`, then applies deterministic scope filtering, deduplication, and severity ranking. Its plain-code gate passes only when all stages complete and zero blocking (`critical` or `high`) findings remain.
- **`HoldoutVerification`** runs hidden `HoldoutScenario` checks outside the worker agent's context after output validation, records a `HoldoutReport`, and rejects failed or flaky scenarios in plain code without leaking scenario details to the producer.
- **`AdversarialRefinement`** runs blind Generator-Adversary replay trials over positive and negative `AdversarialCase` fixtures and gates on clean adversarial verdicts.
- **`VerificationBeforeCompletion`** requires fresh verification evidence before a station can finish, automatically invalidating prior checks whenever a mutating tool runs (`DEFAULT_MUTATING_TOOL_PATTERNS`).
- **`CompoundLearning`** captures structured `LearningEntry` records and indexes them into a cross-run Markdown archive so later runs benefit from verified lessons.
- **`FreshContextLoop`** runs bounded fresh-context iterations separated by structured `HandoffNote` state so long-running repair loops do not accumulate stale context.

The experimental software package (`pydantic_ai_factory_software.methodologies`) re-exports all seven core methodologies and adds five SDLC methodologies — `InnerLoopValidation`, `TestDriven`, `SpecDriven(constitution=..., delta_mode=...)`, `SystematicDebugging`, and `CodeSimplification` — composable via `SoftwareMethodologies` packs. See [The software factory](software-factory.md) and [Build station](build-station.md).

```python
from pydantic_ai_factory.methodologies import (
    AdversarialCase,
    AdversarialRefinement,
    CompartmentalizedReview,
    CompoundLearning,
    FreshContextLoop,
    HoldoutScenario,
    HoldoutVerification,
    VerificationBeforeCompletion,
    list_methodologies,
)

print(list_methodologies())
#> ('elephant_goldfish', 'compartmentalized_review', 'holdout_verification', 'adversarial_refinement', 'verification_before_completion', 'compound_learning', 'fresh_context_loop')

review = CompartmentalizedReview()
holdout = HoldoutVerification(
    scenarios=(HoldoutScenario(name="non_empty", check=lambda out, _ctx: bool(str(out).strip())),)
)
refine = AdversarialRefinement(
    positive_cases=(AdversarialCase(name="missing_source", content="Claim without citation."),),
    adversary=lambda rule, case: "citation" in rule and "without citation" in case,
)
verify = VerificationBeforeCompletion()
learn = CompoundLearning()
loop = FreshContextLoop(max_iterations=3)
print(review.name, holdout.name, refine.name, verify.name, learn.name, loop.name)
#> compartmentalized_review holdout_verification adversarial_refinement verification_before_completion compound_learning fresh_context_loop
```
