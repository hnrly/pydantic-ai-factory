---
title: Roadmap
description: What Pydantic AI Factory can do today, what is being built next, and what it deliberately does not try to do.
---

# Roadmap

This page says what the library can do today and what comes next. The library is built in public, one station at a time. Each step ends with something you can run, and each has a write-up explaining the ideas behind it. Nothing below is a promise of a date.

## Today

The `0.4.0` pre-release covers the generic core, durable runtimes, production storage, the full four-station Software Factory (experimental), event triggers, the web board, Open Factory Spec interop, evaluation tooling, security hardening, and a non-software reference factory. The library is still pre-1.0, and breaking changes may be made in `0.x` releases until the API stabilises.

| You can | Read |
|---|---|
| Build a factory of your own, run a goal through it and approve the result | [Getting started](../getting-started.md) |
| Run the full Software Factory (Design, Build, Quality, Release) with composable methodology packs and isolated workspaces | [The software factory](../software-factory.md) |
| Declare typed stations, plain-code gates, conditional checkpoints, budgets, routes, and parallel branches | [Stations](../stations.md), [Gates](../gates.md), [Factories and rework](../factories.md) |
| Run durably with local crash recovery, DBOS, or Temporal | [Runtime](../runtime.md) |
| Persist runs and artifacts in SQLite, Postgres, or S3-compatible object storage with v1 schema locks and `VersionedFactory` draining | [Stores](../stores.md) |
| Wait for a person to approve, settle an escalation or answer an agent's tool call, and resume from the store in another process | [Approvals and escalation](../approvals.md) |
| Commit to a goal, or turn webhooks, cron schedules, GitHub, and Slack events into typed signals | [Goals and signals](../goals.md), [Triggers](../triggers.md) |
| Load and export Warp Open Factory Spec directories and `factory.yaml` definitions | [Open Factory Spec](../ofs.md) |
| Write a way of working as a capability (Elephant Goldfish, Compartmentalized Review, Holdout Verification, Adversarial Refinement, Verification Before Completion, Compound Learning, Fresh Context Loop) | [Methodologies](../methodologies.md), [Elephant Goldfish](../elephant-goldfish.md) |
| Serve a multi-tenant web board with live SSE, RBAC, cost badges, and default secret redaction | [Serving a board](../board.md), [Board access](../board-access.md), [Security](../security.md) |
| See a run as an OpenTelemetry trace and run a 100-run concurrent load test | [Observability](../observability.md), [Running in production](../operating.md) |
| Measure factories with Git-SHA replay benchmarks, Pareto frontiers, and continuous production scorers | [Measuring factories and stations](../evals.md), [Software Factory Evals](measuring.md) |

## Next

| Step | What it adds |
|---|---|
| **0.4 release & API stabilisation** | Ship `0.4` as the next `0.x` minor release while gathering feedback; breaking changes remain possible until the core API stabilises for a future `1.0`. |
| **Additional domain factories** | More reference factories beyond Software and Compliance Review, built solely on the generic core. |
| **Expanded forge and sandbox adapters** | Additional code hosts and cloud sandbox integrations as Pydantic AI Harness adds them. |

## Not planned

Some things are left out on purpose.

- **Autonomy by default.** A person approves. The library records who, what and when. Stations that act without approval will always be a choice you make explicitly.
- **A workflow engine.** A factory runs in-process by default. Durable execution comes from adapters to engines that already exist (`DBOSRuntime` and `TemporalRuntime`). The optional `serve` module ships one simple queue, `SQLiteDispatcher`, and a worker for it, so that a factory can be served without writing a queue. It never retries, and it holds no workflow state beyond one row per job.
- **An agent framework.** Pydantic AI is the agent framework. This library is the layer above it.
- **Self-modifying factories.** A factory may propose a change to a methodology from what it has learned. It does not apply one without a person.

## How the work is done

Every change is a small pull request with its own tests and its own documentation page, so it can be read as a developer would read it. The [decisions](decisions.md) page records why the foundations are shaped as they are. [Contributing](contributing.md) explains how to take part.
