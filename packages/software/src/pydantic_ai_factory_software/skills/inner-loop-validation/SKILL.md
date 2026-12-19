---
name: inner-loop-validation
description: Run fast deterministic checks (.factory/validation.yaml) after every change and fix root causes until the full check list passes together.
when_to_use: Use during software implementation and before finishing any build step to run configured formatter, linter, type checker, and focused test commands.
---

# Inner-Loop Validation

Fast, deterministic inner-loop checks catch syntax, typing, import-boundary, and unit-test regressions seconds after you introduce them—before they compound across multiple files.

## The Iron Law

**NO CHANGE IS COMPLETE UNTIL EVERY CONFIGURED CHECK PASSES TOGETHER AFTER YOUR FINAL EDIT.**

Running checks before your last edit, fixing a linter error by adding `# noqa` or `# type: ignore`, or weakening an assertion does not count as passing.

## Step 1: Discover the Check Contract

1. Look for `.factory/validation.yaml` in the workspace root. Its `checks` list defines the exact deterministic commands required for this repository.
2. If `.factory/validation.yaml` is absent, inspect repository config (`pyproject.toml`, `package.json`, `Makefile`, `AGENTS.md`) to identify the formatter, linter, type checker, and focused test runner.
3. Run checks from cheapest/fastest to slowest: format → lint → type check → focused unit tests → full suite.

## Step 2: Fix Root Causes, Never Symptoms

When a check fails:

1. Read the full diagnostic output (file, line, rule code, and actual vs. expected value).
2. Fix the underlying defect in production code or types rather than silencing the tool.
3. Never weaken a test assertion, skip a failing test, or suppress a type/lint rule unless an explicit, documented repository exception applies.
4. If a formatter modifies files, re-run lint, type check, and tests on the formatted result.

## Step 3: Final Joint Verification

After your very last edit, re-run the **entire** configured check list in sequence and confirm exit code `0` for every check. Report any check that could not run as **not run**, never as a pass.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "I only changed a comment or docstring, so I do not need to re-run checks." | Formatting, line-length, doctest, and keep-out checks can still fail. Re-run after the final edit. |
| "Adding `# type: ignore` makes pyright pass faster." | Suppressing types hides real interface bugs. Fix the actual annotation or narrowing logic. |
| "Check A passed earlier and I only fixed Check B." | Fixing Check B can break Check A (for example formatting or imports). Re-run the full list together. |
| "The test is flaky, so I will mark it skipped." | Never skip or weaken a test to get a green run; diagnose and fix the root cause. |
| "The linter command was unavailable, so I will treat it as passed." | An unrun check is **not run**, never a pass. Report it honestly. |

## References

Load `references/validation-loop.md` with `read_skill_file` for `.factory/validation.yaml` schema examples, failure triage order, and exit-code verification rules.
