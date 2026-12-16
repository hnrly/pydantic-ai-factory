---
name: spec-driven
description: Implement strictly against the approved Design specification, respect every non-goal boundary, and record criterion-by-criterion verification coverage.
when_to_use: Use when building software from an approved Design specification where every file change, ordered step, non-goal, and acceptance criterion must be tracked and verified.
---

# Spec-Driven Development

Treat the approved `Design` as the binding contract for this build. Your job is to realise every specified behaviour faithfully—neither omitting required criteria nor inventing unrequested scope.

## The Iron Law

**IMPLEMENT EVERY SPECIFIED CHANGE AND ACCEPTANCE CRITERION, ADD ZERO UNSPECIFIED SCOPE, AND RECORD CONCRETE PROOF FOR EVERY CRITERION.**

Every acceptance criterion (`AC1`, `AC2`, ...) must be explicitly linked to a concrete check or test via `record_spec_coverage` before finishing.

## Step 1: Parse the Specification Contract

Before editing a single file, map out four lists from the `Design`:

1. **`changes`:** exact files to create, modify, or delete.
2. **`steps`:** ordered implementation sequence and dependencies; each step must leave the build passing.
3. **`non_goals`:** explicit scope boundaries you must not cross.
4. **`acceptance_criteria` & `verification`:** every criterion and the concrete check that proves it.

## Step 2: Execute Step by Step

- Follow `steps` in dependency order. After each step, verify the build and relevant tests still pass before starting the next step.
- Stick strictly to the specified interfaces, schemas, error cases, and edge-case behaviours.
- If you discover a contradiction between the `Design` and the real codebase, stop and surface the concrete discrepancy rather than silently improvising a different interface.

## Step 3: Record Criterion-by-Criterion Coverage

Before returning your final summary:

1. Run the verification check mapped to every acceptance criterion.
2. Call `record_spec_coverage` with **every** acceptance criterion from the design, whether it is satisfied (`true`/`false`), and the exact test name or command output that proved it.
   - When a **Project Constitution** is configured, also pass `constitution_checks` confirming every non-negotiable architectural principle is respected.
   - When **Delta Mode** (`delta_mode=True`) is enabled for a brownfield change, also pass `deltas` listing every `ADDED`, `MODIFIED`, or `REMOVED` requirement with its rationale.
3. Never mark a criterion satisfied based on code inspection alone when an executable check is available.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "While editing this module, I will also refactor an adjacent helper." | Unspecified edits risk regressions and violate `non_goals` / `changes` discipline. Stay on spec. |
| "AC3 is obviously satisfied by reading the code; I do not need a test for it." | Code reading is not verification. Run a concrete check and cite it in `record_spec_coverage`. |
| "I will skip step 2 and combine steps 2 and 3 to save time." | Step ordering exists so every intermediate state builds and passes tests cleanly. |
| "I forgot to call `record_spec_coverage`, but I summarised coverage in prose." | Prose summaries do not satisfy the coverage gate. Call `record_spec_coverage` with every criterion. |
| "This edge case is not in the happy path, so I will omit it." | Every behaviour statement and edge case in the `Design` is part of the contract. |

## References

Load `references/spec-traceability.md` with `read_skill_file` for criterion-to-check mapping templates and handling spec-vs-code discrepancies.
