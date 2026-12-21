---
title: To-do list brief
description: A one-page brief that the factory command turns into a design, which then waits for a person to approve it.
---

# To-do list brief

This example is a brief, not code. It asks for a small to-do list web page. The [`factory` command](../software-factory.md#from-the-terminal) reads it, designs the page and waits for a person to approve the design.

It is the quickest way to watch the [software factory](../software-factory.md) work end to end. CI runs it on every change.

## Run it

From the root of the repository, with no model key:

```bash
uv run factory run --brief examples/todo-list/brief.md --offline
```

`--offline` uses a scripted model, so the design shows that the factory works, not how a real model behaves. The command prints the design and asks you to approve it, ask for changes or reject it. An approved design is written to `designs/to-do-list.md`.

To decide later, save the waiting run instead. The command prints the line that answers it:

```bash
uv run factory run --brief examples/todo-list/brief.md --offline --no-input
uv run factory resume <run id> --approve --offline
```

Drop `--offline` and set a model key to run it on a real model.

## The brief

The whole example is this file:

```text
A to-do list web page where I can add tasks and tick them off.

Type a task and press Enter to add it to the list. Tick a task's box to mark it done,
and untick it to bring it back. Pressing Enter on a blank task adds nothing. The list,
and which tasks are ticked, stays the same after the page is reloaded.

Keep it to one page that opens in a browser with nothing to install. No accounts, no
sharing between devices and no due dates.
```

A good brief says what the thing does, what counts as done and what is out of scope. The [Design station](../design-station.md) writes numbered acceptance criteria from it.

See the folder on GitHub: [examples/todo-list](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/todo-list).
