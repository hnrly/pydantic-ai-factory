---
title: Open Factory Spec (OFS)
description: Load, run, and export Warp Open Factory Spec directories and single-file factory.yaml manifests.
---

# Open Factory Spec (OFS)

`pydantic_ai_factory.ofs` provides a loader and exporter for **Warp Open Factory Spec (OFS) directories** (`schemaVersion: "0.2.0"`, plus `"0.1"` and `"v1alpha1"` compatibility) alongside the backwards-compatible **single-file YAML manifest** (`ofs_version: "0.1"`). Install it with the `[ofs]` extra:

```bash
pip install "pydantic-ai-factory[ofs]"
```

The core remains Python-first. Real Warp OFS `.md` worker, stage, and skill files compile directly into executable Pydantic AI `Agent`s, `pydantic_ai_harness.Skills(..., read_files=True)`, typed `Station`s, `Factory`, and `Trigger` bindings.

## Loading a Warp OFS directory

`load_ofs(path)` auto-detects whether `path` is a Warp OFS directory or a single-file YAML manifest. Use `load_ofs_directory(...)` for an explicit `Factory`, or `load_ofs_bundle(...)` when you also want the compiled typed triggers (`CronTrigger`, `GitHubTrigger`, `SlackTrigger`, `WebhookTrigger`), worker agents, and structured Warp metadata (`runners`, `webhooks`, `automations`, `scorers`, `benchmarks`).

Supported Warp OFS directory layout:

| Path | Maps to |
|---|---|
| `factory.yaml` | Factory identity, `repositories`, `workerDefaults`, `scorerDefaults`, `blueprint`, and optional `x-pydantic-factory:` bindings |
| `stages/*.md` | Blueprint stage prompts and `Station` bindings (gate, budget, rework, checkpoint, methodology) |
| `workers/<name>/worker.md` | Pydantic AI `Agent` with prompt body, model/harness config, and inherited `workerDefaults` |
| `skills/<skill>/SKILL.md` and `workers/<name>/skills/<skill>/SKILL.md` | Layered `pydantic_ai_harness.Skills(..., read_files=True)` (worker-scoped skills override factory-wide skills) |
| `automations/<name>/automation.md` | `CronTrigger`, `GitHubTrigger`, `SlackTrigger`, or `WebhookTrigger` plus structured `OFSAutomationSpec` |
| `webhooks/<name>.yaml` | `WebhookTrigger` signing & header configuration plus structured `OFSWebhookSpec` |
| `runners/<name>.yaml` | Validated `OFSRunnerSpec` metadata |
| `scorers/<slug>/scorer.md` | Validated `OFSScorerSpec` metadata |
| `benchmarks/<suite>/suite.yaml` + `tasks/<task>.yaml` | Validated `OFSBenchmarkSuiteSpec` metadata |

```python
import tempfile
from pathlib import Path

from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Goal, MemoryStore
from pydantic_ai_factory.ofs import load_ofs, load_ofs_bundle

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "briefs-factory"
    (root / "stages").mkdir(parents=True)
    (root / "workers" / "lead").mkdir(parents=True)
    (root / "skills" / "concise").mkdir(parents=True)

    (root / "factory.yaml").write_text(
        'schemaVersion: "0.2.0"\n'
        "name: briefs\n"
        "workerDefaults:\n"
        "  model: test\n"
        "blueprint:\n"
        "  worker: lead\n"
        "  start:\n"
        "    to: draft\n"
        "  stages:\n"
        "    draft:\n"
        "      worker: lead\n"
        "      prompt: stages/draft.md\n"
        "      to: []\n",
        encoding="utf-8",
    )
    (root / "stages" / "draft.md").write_text(
        "---\ndescription: Draft the brief\n---\nDraft a concise brief.\n",
        encoding="utf-8",
    )
    (root / "workers" / "lead" / "worker.md").write_text(
        "---\nworkerRole: foreman\nmodel: test\n---\nYou are the lead writer.\n",
        encoding="utf-8",
    )
    (root / "skills" / "concise" / "SKILL.md").write_text(
        "---\nname: concise\ndescription: Keep prose tight.\n---\nPrefer short sentences.\n",
        encoding="utf-8",
    )

    bundle = load_ofs_bundle(root, model=TestModel(call_tools=[], custom_output_text="Ready."))
    factory = load_ofs(root, model=TestModel(call_tools=[], custom_output_text="Ready."))
    run = factory.run_sync(Goal("Summarise Q4"), store=MemoryStore())
    print(bundle.spec.name, run.outcome)
    #> briefs passed
```

