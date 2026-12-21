---
title: Examples
description: Complete factories in the repository's examples folder, each with what it shows, how to run it and its key code.
---

# Examples

Each example is a complete factory in the repository's [`examples`](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples) folder. Each page says what the example shows, how to run it and which code matters.

Every example runs offline. Its tests use a scripted model, so no model key is needed.

## Software factories

These build on the [software factory](../software-factory.md) and its methodology packs.

| Example | What it shows |
|---|---|
| [To-do list brief](todo-list.md) | The `factory` command, run on a one-page brief. |
| [Software factory app](software-factory-app.md) | The software factory served as a board, with a separate worker. |
| [Feature factory](feature-factory.md) | Two packs joined with `\|`: `superpowers() \| compound()`. |
| [Bug factory](bug-factory.md) | A bug report signal turned into a goal, with `bug_fix() \| compound()`. |
| [Spec Kit factory](spec-kit-factory.md) | A build held to a written constitution, with `spec_kit()`. |
| [Autonomous fix loop](autonomous-fix-loop.md) | A repair loop for failing CI, built up from `bare()`. |

## Factories for other work

These use only the core library and Pydantic AI. They import nothing from the software factory.

| Example | What it shows |
|---|---|
| [Compliance review](compliance-review.md) | Typed stations, a plain-code gate, rework and an optional human sign-off. |
| [Content engine](content-engine-factory.md) | Parallel drafts, adversarial refinement and hidden holdout checks. |
| [Incident response](incident-response-factory.md) | A route to one of two tracks, and approval only for P1 incidents. |
| [Investment memo](investment-memo-factory.md) | Parallel diligence, then a memo challenged by fresh reviewers. |
| [Support escalation](support-escalation-factory.md) | A route by churn risk, and approval only for large credits. |
