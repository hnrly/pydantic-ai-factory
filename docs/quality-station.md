---
title: Quality station
description: Parallel clean-room verification, compartmentalized review, holdout checks, and a risk-gated Green Lane.
---

# Quality station

`quality_station` takes an immutable `BuildBundle` and verifies it across three independent branches running in parallel:

1. **Clean-room runner**: checks out `bundle.base_sha` in a fresh temporary git worktree, applies `bundle.git_patch`, and runs your deterministic `checks` (or calls a custom `clean_room_runner`).
2. **Compartmentalized review**: runs `CompartmentalizedReview` (three read-only stages under a fixed budget, scoped to changed files by default) over the unified diff.
3. **Holdout verification**: runs `HoldoutVerification` over hidden scenarios held outside the builder's context.

When all branches pass, a deterministic `RiskPolicy` scores the change. Low-risk changes take the **Green Lane** without pausing for a person; higher-risk changes pause at a `Checkpoint` for human sign-off. When any branch fails, the plain-code gate returns structured reasons so `SoftwareFactory` can send the work back to Build up to `repairs` times.

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import (
    BuildBundle,
    CheckResult,
    QualityReport,
    RiskPolicy,
    ValidationReport,
    quality_station,
)
from pydantic_ai_factory_software.methodologies import HoldoutScenario

bundle = BuildBundle(
    base_sha="abc123",
    git_patch="diff --git a/src/app.py b/src/app.py\n+def ok(): return True\n",
    changed_files=("src/app.py",),
)

quality = quality_station(
    review=False,
    clean_room_runner=lambda _b: ValidationReport(
        checks=(CheckResult(name="pytest", command="pytest", exit_code=0, passed=True),)
    ),
    holdout=(
        HoldoutScenario(name="has_patch", check=lambda b, _ctx: bool(b.git_patch.strip())),
    ),
    risk_policy=RiskPolicy(),
)

store = MemoryStore()
result = quality.run_sync(bundle, store=store)
assert result.output_ref is not None
report = store.get_sync(result.output_ref, QualityReport).payload
print(result.outcome, report.green_lane)
#> passed True
```