## Security defaults

- **Registry-only resolution (`allow_imports=False`)**: by default, `load_ofs`, `load_ofs_directory`, `load_ofs_bundle`, `loads_ofs`, and `compile_ofs` resolve gates and methodologies strictly from explicit registries (`gates={...}`, `methodologies={...}`) and the seven built-in core methodologies (`elephant_goldfish`, `compartmentalized_review`, `holdout_verification`, `adversarial_refinement`, `verification_before_completion`, `compound_learning`, and `fresh_context_loop`). Pass `allow_imports=True` only for trusted manifests that reference dotted `module:attr` Python paths.
- **Contained path resolution**: every file reference inside a Warp OFS directory (stage prompts, skill directories, worker files, automations, webhooks, runners, scorers, benchmarks) is resolved through `resolve_contained_realpath`. Relative traversal (`..`), absolute paths, and symlinks pointing outside the OFS directory root raise `OFSPathError`.
- **Strict YAML and schema checks**: duplicate YAML keys are rejected, unknown core fields must carry an `x-` prefix, and credential-bearing webhook delivery headers are refused.

## Exporting a Warp OFS directory

`export_ofs_directory(factory_or_bundle, target_dir)` writes a valid Warp OFS `0.2.0` directory (`factory.yaml`, `stages/*.md`, `workers/<name>/worker.md`, plus skills, runners, webhooks, automations, scorers, and benchmarks when exporting an `OFSDirectoryBundle`) that round-trips cleanly back through `load_ofs_directory`:

```python
import tempfile
from pathlib import Path

from pydantic_ai import Agent

from pydantic_ai_factory import Factory, station
from pydantic_ai_factory.ofs import export_ofs_directory, load_ofs_directory

drafter = Agent("test", name="drafter", instructions="Draft a concise brief.")
factory = Factory("briefs", [station(drafter, name="draft")])

with tempfile.TemporaryDirectory() as tmp:
    out_dir = export_ofs_directory(factory, Path(tmp) / "briefs-ofs", default_model="test")
    reloaded = load_ofs_directory(out_dir, model="test")
    print((out_dir / "factory.yaml").is_file(), reloaded.name)
    #> True briefs
```

## Single-file YAML manifest (backwards compatibility)

Single-file `factory.yaml` manifests (`ofs_version: "0.1"`) remain fully supported through `load_ofs(file_path)`, `loads_ofs`, `parse_ofs`, `compile_ofs`, `export_ofs`, `dumps_ofs`, and `dump_ofs`. Each station worker uses Pydantic AI's native `AgentSpec`, compiled via `Agent.from_spec()`, with Python-native bindings under `x-pydantic-factory:`:

```python
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Gate, Goal, MemoryStore, Verdict
from pydantic_ai_factory.ofs import loads_ofs

SPEC = """
ofs_version: "0.1"
name: briefs
stations:
  - name: draft
    worker:
      name: drafter
      instructions: Draft a concise brief.
    x-pydantic-factory:
      gate: non_empty
      methodology: compound_learning
      output_format: markdown
"""

non_empty = Gate(
    "non_empty",
    "1",
    lambda art, _ev: Verdict(judgement="passed", reasons=("Non-empty.",))
    if str(art.payload).strip()
    else Verdict(judgement="failed", reasons=("Empty.",)),
)
factory = loads_ofs(
    SPEC,
    model=TestModel(call_tools=[], custom_output_text="Ready."),
    gates={"non_empty": non_empty},
)
run = factory.run_sync(Goal("Summarise Q4"), store=MemoryStore())
print(run.outcome)
#> passed
```
