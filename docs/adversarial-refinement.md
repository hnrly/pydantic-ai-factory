---
title: Adversarial Refinement
description: An agent proposes a rule, and a blind adversary tests it on cases it must catch and look-alikes it must leave alone.
---

# Adversarial Refinement

Adversarial Refinement tests a rule an agent proposes, such as a review rule or a prompt edit. A blind adversary applies the rule to positive cases it must catch and look-alike cases it must not. The adversary sees only the rule and one case, never the agent's reasoning or which kind of case it is.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import AdversarialCase, AdversarialRefinement, AdversarialTrial


def adversary(rule: str, case: str) -> bool:
    """Apply the rule to the case. A stand-in for a model."""
    if "no source" in rule:
        return any(c.isdigit() for c in case) and "(" not in case
    return any(c.isdigit() for c in case)


refine = AdversarialRefinement(
    positive_cases=(AdversarialCase("unsourced", "Sales rose 40% last year."),),
    lookalike_cases=(AdversarialCase("sourced", "Sales rose 40% last year (annual report, p. 4).", kind="lookalike"),),
    adversary=adversary,
    replays=1,
    min_target_hits=1,
)
writer = Agent(
    "anthropic:claude-opus-5-5",
    name="writer",
    instructions="Propose one rule for an editor to apply.",
    capabilities=[refine],
)

store = MemoryStore()
result = station(writer).run_sync("Catch figures that are not backed by a source.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('adversarial refinement passed: 1/1 target case(s), 0 false positive(s)',)

for ref in result.evidence:
    trial = store.get_sync(ref, AdversarialTrial).payload
    print(trial.round_number, trial.target_pass_rate, trial.false_positive_count)
    #> 1 1.0 1
    #> 2 1.0 0
```

The first rule, "Flag every sentence that contains a number.", also caught the sourced look-alike. The writer was told how many cases went wrong, never which, and its second rule caught only the unsourced figure.

Use it when an agent writes a rule something else will apply, and a rule that is too broad does harm. Without cases it proves nothing, so set `require_cases=True`.

## The adversary

The adversary is a function of the candidate text and one case, returning a `bool` or an `AdversarialJudgement`, or a Pydantic AI `Agent` with `output_type=AdversarialJudgement`. An agent adversary runs fresh, with no history, for every try. A model can answer differently each time, so each case is tried `replays` times, and a positive case must be caught `min_target_hits` times.

```python
from pydantic_ai import Agent

from pydantic_ai_factory.methodologies import AdversarialCase, AdversarialJudgement, AdversarialRefinement

judge = Agent(
    "anthropic:claude-opus-5-5",
    name="adversary",
    output_type=AdversarialJudgement,
    instructions="Say whether the rule, applied as written, flags the case.",
)
refine = AdversarialRefinement(
    positive_cases=(AdversarialCase("unsourced", "Sales rose 40% last year."),),
    adversary=judge,
    replays=5,
    min_target_hits=4,
)
print(refine.replays, refine.min_target_hits, refine.max_false_positives)
#> 5 4 0
```

## Evidence and gate

Each trial records an `AdversarialTrial`: a digest of the candidate, hits per case, `target_pass_rate` and `false_positive_count`. The gate reads the last trial. It fails if the output changed after the trial, if any positive case missed `min_target_hits`, or if look-alikes were caught more than `max_false_positives` times.

## Settings

| Setting | Default | Means |
|---|---|---|
| `positive_cases` | `()` | Cases the rule must catch. |
| `lookalike_cases` | `()` | Cases the rule must leave alone. |
| `adversary` | `None` | A function or `Agent` that applies the rule. Required when there are cases. |
| `replays` | 3 | How many times each case is tried. |
| `min_target_hits` | 2 | Tries in which a positive case must be caught. |
| `max_false_positives` | 0 | Look-alikes that may be caught before the trial fails. |
| `require_cases` | `False` | Whether the gate fails when no positive case was tried. |
| `max_model_retries` | 2 | How many times the agent is asked to refine the rule. |
| `skills_dir` | `None` | A folder of skills layered over the bundled one. |
| `id` | `"adversarial_refinement"` | The capability's stable id. |

## Skills

The agent is offered the bundled `adversarial-refinement` skill, and loads it when it needs it. It asks for a rule with an exact trigger and explicit exclusions, tested against look-alikes the agent invents. Its reference, `references/boundary-design.md`, is read with `read_skill_file`.

Pass `skills_dir=` to layer your own skills on top. A skill there with the same name replaces the bundled one; others are offered beside it.

```python
from pathlib import Path
from tempfile import mkdtemp

from pydantic_ai_factory.methodologies import AdversarialRefinement

ours = Path(mkdtemp())
(ours / "adversarial-refinement").mkdir()
(ours / "adversarial-refinement" / "SKILL.md").write_text(
    "---\nname: adversarial-refinement\ndescription: How we write editor rules.\n---\n\n"
    "Every rule names one thing to flag and one thing to leave alone.\n"
)
refine = AdversarialRefinement(skills_dir=ours)
```

## In the software factory

No [software factory](software-factory.md) pack uses it. Attach it to an agent of your own.
