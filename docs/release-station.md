---
title: Release Station & Presets
description: GitHub PR and stacked-PR creation with bounded CI self-healing and 3-tier SoftwareFactory presets.
---

# Release Station & SoftwareFactory Presets

`release_station` turns an approved `QualityReport` into one or more GitHub pull
requests and runs bounded CI self-healing before handing off to a human reviewer.
Pull requests are never auto-merged by default.

## Quick start

```python
from dataclasses import dataclass, field

from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import (
    BuildBundle,
    CICheckStatus,
    CheckResult,
    PullRequestRef,
    QualityReport,
    ReleaseReport,
    ValidationReport,
    release_station,
)


@dataclass
class InMemoryForge:
    opened: list[PullRequestRef] = field(default_factory=list)

    async def create_pull_request(
        self,
        *,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
        git_patch: str,
        draft: bool = False,
        base_sha: str | None = None,
    ) -> PullRequestRef:
        _ = (body, git_patch, base_sha)
        pr = PullRequestRef(
            number=len(self.opened) + 1,
            url=f"https://github.com/acme/repo/pull/{len(self.opened) + 1}",
            title=title,
            head_branch=head_branch,
            base_branch=base_branch,
            draft=draft,
        )
        self.opened.append(pr)
        return pr

    async def check_ci(self, pr: PullRequestRef) -> tuple[CICheckStatus, ...]:
        _ = pr
        return (CICheckStatus(name="pytest", status="passed"),)

    async def push_fix(self, pr: PullRequestRef, *, git_patch: str, message: str) -> None:
        _ = (pr, git_patch, message)


bundle = BuildBundle(
    base_sha="a" * 40,
    git_patch="diff --git a/app.py b/app.py\n+x = 1\n",
    changed_files=("app.py",),
    summary="Add retry helper",
    validation=ValidationReport(
        checks=(CheckResult(name="pytest", command="pytest", exit_code=0, passed=True),),
        attempts=1,
    ),
)
quality = QualityReport(bundle=bundle, clean_room=bundle.validation, green_lane=True)

station = release_station(forge=InMemoryForge(), base_branch="main")
store = MemoryStore()
result = station.run_sync(quality, store=store)
assert result.output_ref is not None
report = store.get_sync(result.output_ref, ReleaseReport).payload
print(result.outcome, report.ci_passed, report.auto_merged)
#> passed True False
```

## Stacked PRs and bounded CI self-healing

- **`StackedPRs(max_files_per_pr=12)`**: splits a large `BuildBundle.git_patch` by file
  into ordered pull requests chained bottom-to-top (`PR 1 -> main`, `PR 2 -> PR 1`, ...).
- **`ci_healer` + `max_ci_heal_rounds=2`**: when `forge.check_ci(pr)` reports failures,
  the station invokes `ci_healer` and pushes a repair commit up to two rounds before
  failing the `release_is_ready` gate so a human decides.
- **`GitHubForge(repo="owner/name")`**: production `Forge` implementation backed by
  isolated temporary git worktrees and `gh pr create` / `gh pr checks`.

## Composable `SoftwareFactory` configuration

1. **Lightweight default & packs**: `SoftwareFactory(model, workspace=...)` ships a fast default (`default_methodologies()`), or pass `methodologies=` with `|`-composable `SoftwareMethodologies` packs (`bare()`, `superpowers()`, `spec_kit(...)`, `compound()`, `bug_fix()`, `rigorous()`).
2. **Uniform station `methods=`**: pass any sequence of Pydantic AI capabilities to `design_station`, `build_station`, `quality_station`, or `release_station`.
3. **Full station overrides**: supply custom `design=`, `build=`, `quality=`, and `release=` stations directly to `SoftwareFactory(...)`.
