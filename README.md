<div align="center">

# Pydantic AI Factory

**Typed, durable AI factories that prove their work. Built on Pydantic AI.**

[![Checks](https://github.com/hnrly/pydantic-ai-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/hnrly/pydantic-ai-factory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pydantic-ai-factory?color=E520E9)](https://pypi.org/project/pydantic-ai-factory/)
[![Python 3.11–3.14](https://img.shields.io/badge/python-3.11%20to%203.14-3776ab)](https://github.com/hnrly/pydantic-ai-factory/blob/main/pyproject.toml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-E520E9)](https://github.com/hnrly/pydantic-ai-factory/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-hnrly.github.io-000)](https://hnrly.github.io/pydantic-ai-factory/)

</div>

An agent saying it finished is not the same as the work being right. **Pydantic AI Factory** is a Python library that keeps those two questions apart. A factory takes a `Goal`, moves work through typed `Station`s, lets plain-code `Gate`s judge recorded evidence, and pauses at human `Checkpoint`s before shipping — running in-process or durably on DBOS or Temporal. Your agents stay ordinary Pydantic AI agents.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/hnrly/pydantic-ai-factory/main/.github/assets/factory-dark.svg">
  <img alt="01 Goal, what to commit to. 02 Station, agents do the work. 03 Gate, code reads the evidence: if it fails, the work goes back to the station. 04 Approval, a person signs off." src="https://raw.githubusercontent.com/hnrly/pydantic-ai-factory/main/.github/assets/factory-light.svg">
</picture>

> **Pre-release (`0.4.0`, alpha).** The public API and stored formats are still stabilising, so breaking changes may be made in `0.x` releases before `1.0`. Every breaking change is documented in the [changelog](https://github.com/hnrly/pydantic-ai-factory/blob/main/CHANGELOG.md). `pydantic-ai-factory-software` is **experimental**.

## 30-second quickstart

Install the generic core and your model provider extra from PyPI:

```bash
pip install pydantic-ai-factory "pydantic-ai-slim[anthropic]"
export ANTHROPIC_API_KEY=...
```

Equip any Pydantic AI agent with Pydantic AI Harness capabilities, wrap it in a typed station with a plain-code gate and human checkpoint, and run a `Goal` through a `Factory`:

```python
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.capabilities import Caching
from pydantic_ai_harness import DetectLoops, Planning, WrapUpAtLimits

from pydantic_ai_factory import (
    Artifact,
    Checkpoint,
    Evidence,
    Factory,
    Goal,
    MemoryStore,
    Verdict,
    failed,
    gate,
    passed,
    station,
)


class ReleaseNote(BaseModel):
    headline: str
    summary: str


writer = Agent(
    "anthropic:claude-opus-5-5",
    name="writer",
    output_type=ReleaseNote,
    instructions="Draft a short, factual launch note.",
    capabilities=[Caching(), Planning(), DetectLoops(), WrapUpAtLimits()],
)


@gate(version="1")
def has_concise_headline(output: Artifact[ReleaseNote], _evidence: Evidence) -> Verdict:
    headline = output.payload.headline.strip()
    if headline and len(headline) <= 80:
        return passed("headline is concise")
    return failed("headline must be non-empty and at most 80 characters")


draft = station(
    writer,
    name="draft",
    gate=has_concise_headline,
    approval=Checkpoint(reason="Sign off before publishing"),
)
notes = Factory("notes", [draft])
store = MemoryStore()

goal = Goal(
    "Announce pydantic-ai-factory v0.4.0.",
    criteria=("Headline is at most 80 characters.",),
)

waiting = notes.run_sync(goal, store=store)
print(waiting.outcome, waiting.waiting.kind)
#> waiting approval

done = notes.resume_sync(waiting.approve(by="ada"), store=store)
print(done.outcome, done.output.headline)
#> passed Pydantic AI Factory v0.4.0
```

Read [Getting started](https://hnrly.github.io/pydantic-ai-factory/getting-started/) for a multi-station factory with Pydantic AI Harness `Coder`, read-only review, and `SQLiteStore`.

## Mental model

Did the station run? Did its output pass a gate that reads real evidence? A factory records both facts separately and never lets a model decide its own gate.

| Concept | Role in a factory |
|---|---|
| `Goal` | What the factory commits to: objective, measurable `Criterion` records, constraints, `out_of_scope`, and `goal.as_capability()` for Pydantic AI Harness `Goal`. |
| `Signal` | Typed external work arriving via webhooks, cron, GitHub, or Slack, routed through `SignalSink` (`InProcessSignalSink`, `DBOSSignalSink`, `TemporalSignalSink`) into `Factory.intake`. |
| `Factory` | Frozen, statically validated definition of stations, bounded `Rework`, `Route` branching, `Parallel` fan-out, and `Budget` limits. |
| `Station` | One bounded job with typed input and output; runs zero, one, or several ordinary Pydantic AI agents via `ctx.run_agent(...)`. |
| `Gate` | Plain Python code that judges recorded `Evidence` and returns a `Verdict` (`passed` or `failed`). A model never decides a gate. |
| `Checkpoint` | Conditional plain-code human sign-off (`approval=True` is shorthand for `Checkpoint()`), recording `approvers`, `reason`, and structured `FeedbackUnit`s. |
| `Artifact` | Immutable, content-addressed record of every station output and piece of evidence, persisted in `MemoryStore`, `LocalStore`, `SQLiteStore`, `PostgresStore`, or `ObjectArtifactStore`. |
| `Methodology` | A Pydantic AI `AbstractCapability` with bundled `SKILL.md` + progressive `references/` (`read_files=True`, layered `skills_dir` overrides), recorded evidence, and a plain-code gate (`ElephantGoldfish`, `CompartmentalizedReview`, `HoldoutVerification`, `AdversarialRefinement`, `VerificationBeforeCompletion`, `CompoundLearning`, `FreshContextLoop`). |
| `FactoryRuntime` | Execution backend chosen at call time: `InProcessRuntime` (with Harness `StepPersistence` crash recovery), `DBOSRuntime`, or workflow-level `TemporalRuntime` (`FactoryRunWorkflow`). |

"Capability" always means Pydantic AI's own `AbstractCapability`. The library adds no second meaning.

## Install matrix

`pydantic-ai-factory` is the generic core (no software words, zero imports from domain packages). Companion packages and infrastructure adapters install as clean extras:

| Install command | Adds |
|---|---|
| `pip install pydantic-ai-factory` | Generic core: `Factory`, `Station`, `Gate`, `Checkpoint`, `Goal`, `Signal`, `Budget`, `Route`, `Parallel`, `InProcessRuntime`, `SQLiteStore`, zero-config core methodologies |
| `pip install "pydantic-ai-factory[software]"` | **Experimental** four-station `SoftwareFactory` (`pydantic-ai-factory-software`): Design, Build, Quality, Release, `|`-composable `SoftwareMethodologies` packs, workspaces, and `factory` CLI |
| `pip install "pydantic-ai-factory[evals]"` | Evaluation framework (`pydantic-ai-factory-evals`): 3-port harness, simulated stakeholder, Git-SHA replay benchmarks, Pareto frontiers, production scorers, paper-cut collector |
| `pip install "pydantic-ai-factory[dbos]"` | Durable execution via `DBOSRuntime` & `DBOSSignalSink` on Pydantic AI `DBOSDurability` |
| `pip install "pydantic-ai-factory[temporal]"` | Durable execution via `TemporalRuntime` (`FactoryRunWorkflow`) & `TemporalSignalSink` on Pydantic AI `TemporalDurability` |
| `pip install "pydantic-ai-factory[postgres]"` | Production `PostgresStore` with JSONB runs, CAS writes, `v1` schema migrations, and pruning |
| `pip install "pydantic-ai-factory[s3]"` | `ObjectArtifactStore` backed by Pydantic AI Harness `S3MediaStore` (S3 / R2 / GCS) |
| `pip install "pydantic-ai-factory[web]"` | FastAPI web board (`board_app`) with live SSE, RBAC (`CheckpointAuthorizer`), secret redaction, and `trigger_router` |
| `pip install "pydantic-ai-factory[ofs]"` | Warp Open Factory Spec directory loader/exporter (`load_ofs`, `load_ofs_directory`, `load_ofs_bundle`, `export_ofs_directory`) plus backwards-compatible single-file `factory.yaml` (`export_ofs`) |
| `pip install "pydantic-ai-factory[coder]"` | Pydantic AI Harness `Coder` file-editing and shell tools for code-writing stations |

## Try the Software Factory (experimental)

`pydantic-ai-factory-software` is an **experimental** composable four-station software factory (**Design → Build → Quality → Release**) built on the core, with a fast lightweight default, `|`-composable `SoftwareMethodologies` packs (`bare()`, `superpowers()`, `spec_kit(...)`, `compound()`, `bug_fix()`, `rigorous()`), uniform `methods=` on every station builder, and isolated git-worktree, Docker, or cloud-sandbox workspaces.

```bash
pip install "pydantic-ai-factory[software]"
factory run "A to-do list web page where I can add tasks and tick them off." --offline
# or compose methodology packs from the CLI:
factory run "Fix stale cache invalidation" --methodology bug_fix+compound --offline
```

That drafts a design and asks you to approve it — with no model key required. In Python:

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory, compound, superpowers

software = SoftwareFactory(
    "anthropic:claude-opus-5-5",
    methodologies=superpowers() | compound(),
)
run = software.run_sync(
    "A to-do list web page where I can add tasks and tick them off.",
    store=MemoryStore(),
)
print(run.waiting.kind, run.waiting.output.title)
#> approval To-do list
```

See [The software factory](https://hnrly.github.io/pydantic-ai-factory/software-factory/) for all four stations, methodology packs, and workspace isolation.

## Coding agent plugin & skills

Install the `factory` plugin so Claude Code, Codex, Cursor, and [agentskills.io](https://agentskills.io)-compatible agents have up-to-date `pydantic-ai-factory` and `SoftwareFactory` skills (`building-ai-factories` and `building-software-factories`), modeled on [`pydantic/skills`](https://github.com/pydantic/skills):

```bash
# Claude Code
claude plugin marketplace add hnrly/pydantic-ai-factory
claude plugin install factory@pydantic-ai-factory

# Cross-agent skills (agentskills.io)
npx skills add hnrly/pydantic-ai-factory
```

See [Coding agent skills](https://hnrly.github.io/pydantic-ai-factory/coding-agent-skills/) for Codex, Cursor, and pairing with Pydantic's official `ai` and `pydantic-ai-harness` plugins.

## Examples

Runnable offline factories in [`examples/`](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples):

- **Non-software AI factories** (built solely on the generic core + custom `SKILL.md` skills): [Investment Memo](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/investment-memo-factory) · [Incident Response](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/incident-response-factory) · [Content Engine](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/content-engine-factory) · [Support Escalation](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/support-escalation-factory) · [Compliance Review](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/compliance-review)
- **Software factories**: [Bug Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/bug-factory) · [Feature Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/feature-factory) · [Spec Kit Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/spec-kit-factory) · [Autonomous Fix Loop](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/autonomous-fix-loop) · [Software Factory Web App](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/software-factory-app)

## Documentation

Full documentation lives at **[hnrly.github.io/pydantic-ai-factory](https://hnrly.github.io/pydantic-ai-factory/)**:

- **Start here**: [Overview](https://hnrly.github.io/pydantic-ai-factory/) · [Getting started](https://hnrly.github.io/pydantic-ai-factory/getting-started/) · [Coding agent skills](https://hnrly.github.io/pydantic-ai-factory/coding-agent-skills/)
- **Core concepts**: [Factories](https://hnrly.github.io/pydantic-ai-factory/factories/) · [Stations](https://hnrly.github.io/pydantic-ai-factory/stations/) · [Agents](https://hnrly.github.io/pydantic-ai-factory/agents/) · [Gates](https://hnrly.github.io/pydantic-ai-factory/gates/) · [Approvals & Checkpoints](https://hnrly.github.io/pydantic-ai-factory/approvals/) · [Goals & Signals](https://hnrly.github.io/pydantic-ai-factory/goals/) · [Runtimes (DBOS & Temporal)](https://hnrly.github.io/pydantic-ai-factory/runtime/) · [Stores](https://hnrly.github.io/pydantic-ai-factory/stores/) · [Methodologies](https://hnrly.github.io/pydantic-ai-factory/methodologies/)
- **Software Factory (experimental)**: [Overview](https://hnrly.github.io/pydantic-ai-factory/software-factory/) · [Design](https://hnrly.github.io/pydantic-ai-factory/design-station/) · [Build](https://hnrly.github.io/pydantic-ai-factory/build-station/) · [Quality](https://hnrly.github.io/pydantic-ai-factory/quality-station/) · [Release](https://hnrly.github.io/pydantic-ai-factory/release-station/)
- **Operate & measure**: [Operating & security](https://hnrly.github.io/pydantic-ai-factory/operating/) · [Deploying](https://hnrly.github.io/pydantic-ai-factory/deploying/) · [Web board](https://hnrly.github.io/pydantic-ai-factory/board/) · [Triggers](https://hnrly.github.io/pydantic-ai-factory/triggers/) · [Open Factory Spec](https://hnrly.github.io/pydantic-ai-factory/ofs/) · [Observability](https://hnrly.github.io/pydantic-ai-factory/observability/) · [Evals](https://hnrly.github.io/pydantic-ai-factory/evals/) · [Software Factory Evals](https://hnrly.github.io/pydantic-ai-factory/measuring/)
- **Project**: [Roadmap](https://hnrly.github.io/pydantic-ai-factory/roadmap/) · [Decisions](https://hnrly.github.io/pydantic-ai-factory/decisions/) · [Changelog](https://github.com/hnrly/pydantic-ai-factory/blob/main/CHANGELOG.md) · [Security](https://github.com/hnrly/pydantic-ai-factory/blob/main/SECURITY.md)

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
npm --prefix web/board ci && npm --prefix web/board run build  # the web board; needs Node 22
npm --prefix site ci && npm --prefix site run build            # the docs site; needs Node 22
```

See [Contributing](https://hnrly.github.io/pydantic-ai-factory/contributing/) for how changes are shaped and reviewed.

## Licence

MIT. Built in public by [hnrly](https://hnrly.com). This project is independent and is not affiliated with Pydantic.
