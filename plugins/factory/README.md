# factory

Build typed, durable AI factories with [Pydantic AI Factory](https://hnrly.github.io/pydantic-ai-factory/).

## Features

- **`building-ai-factories`**: Core `pydantic-ai-factory` patterns — `Goal`, `Signal`, `Station`, `Gate`, `Checkpoint`, `Factory`, `Route`, `Parallel`, `Rework`, `Budget`, custom `Methodology` capabilities with bundled `SKILL.md` skills, `InProcessRuntime` + `StepPersistence`, `DBOSRuntime`, `TemporalRuntime`, production stores, triggers, web board, OFS `factory.yaml`, and offline testing.
- **`building-software-factories`**: Experimental `pydantic-ai-factory-software` patterns — `SoftwareFactory`, Design / Build / Quality / Release stations, `|`-composable `SoftwareMethodologies` packs, isolated workspaces (`GitWorktreeWorkspace`, `DockerWorkspace`, cloud sandboxes), `GitHubForge` / `StackedPRs`, and the `factory` CLI.

Pair this plugin with Pydantic's official `ai` and `pydantic-ai-harness` plugins from [`pydantic/skills`](https://github.com/pydantic/skills) for core Pydantic AI agent and harness capability guidance.

## Install

### Claude Code

```bash
claude plugin marketplace add hnrly/pydantic-ai-factory
claude plugin install factory@pydantic-ai-factory
```

### Codex

```bash
codex plugin marketplace add hnrly/pydantic-ai-factory
```

Then enable **Pydantic AI Factory** in Codex's plugin UI.

### Cursor

```bash
git clone https://github.com/hnrly/pydantic-ai-factory.git
mkdir -p ~/.cursor/plugins/local
cp -R pydantic-ai-factory/plugins/factory ~/.cursor/plugins/local/factory
```

Then restart Cursor or run **Developer: Reload Window**.

### Cross-Agent Skills (agentskills.io)

Standalone mirrors of every skill live in [`skills/`](../../skills/) for any agent that supports the [agentskills.io](https://agentskills.io) standard:

```bash
npx skills add hnrly/pydantic-ai-factory
```
