# Methodologies & Bundled Agent Skills

A `Methodology` is a Pydantic AI `AbstractCapability` that also records evidence during a run (`self.record(ctx, payload)`) and supplies a plain-code `judge(output, evidence) -> Verdict` gate. Outside a station it works like any normal capability; inside a station the factory collects its `EvidenceRecorded` events, runs its gate alongside the station's gate, and stamps `name@version` on every record.

## Built-in Domain-Agnostic Methodologies

All seven core methodologies live in `pydantic_ai_factory.methodologies` and work out of the box with zero `skills_dir` setup (their `SKILL.md` and `references/` files load via `importlib.resources` with `read_files=True`):

| Methodology | What it enforces |
|---|---|
| `ElephantGoldfish` | Fresh-context multi-perspective review (`Goldfish` reviewers with clean context) + author revisions until clean rounds pass. |
| `CompartmentalizedReview` | Three isolated, read-only review stages (`general`, `domain_skills`, `team_rules`) under a fixed `BudgetGuard`, with deterministic scope/deduplication/severity filtering. |
| `HoldoutVerification` | Runs hidden `HoldoutScenario` checks outside the worker agent's context after output validation, gating on pass/flakiness without leaking scenarios. |
| `AdversarialRefinement` | Blind Generator-Adversary replay trials over positive and negative `AdversarialCase` fixtures. |
| `VerificationBeforeCompletion` | Requires fresh verification evidence before finishing; automatically invalidates prior evidence if a mutating tool runs (`DEFAULT_MUTATING_TOOL_PATTERNS`). |
| `CompoundLearning` | Captures structured `LearningEntry` records and indexes them into a cross-run Markdown archive for future runs. |
| `FreshContextLoop` | Runs bounded fresh-context iterations separated by structured `HandoffNote` state so long repair loops do not degrade. |

```python
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    CompoundLearning,
    ElephantGoldfish,
    FreshContextLoop,
    Goldfish,
    HoldoutScenario,
    HoldoutVerification,
    VerificationBeforeCompletion,
    list_methodologies,
)

review = CompartmentalizedReview()
holdout = HoldoutVerification(
    scenarios=(HoldoutScenario(name="has_summary", check=lambda out, _ctx: "## Summary" in str(out)),)
)
verify = VerificationBeforeCompletion()
learn = CompoundLearning()
loop = FreshContextLoop(max_iterations=3)
```

Pass `skills_dir=Path("./my-team-skills")` to any built-in methodology (or call `load_layered_skills(...)`) to layer project-specific skill overrides on top of the packaged defaults.

## Writing a Custom `Methodology`

Subclass `Methodology` as a `@dataclass` with four parts:
1. `name` and `version` (class attributes — bump `version` when rules change).
2. `evidence = (MyEvidenceModel,)` — every listed type must be recorded during the station run.
3. Pydantic AI capability hooks (`get_instructions`, `after_output_process`, `after_tool_execute`, etc.) calling `await self.record(ctx, MyEvidenceModel(...))`.
4. `judge(self, output, evidence) -> Verdict` — pure plain-code gate over the recorded evidence.

```python
from dataclasses import dataclass
from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry
from pydantic_ai_factory import MemoryStore, Methodology, Verdict, failed, passed, station


class CitationCheck(BaseModel):
    uncited_claims: list[str]


@dataclass
class CitedClaims(Methodology):
    name = "cited-claims"
    version = "1"
    evidence = (CitationCheck,)
    output_retries = 2  # added to the agent's retry budget by the station

    def get_instructions(self) -> str:
        return "Cite a source URL in square brackets for every factual claim."

    async def after_output_process(self, ctx, *, output_context, output):
        uncited = [line for line in str(output).splitlines() if line.strip() and "[" not in line]
        await self.record(ctx, CitationCheck(uncited_claims=uncited))
        if uncited:
            raise ModelRetry(f"Add citations to {len(uncited)} lines.")
        return output

    def judge(self, output, evidence) -> Verdict:
        latest = evidence.of(CitationCheck)[-1].payload
        if latest.uncited_claims:
            return failed(f"{len(latest.uncited_claims)} uncited lines remain")
        return passed("every line carries a citation")
```

### Capability Rules for Custom Methodologies

- **Per-run state**: A capability instance is reused across runs. If your methodology tracks per-run counters or flags, return a fresh instance from `for_run(self, ctx)`.
- **Stable capability `id`**: `Methodology` automatically uses `self.name` as its Pydantic AI capability `id`.
- **Event-driven evidence**: `await self.record(ctx, payload)` emits an immediate `EvidenceRecorded` `CapabilityEvent` — never store evidence on `self` or module globals.
- **Bundling custom `SKILL.md` skills**: Use `PackageResources` + `load_packaged_skills` / `load_layered_skills` from `pydantic_ai_factory.methodologies` (or `pydantic_ai_harness.Skills(directories=[...], read_files=True)`) so skills work both in source checkouts and installed wheels.
