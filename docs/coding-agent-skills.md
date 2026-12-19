---
title: Coding agent skills
description: Install the Pydantic AI Factory plugin and cross-agent skills for Claude Code, Codex, Cursor, and agentskills.io-compatible coding agents.
---

# Coding agent skills

Install the **Pydantic AI Factory** plugin so coding agents such as [Claude Code](https://claude.com/claude-code), [Codex](https://openai.com/codex), and [Cursor](https://cursor.com) have current `0.4.0` framework patterns when they build factories for you.

The plugin follows the same marketplace and skill layout as Pydantic's official [`pydantic/skills`](https://github.com/pydantic/skills) repository, pairing a concise `SKILL.md` entry point with progressive `references/` guides loaded on demand.

## Included skills

| Skill | Covers |
|---|---|
| `building-ai-factories` | Core `pydantic-ai-factory`: `Goal`, `Signal`, `Station`, `Gate`, `Checkpoint`, `Factory`, `Route`, `Parallel`, `Rework`, `Budget`, custom `Methodology` capabilities with bundled `SKILL.md` skills, `InProcessRuntime` + `StepPersistence`, `DBOSRuntime`, `TemporalRuntime`, production stores, triggers, web board, OFS `factory.yaml`, and offline testing. |
| `building-software-factories` | Experimental `pydantic-ai-factory-software`: `SoftwareFactory` (Design, Build, Quality, Release), `|`-composable `SoftwareMethodologies` packs (`bare()`, `superpowers()`, `spec_kit(...)`, `compound()`, `bug_fix()`, `rigorous()`), isolated workspaces (`GitWorktreeWorkspace`, `DockerWorkspace`, cloud sandboxes), `GitHubForge` / `StackedPRs`, and the `factory` CLI. |

Pair this plugin with Pydantic's official `ai` and `pydantic-ai-harness` plugins from `pydantic/skills` so your coding agent has full coverage of Pydantic AI agents, harness capabilities, and factory orchestration together.

## Install in Claude Code

Add this repository as a Claude Code plugin marketplace, then install the `factory` plugin:

```bash
claude plugin marketplace add hnrly/pydantic-ai-factory
claude plugin install factory@pydantic-ai-factory
```

To install Pydantic's official agent and harness skills alongside it:

```bash
claude plugin marketplace add pydantic/skills
claude plugin install ai@pydantic-skills
claude plugin install pydantic-ai-harness@pydantic-skills
```

## Install in Codex

Add the marketplace to Codex, then enable **Pydantic AI Factory** in the Codex plugin UI:

```bash
codex plugin marketplace add hnrly/pydantic-ai-factory
```

## Install in Cursor

Clone the repository and copy `plugins/factory` into Cursor's local plugins folder, then restart Cursor or run **Developer: Reload Window**:

```bash
git clone https://github.com/hnrly/pydantic-ai-factory.git
mkdir -p ~/.cursor/plugins/local
cp -R pydantic-ai-factory/plugins/factory ~/.cursor/plugins/local/factory
```

## Cross-agent skills (`agentskills.io`)

Standalone mirrors of every skill live in [`skills/`](https://github.com/hnrly/pydantic-ai-factory/tree/main/skills) for any coding agent that supports the [agentskills.io](https://agentskills.io) standard (including Gemini CLI, Codex, Cursor, and Claude Code):

```bash
npx skills add hnrly/pydantic-ai-factory
```

CI verifies that `skills/` stays byte-identical to `plugins/factory/skills/` and that every manifest version matches `pydantic_ai_factory.__version__`.
