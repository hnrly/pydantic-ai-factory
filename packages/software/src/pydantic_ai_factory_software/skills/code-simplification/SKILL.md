---
name: code-simplification
description: Run a focused post-build simplification pass over recently changed code to remove dead code, flatten nesting, and eliminate unnecessary abstraction without changing behaviour.
when_to_use: Use after implementation tests pass to tighten clarity, reduce complexity, and remove accidental bloat in recently modified files before review.
---

# Code Simplification

First-draft implementations accumulate scaffolding, overly nested guards, and speculative helpers. A disciplined simplification pass tightens the diff without changing a single observable behaviour.

## The Iron Law

**SIMPLIFY ONLY RECENTLY CHANGED CODE AND NEVER CHANGE OBSERVABLE BEHAVIOUR.**

Leave untouched legacy files alone, preserve every public contract and edge-case behaviour, and prove equivalence by re-running the test suite after every simplification.

## Simplification Pass

1. **Scope to the diff:** List only files touched by the current task.
2. **Eliminate accidental complexity:**
   - Remove dead code, unused variables, redundant wrappers, and commented-out blocks.
   - Replace deep `if/else` nesting with early returns / guard clauses.
   - Collapse one-use speculative abstractions back into direct, readable code.
   - Deduplicate repeated logic introduced within the diff.
3. **Keep clarity over cleverness:** Never compress code into cryptic one-liners or nested ternaries. Explicit, readable code wins over fewer characters.
4. **Verify and record:** Run the relevant test/lint commands, confirm they pass, and call `record_simplification_report` (reporting `changes: []` is valid when the diff is already clean).

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "While I am here I will refactor that unrelated module too." | Drive-by refactors bloat diffs and risk unrelated regressions. Restrict edits to recently changed files. |
| "This simplification is purely mechanical, so I can skip re-running tests." | "Mechanical" edits break edge cases constantly. Always run verification after simplifying. |
| "I will turn these 6 clear lines into a clever 1-line comprehension." | Shorter is not simpler if a reader has to mentally unwind it. Optimise for clarity, not line count. |
| "Everything looks fine, so I do not need to call `record_simplification_report`." | The gate requires explicit evidence of which files were reviewed and verified. Always call the tool. |

## References

Load `references/simplification-checklist.md` with `read_skill_file` for concrete before/after simplification patterns.
