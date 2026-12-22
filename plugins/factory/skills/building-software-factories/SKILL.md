---
name: building-software-factories
description: Build and customise software engineering factories with pydantic-ai-factory-software (experimental) — SoftwareFactory (Design -> Build -> Quality -> Release), |-composable SoftwareMethodologies packs (bare, default_methodologies, superpowers, spec_kit, compound, bug_fix, rigorous), SDLC methodologies (InnerLoopValidation, TestDriven, SpecDriven, SystematicDebugging, CodeSimplification), isolated workspaces (GitWorktreeWorkspace, DockerWorkspace, CloudSandboxWorkspace), RiskPolicy Green Lane checkpoints, GitHubForge / StackedPRs / CIHealer, offline_model, and the factory CLI. Use when the user mentions SoftwareFactory, pydantic-ai-factory-software, pydantic_ai_factory_software, factory CLI, or wants to configure a software factory or SDLC methodology pack.
license: MIT
compatibility: Requires Python 3.11+
metadata:
  version: "0.4.1"
  author: hnrly
---

# Building Software Factories with Pydantic AI Factory

`pydantic-ai-factory-software` is an **experimental** (`0.4.1`) domain package built on top of the generic `pydantic-ai-factory` core. Its front door is `SoftwareFactory`, a composable four-station factory (**Design → Build → Quality → Release**) with isolated workspaces, `|`-composable methodology packs, deterministic clean-room verification, and GitHub PR delivery.

This skill covers `pydantic-ai-factory-software`. For building custom non-software factories or working with core primitives (`Factory`, `Station`, `Gate`, `Checkpoint`, `Route`, `Parallel`, `DBOSRuntime`, `TemporalRuntime`), use `building-ai-factories`.

## When to Use This Skill

Invoke this skill when:
- The user mentions `SoftwareFactory`, `pydantic-ai-factory-software`, `pydantic_ai_factory_software`, or the `factory` CLI
- The user wants to configure Design, Build, Quality, or Release stations
- The user wants to compose SDLC methodology packs (`bare()`, `superpowers()`, `spec_kit(...)`, `compound()`, `bug_fix()`, `rigorous()`) or individual SDLC methodologies (`InnerLoopValidation`, `TestDriven`, `SpecDriven`, `SystematicDebugging`, `CodeSimplification`)
- The user wants to isolate software-factory runs with `GitWorktreeWorkspace`, `DockerWorkspace`, or cloud sandboxes
- The user wants `RiskPolicy` Green Lane checkpoints, `GitHubForge`, `StackedPRs`, or `CIHealer`

Do **not** use this skill for:
- Non-software AI factories built solely on `pydantic-ai-factory` core (use `building-ai-factories`)
- Single-agent coding assistants without stations or gates (use `pydantic-ai-harness`)

## Quick-Start Patterns

### Install

```bash
pip install "pydantic-ai-factory[software]" "pydantic-ai-slim[anthropic]"
```

### Lightweight Default `SoftwareFactory`

`SoftwareFactory(...)` ships a fast default (grounded Design without forced 4-round review, `InnerLoopValidation` + `VerificationBeforeCompletion` on Build when a workspace is given, clean-room checks + 1-pass `CompartmentalizedReview` + `RiskPolicy` Green Lane checkpoint on Quality, and PR release when `forge` is given):

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory

software = SoftwareFactory("anthropic:claude-opus-5-5")
store = MemoryStore()

waiting = software.run_sync(
    "A to-do list web page where I can add tasks and tick them off.",
    store=store,
)
done = software.resume_sync(waiting.approve(by="reviewer"), store=store)
```

### Compose Methodology Packs with `|`

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import (
    GitWorktreeWorkspace,
    SoftwareFactory,
    compound,
    superpowers,
)

software = SoftwareFactory(
    "anthropic:claude-opus-5-5",
    workspace=GitWorktreeWorkspace("."),
    methodologies=superpowers() | compound(),
    checks=(("tests", "pytest -q"), ("lint", "ruff check .")),
)
```

### Test Offline Without Model Keys

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory, offline_model

software = SoftwareFactory(offline_model())
waiting = software.run_sync("A to-do list web page.", store=MemoryStore())
assert waiting.outcome == "waiting"
```

### Run from the Terminal (`factory` CLI)

```bash
factory run "Fix stale cache invalidation" --methodology bug_fix+compound --offline
factory run --brief brief.md --methodology rigorous --no-input
factory show <run_id>
factory resume <run_id> --approve
```

Exit codes: `0` passed, `1` ended without passing, `2` invalid command, `3` waiting for a person.

## Task Routing Table

| I want to... | Reference |
|---|---|
| Customise `design_station`, `build_station`, `quality_station`, `release_station`, choose `GitWorktreeWorkspace` / `DockerWorkspace` / `CloudSandboxWorkspace`, or configure `RiskPolicy`, `GitHubForge`, `StackedPRs`, and `CIHealer` | [Stations & Workspaces](./references/STATIONS-AND-WORKSPACES.md) |
| Combine `SoftwareMethodologies` packs (`bare`, `superpowers`, `spec_kit`, `compound`, `bug_fix`, `rigorous`), configure `.factory/validation.yaml`, or attach individual SDLC methodologies via `methods=` | [Methodology Packs & SDLC Skills](./references/METHODOLOGY-PACKS.md) |

## Key Practices & Gotchas

- **`SoftwareFactory` is a regular `Factory`**: Every core method (`shape()`, `agents()`, `methodologies()`, `intake()`, `VersionedFactory`, `board_app`, `DBOSRuntime`, `TemporalRuntime`) works on it directly.
- **Isolate untrusted builds**: Use `GitWorktreeWorkspace` + `worktree_permissions()` for local development, and `DockerWorkspace` (`--network none` by default) or a `CloudSandboxWorkspace` (Modal / E2B / Sprites / smolvm) for CI and unattended runs.
- **No auto-merge by default**: `release_station` opens single or `StackedPRs` pull requests with check evidence and bounded 2-round `CIHealer` retries, leaving the final merge decision to a human.
- **Keep core clean**: Never import `pydantic_ai_factory_software` from generic core factories.
