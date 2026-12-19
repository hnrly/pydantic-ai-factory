# Composable Methodology Packs & SDLC Skills

## `SoftwareMethodologies` Packs

`SoftwareMethodologies` is a frozen bundle of methodologies per station (`design`, `build`, `quality`, `release`) that composes cleanly with the `|` union operator:

```python
from pydantic_ai_factory_software import (
    SoftwareFactory,
    bare,
    bug_fix,
    compound,
    default_methodologies,
    rigorous,
    spec_kit,
    superpowers,
)

# Combine two packs:
pack = superpowers() | compound()
software = SoftwareFactory("anthropic:claude-opus-5-5", methodologies=pack)

# Strip all methodologies for a minimal baseline:
minimal = SoftwareFactory("anthropic:claude-opus-5-5", methodologies=bare())
```

### Built-in Packs

| Pack | Intended workflow |
|---|---|
| `bare()` | Zero methodologies on every station (clean baseline). |
| `default_methodologies()` | Fast lightweight default: `InnerLoopValidation` + `VerificationBeforeCompletion` on Build; `CompartmentalizedReview` on Quality. |
| `superpowers()` | Disciplined engineering: TDD + verification + systematic debugging + code simplification + compartmentalised review. |
| `spec_kit(constitution=..., delta_mode=...)` | Spec-driven development with project constitution principles and optional brownfield `ADDED`/`MODIFIED`/`REMOVED` spec deltas. |
| `compound()` | Cross-run institutional memory via `CompoundLearning` on Design/Build/Quality. |
| `bug_fix()` | Root-cause investigation (`SystematicDebugging`) + regression test (`TestDriven`) + fresh verification. |
| `rigorous()` | Full high-assurance stack including multi-round `ElephantGoldfish` design review, `SpecDriven`, `TestDriven`, `InnerLoopValidation`, and `CompartmentalizedReview`. |

From the CLI, combine pack names with `+`:

```bash
factory run "Add OAuth PKCE flow" --methodology superpowers+compound
```

## SDLC Methodologies (`pydantic_ai_factory_software.methodologies`)

This module re-exports all seven core methodologies (`ElephantGoldfish`, `CompartmentalizedReview`, `HoldoutVerification`, `AdversarialRefinement`, `VerificationBeforeCompletion`, `CompoundLearning`, `FreshContextLoop`) and adds five zero-config SDLC methodologies, each bundling deepened `SKILL.md` + `references/` via `importlib.resources`:

| Methodology | Purpose |
|---|---|
| `InnerLoopValidation` | Runs repository checks (auto-discovering `.factory/validation.yaml` via `discover_validation_config`) with bounded `ModelRetry` auto-fix. |
| `TestDriven` | Enforces Red → Green → Refactor test observations (`TestRunObservation`, `TestDrivenReport`) before passing. |
| `SpecDriven` | Tracks acceptance-criterion coverage (`SpecCoverageReport`), optional `constitution=` rules (`ConstitutionCheck`), and brownfield `delta_mode=True` (`SpecDeltaEntry`). |
| `SystematicDebugging` | Enforces four-phase root-cause investigation (`DebuggingHypothesis`, `DebuggingReport`) with hypothesis escalation and a regression-test gate. |
| `CodeSimplification` | Behaviour-preserving post-build simplification pass (`SimplificationChange`, `CodeSimplificationReport`). |

Pass `skills_dir=...` to any methodology to layer team-specific skill overrides on top of the packaged defaults.
