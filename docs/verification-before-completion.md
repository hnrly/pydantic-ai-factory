---
title: Verification Before Completion
description: An agent may not say it is done until it records checks it ran after its last change.
---

# Verification Before Completion

Verification Before Completion stops an agent claiming it is done without proof. Before it finishes, the agent records what it checked and what it saw, with the `record_verification` tool. Any change after that makes the record stale, and the agent must check again.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import VerificationBeforeCompletion, VerificationReport

writer = Agent(
    "anthropic:claude-opus-5-5",
    name="writer",
    instructions="Update the help page.",
    capabilities=[VerificationBeforeCompletion()],
)


@writer.tool_plain
def update_page(text: str) -> str:
    """Replace the help page's text."""
    return "Updated."


store = MemoryStore()
result = station(writer).run_sync("Explain how to add a task.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('all 1 fresh verification check(s) passed',)

reports = [store.get_sync(ref, VerificationReport).payload for ref in result.evidence]
print([(len(report.checks), report.stale) for report in reports])
#> [(1, False), (1, True), (1, True), (1, False), (1, False)]
```

The writer recorded a check, then edited the page again and said it was done. The edit made the record stale, so the writer was asked to check again. It recorded a fresh check, and the station passed.

The bundled skill states the rule: "No completion claims without fresh verification evidence." Use the method on any agent that changes things and then reports that the change worked.

## What counts as a change

After each tool call, the tool's name is split into words at `_` and `-`, and matched against `mutating_tool_patterns`. The defaults, `DEFAULT_MUTATING_TOOL_PATTERNS`, match words such as `write`, `edit`, `update`, `delete`, `create` and `shell`. So `write_file` is a change and `read_file` is not. Add a pattern for a tool the defaults miss:

```python
from pydantic_ai_factory.methodologies import DEFAULT_MUTATING_TOOL_PATTERNS, VerificationBeforeCompletion

verify = VerificationBeforeCompletion(mutating_tool_patterns=(*DEFAULT_MUTATING_TOOL_PATTERNS, r"\bsave\b"))
print(len(verify.mutating_tool_patterns))
#> 13
```

## Evidence and gate

A `VerificationReport` is recorded when the agent records checks, when a change makes them stale, and when the agent gives its output. It holds the `checks`, each a `VerificationCheckRecord` with a `claim`, the `check` run, what was `observed` and whether it `passed`, plus `stale` and `all_passed`.

If the agent tries to finish with no checks, a failed check or a stale record, it is asked to verify again, up to `max_retries` times. The gate reads the last report. It fails unless the report has at least one check, every check passed, and it is not stale.

The agent writes its own checks. The gate proves the agent recorded a fresh, passing check after its last change, not that the claim is true. Pair it with a check in plain code, such as [Holdout Verification](holdout-verification.md), when that matters.

## Settings

| Setting | Default | Means |
|---|---|---|
| `require_verification` | `True` | Whether fresh, passing checks are required. Off, the gate always passes. |
| `mutating_tool_patterns` | `DEFAULT_MUTATING_TOOL_PATTERNS` | Regular expressions for tool names that make the record stale. |
| `max_retries` | 2 | How many times the agent is asked to verify again before the gate decides. |
| `skills_dir` | `None` | A folder, or folders, of skills layered over the bundled one. |
| `id` | `"verification_before_completion"` | The capability's stable id. |

## Skills

The agent is offered the bundled `verification-before-completion` skill, and loads it when it needs it. It gives five steps before any claim: name the check, run it after the last change, read the output, record it, and claim only what the record proves. Its reference, `references/verification-protocol.md`, is read with `read_skill_file`.

Pass `skills_dir=` to layer your own skills on top. A skill there with the same name replaces the bundled one; others are offered beside it.

```python
from pathlib import Path
from tempfile import mkdtemp

from pydantic_ai_factory.methodologies import VerificationBeforeCompletion

ours = Path(mkdtemp())
(ours / "verification-before-completion").mkdir()
(ours / "verification-before-completion" / "SKILL.md").write_text(
    "---\nname: verification-before-completion\ndescription: How we check our work.\n---\n\n"
    "Run the whole test suite after your last edit, and record its summary line.\n"
)
verify = VerificationBeforeCompletion(skills_dir=ours)
```

## In the software factory

The [software factory](software-factory.md) runs it in the [Build station](build-station.md) in every pack except `bare()`: `default_methodologies()`, `superpowers()`, `spec_kit()`, `compound()`, `bug_fix()` and `rigorous()`.
