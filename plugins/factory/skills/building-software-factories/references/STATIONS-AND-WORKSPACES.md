# Software Factory Stations & Workspaces

## The Four Stations

`SoftwareFactory` wires up to four stations depending on what options you pass (`workspace`, `forge`, or explicit station overrides `design=`, `build=`, `quality=`, `release=`):

| Station | Builder | Output | Gate |
|---|---|---|---|
| Design | `design_station(model, ...)` | `Design` | `design_is_buildable` + methodology gates |
| Build | `build_station(model, workspace=..., ...)` | `BuildBundle` | `make_build_gate(...)` / `build_is_valid` |
| Quality | `quality_station(model, workspace=..., ...)` | `QualityReport` | `make_quality_gate(...)` / `quality_is_verified` |
| Release | `release_station(model, forge=..., ...)` | `ReleaseReport` | `make_release_gate(...)` / `release_is_ready` |

Every station builder accepts a uniform `methods: Sequence[AbstractCapability[Any]] = ()` parameter so you can attach any core or SDLC methodology directly, and can be placed inside your own custom `Factory(...)`:

```python
from pydantic_ai_factory import Factory
from pydantic_ai_factory_software import (
    GitWorktreeWorkspace,
    build_station,
    design_station,
    quality_station,
)
from pydantic_ai_factory_software.methodologies import SystematicDebugging, TestDriven

ws = GitWorktreeWorkspace(".")
bug_factory = Factory(
    "bug-fix",
    [
        design_station("anthropic:claude-opus-5-5", workspace=ws, method=None),
        build_station(
            "anthropic:claude-opus-5-5",
            workspace=ws,
            checks=(("tests", "pytest -q"),),
            methods=(SystematicDebugging(), TestDriven()),
        ),
        quality_station("anthropic:claude-opus-5-5", workspace=ws, checks=(("tests", "pytest -q"),)),
    ],
)
```

## Workspace Isolation (`pydantic_ai_factory_software.workspaces`)

| Workspace | When to use |
|---|---|
| `GitWorktreeWorkspace(repo_path)` | **Local default**: isolates each run on its own git worktree branch; pairs with `worktree_permissions()` (`Permissions('auto')`). |
| `DockerWorkspace(...)` | **CI & unattended runs**: wraps Pydantic AI Harness `DockerSandbox` with `--network none` by default so build/test commands cannot reach host or network. |
| `CloudSandboxWorkspace` | Protocol satisfied by Pydantic AI Harness cloud sandboxes (`ModalSandbox`, `E2BSandbox`, `SpritesSandbox`, `SmolSandbox`). |

Use `ensure_workspace_capability(ws)` to validate workspace capabilities before running.

## Quality Station & `RiskPolicy` Green Lane

`quality_station` verifies an immutable `BuildBundle` with:
1. `CleanRoomRunner` deterministic checks (`checks=(("tests", "pytest"), ...)`).
2. `CompartmentalizedReview` (read-only staged review).
3. Optional `HoldoutVerification` (hidden verification checks).
4. `RiskPolicy` (matching `DEFAULT_HIGH_RISK_PATTERNS` or custom glob patterns) driving a conditional `Checkpoint`: low-risk changes pass through the Green Lane automatically, while high-risk paths pause for human sign-off.

## Release Station, `GitHubForge`, `StackedPRs` & `CIHealer`

Pass `forge=GitHubForge(...)` to `SoftwareFactory` or `release_station`:
- Opens a single PR or splits changes into `StackedPRs` (`StackSlice`) with check evidence (`PullRequestRef`, `CICheckStatus`).
- `CIHealer` performs bounded CI self-healing (`DEFAULT_MAX_CI_HEAL_ROUNDS = 2`) when checks fail.
- Does **not** auto-merge by default — produces a `ReleaseReport` ready for human review and merge.
