<div align="center">

# Pydantic AI Factory

**AI factories that prove their work. Built on Pydantic AI.**

[![Checks](https://github.com/hnrly/pydantic-ai-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/hnrly/pydantic-ai-factory/actions/workflows/ci.yml)
[![Python 3.11 to 3.14](https://img.shields.io/badge/python-3.11%20to%203.14-3776ab)](https://github.com/hnrly/pydantic-ai-factory/blob/main/pyproject.toml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-E520E9)](https://github.com/hnrly/pydantic-ai-factory/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-hnrly.github.io-000)](https://hnrly.github.io/pydantic-ai-factory/)

</div>

An agent saying it finished is not the same as the work being right. Pydantic AI Factory is a Python library that separates the two. A factory takes a mission, moves the work through stations, and lets plain-code gates judge the recorded evidence before a person approves the result. Your agents stay ordinary Pydantic AI agents.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/hnrly/pydantic-ai-factory/main/.github/assets/factory-dark.svg">
  <img alt="01 Mission, what to commit to. 02 Station, agents do the work. 03 Gate, code reads the evidence: if it fails, the work goes back to the station. 04 Approval, a person signs off." src="https://raw.githubusercontent.com/hnrly/pydantic-ai-factory/main/.github/assets/factory-light.svg">
</picture>

## Build a factory of your own

Install the generic core (and your model provider extra) from PyPI:

```bash
pip install pydantic-ai-factory "pydantic-ai-slim[anthropic]"
export ANTHROPIC_API_KEY=...
```

Wrap any Pydantic AI agent in a typed station, add a plain-code gate, and run a mission through a `Factory`:

```python
from pydantic_ai import Agent
from pydantic_ai_factory import (
    Artifact,
    Evidence,
    Factory,
    MemoryStore,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)

writer = Agent("anthropic:claude-opus-5-5", name="writer", instructions="Draft a short launch note.")


@gate(version="1")
def has_headline(output: Artifact[str], evidence: Evidence) -> Verdict:
    if output.payload.lstrip().startswith("# "):
        return passed("has a headline")
    return failed("missing '# ' headline")


@station(gate=has_headline)
async def draft(ctx: StationContext, mission: str) -> str:
    return (await ctx.run_agent(writer, mission)).output


factory = Factory(name="notes", stations=(draft,))
run = factory.run_sync("Announce v0.2.0.", store=MemoryStore())
```

See [Getting started](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/getting-started.md) for a full multi-station factory with approvals and `SQLiteStore`.

## Try the software factory

`pydantic-ai-factory-software` is a ready-made four-station software factory (Design, Build, Quality, Release) built on the core, with presets (`standard`, `tdd-strict`, `fast-fix`, `minimal`) and isolated git-worktree or Docker workspaces.

```bash
pip install "pydantic-ai-factory[software]"
factory run "A to-do list web page where I can add tasks and tick them off." --offline
```

That drafts a design for a to-do list web page, has fresh reviewers check it, and asks you to approve it. It needs no model key. In Python it is four lines:

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory

software = SoftwareFactory("anthropic:claude-opus-5-5")
run = software.run_sync("A to-do list web page where I can add tasks and tick them off.", store=MemoryStore())
```

[The software factory](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/software-factory.md) explains what this command did.

> **Status: 1.0 release candidate (`0.9.0-rc`).** `pydantic-ai-factory` is the generic core; `pydantic-ai-factory-software` and `pydantic-ai-factory-evals` ship alongside it in the same workspace. See the [migration guide](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/migrating.md) and [changelog](https://github.com/hnrly/pydantic-ai-factory/blob/main/CHANGELOG.md) when upgrading from `0.2.0`.

## Why a factory

Did the station run? Did its output pass a gate that reads real evidence? A factory keeps those two questions apart, and keeps the records that answer them. That is what this library adds on top of Pydantic AI's agents and capabilities.

| Idea | What it means here |
|---|---|
| Mission | What the factory commits to, with measurable success criteria. A string becomes one. |
| Factory | A named, ordered list of stations, with bounded rework. |
| Station | One bounded job with typed input and output. It names the agents it runs, if any. |
| Gate | Plain code that judges recorded evidence. A model never decides a gate. |
| Artifact | An unchangeable, content-addressed record of what a station handed on. |
| Methodology | A Pydantic AI capability with a name, a version, the evidence it records and a gate that judges it. |

"Capability" always means Pydantic AI's own `AbstractCapability`. The library adds no second meaning.

## What is here today

- [Getting started](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/getting-started.md) and [Migrating from 0.2.0 to 1.0](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/migrating.md).
- [The software factory](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/software-factory.md) with [Design](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/design-station.md), [Build](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/build-station.md), [Quality](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/quality-station.md), and [Release](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/release-station.md) stations.
- Concepts: [factories](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/factories.md), [stations](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/stations.md), [agents in stations](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/agents.md), [gates](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/gates.md), [approvals](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/approvals.md), [stores](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/stores.md), [runtime](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/runtime.md), [missions and signals](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/missions.md), and [methodologies](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/methodologies.md).
- Operate: [operating & security hardening](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/operating.md), [deploying](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/deploying.md), [Board 1.0](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/board.md), [triggers](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/triggers.md), [Open Factory Spec](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/ofs.md), and [observability](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/observability.md).
- Methodologies that ship: [Elephant Goldfish](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/elephant-goldfish.md), `CompartmentalizedReview`, `HoldoutVerification`, and `AdversarialRefinement`, plus a non-software [Compliance Review reference factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/compliance-review).
- [Measuring factories and stations](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/evals.md) and [Software Factory Evals](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/measuring.md): Git-SHA replay benchmarks, Pareto frontiers, and continuous production scorers.
- Three distributions in one workspace: `pydantic-ai-factory` (generic core with `[software]`, `[evals]`, `[postgres]`, `[s3]`, `[dbos]`, `[temporal]`, `[web]`, `[ofs]`, and `[coder]` extras), `pydantic-ai-factory-software`, and `pydantic-ai-factory-evals`. The core never imports a domain or sibling package.
- Formatting, linting, strict typing, tests, import-rule checks, a 100-run concurrent load test (`scripts/load_test.py`), release checks (`scripts/release_check.py`), and a keep-out scan (`scripts/keep_out_scan.py`).

The [roadmap](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/roadmap.md) says what comes next.

## Develop

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```bash
uv sync
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run lint-imports
uv run pytest
uv run python scripts/keep_out_scan.py
npm --prefix site ci && npm --prefix site run build   # the docs site; needs Node 22
```

See [Contributing](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/contributing.md) for how changes are shaped and reviewed.

## Licence

MIT. Built in public by [hnrly](https://hnrly.com). This project is independent and is not affiliated with Pydantic.
