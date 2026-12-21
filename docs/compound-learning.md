---
title: Compound Learning
description: The agent records what it learned as a structured lesson, so later runs start with it.
---

# Compound Learning

Compound Learning has the agent write down what it learned. Each lesson says what you will see, why it happened, and how to prevent it. Saved to a folder, the lessons are listed in the instructions of every later run, so each run makes the next one better.

```python
from pathlib import Path

from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import CompoundLearning, CompoundLearningReport

fixer = Agent(
    "anthropic:claude-opus-5-5",
    name="fixer",
    capabilities=[CompoundLearning(lessons_dir="lessons", require_learning=True)],
)

store = MemoryStore()
result = station(fixer).run_sync("Blank tasks are being added to the list. Fix it.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('recorded 1 reusable lesson(s)',)

report = store.get_sync(result.evidence[-1], CompoundLearningReport).payload
print([Path(path).as_posix() for path in report.saved_paths])
#> ['lessons/blank-tasks-slip-through-a-length-check.md']

print(CompoundLearning(lessons_dir="lessons").get_instructions())
"""
Prior lessons available in the lessons archive:
- `blank-tasks-slip-through-a-length-check.md`: Blank tasks slip through a length check
"""
```

The fixer called the `record_learning` tool with one `LearningEntry`: a `title`, `symptom`, `root_cause` and `prevention`, plus an optional `category` and `tags`. The lesson was saved as Markdown. The last line shows what the next run with the same folder is told.

## When to use it

Use it where the same kind of work comes round again, such as bug fixing in one repository. Give it a `lessons_dir` that lasts between runs.

Skip it for one-off work. Leave `require_learning` off where most runs have nothing worth learning, or the agent will be pushed to write a weak lesson.

## Evidence and gate

Each `record_learning` call, and the final output, records a `CompoundLearningReport` with the run's `entries` and the `saved_paths` written.

With `require_learning=True`, a final output with no lesson is sent back with a `ModelRetry`, up to `max_retries` times. The gate then fails if no lesson was recorded. With the default, `require_learning=False`, the gate always passes. It counts lessons; it does not judge them.

The index lists up to `max_index_entries` lesson files, taken from the end in file-name order, not by date.

## Settings

| Setting | Default | Means |
|---|---|---|
| `lessons_dir` | `None` | Where lessons are saved as Markdown and read back as an index. `None` keeps them in the run's evidence only. |
| `require_learning` | `False` | Whether a run must record at least one lesson to pass. |
| `max_index_entries` | 20 | How many saved lessons to list in the instructions. |
| `max_retries` | 1 | How many times to ask again for a lesson. |
| `skills_dir` | `None` | Your own skills, layered over the bundled one. |

## Skills

The guidance ships as the `compound-learning` [Agent Skill](https://agentskills.io/specification), with a `references/learning-template.md` of strong and weak lessons. The agent loads them on demand through Pydantic AI Harness's `Skills`; no setup is needed.

Pass `skills_dir=` a folder of skills, or a list of folders. A skill there named `compound-learning` replaces the bundled one; others are added beside it.

```python
from pathlib import Path

from pydantic_ai_factory.methodologies import CompoundLearning

skill = Path("skills/compound-learning")
skill.mkdir(parents=True)
(skill / "SKILL.md").write_text(
    "---\nname: compound-learning\ndescription: Our rules for lessons.\n---\n\n"
    "Every prevention rule names the file or check it changes.\n"
)
learn = CompoundLearning(skills_dir="skills")
print(learn.name, learn.version)
#> compound_learning 1
```

## In the software factory

The [software factory's](software-factory.md#composable-methodology-packs) `compound()` pack puts it on the Quality station; pass `compound(lessons_dir=...)` to keep lessons between runs. See [Methodologies](methodologies.md) for the others.
