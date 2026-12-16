---
title: Build
description: The station that implements an approved design in an isolated workspace and returns an immutable BuildBundle.
---

# Build

Build is the second station of the [software factory](software-factory.md). It takes an approved [design](design-station.md) (or a plain prompt), runs a coding agent built natively on Pydantic AI Harness's `Coder` inside an isolated workspace, and hands on an immutable `BuildBundle` artifact.

## Workspace isolation

Build never mutates a developer's active checkout by default:

- **Local default:** `GitWorktreeWorkspace(repo_path)` creates an ephemeral `git worktree` served via Pydantic AI's `LocalWorkspaceBackend`, paired automatically with `worktree_permissions()` (`Permissions('auto')`) so destructive or network commands pause for human approval.
- **CI / unattended containers:** `DockerWorkspace(image=..., repo_path=...)` wraps Pydantic AI Harness's `DockerSandbox` with `--network none` by default (`allow_internet_access=False`).
- **Cloud sandboxes:** `CloudSandboxWorkspace` is a structural protocol (`get_workspace` + `destroy`) satisfied natively by Pydantic AI Harness cloud sandbox capabilities (`ModalSandbox`, `E2BSandbox`, `DaytonaSandbox`, `RenderSandbox`, `SpritesSandbox`, `BoxdSandbox`, `OpenSandbox`).

## Output artifact and gate

Build never hands off a mutable directory path. It returns a frozen `BuildBundle` containing:

- `base_sha`: the commit SHA the build started from.
- `git_patch`: unified diff against `base_sha` (including newly created files).
- `changed_files`: sorted POSIX paths relative to the workspace root.
- `validation`: a `ValidationReport` of inner-loop checks (`CheckResult` entries).
- `summary` and `notes`: the builder's wrap-up.
- `workspace_snapshot_ref`: optional snapshot/worktree reference.

`build_is_valid` checks the bundle in plain code: `base_sha` is present, the diff is non-empty, every recorded validation check passed, and no forbidden secret paths (`.env`, `*.pem`, `*.key`, etc.) were touched.

```python
from pydantic_ai_factory import Artifact, Evidence, Producer
from pydantic_ai_factory_software import BuildBundle, CheckResult, ValidationReport, build_is_valid

bundle = BuildBundle(
    base_sha="a1b2c3d",
    git_patch="diff --git a/app.py b/app.py\n+def greet() -> str:\n+    return 'hello'\n",
    changed_files=("app.py",),
    validation=ValidationReport(
        checks=(CheckResult(name="pytest", command="pytest -q", exit_code=0, passed=True),)
    ),
)

artifact = Artifact.create(bundle, produced_by=Producer(station="build", run_id="demo"))
decision = build_is_valid.evaluate(artifact, Evidence())
print(decision.judgement)
#> passed
```

## Build methodologies

`pydantic_ai_factory_software.methodologies` ships zero-config methodologies whose default `SKILL.md` files are bundled via `importlib.resources` (no `skills_dir` required), alongside convenient re-exports of core generic methodologies such as `ElephantGoldfish`:

- **`InnerLoopValidation`**: discovers `.factory/validation.yaml` (or `.yml`) in the workspace, runs fast deterministic checks via Pydantic AI's `Workspace`, auto-fixes failures with bounded `ModelRetry` rounds, and records a `ValidationReport` checked by a plain-code gate.
- **`TestDriven`**: enforces Red → Green → Refactor by observing test commands run in the workspace and proving a failing test run occurred before a passing test run.
- **`SpecDriven`**: guides implementation against the approved `Design`, optionally enforces project `constitution` principles and OpenSpec-style `delta_mode` (`ADDED`/`MODIFIED`/`REMOVED`), and verifies coverage recorded via `record_spec_coverage`.
- **`SystematicDebugging`**: enforces four-phase root-cause investigation (reproduction, pattern analysis, single-variable hypotheses with architectural escalation, and regression-tested minimal fixes).
- **`CodeSimplification`**: runs a focused, behaviour-preserving simplification pass over recently changed files verified by re-running tests.

```python
from pydantic_ai_factory_software.methodologies import (
    CodeSimplification,
    ElephantGoldfish,
    InnerLoopValidation,
    SpecDriven,
    SystematicDebugging,
    TestDriven,
    list_software_methodologies,
)

print(list_software_methodologies())
"""
(
    'inner_loop_validation',
    'test_driven',
    'spec_driven',
    'systematic_debugging',
    'code_simplification',
    'elephant_goldfish',
    'compartmentalized_review',
    'holdout_verification',
    'adversarial_refinement',
    'verification_before_completion',
    'compound_learning',
    'fresh_context_loop',
)
"""
```
