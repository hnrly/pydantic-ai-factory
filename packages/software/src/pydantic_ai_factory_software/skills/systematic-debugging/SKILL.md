---
name: systematic-debugging
description: Diagnose software bugs through four structured phases—reproduction, pattern analysis, single-variable hypothesis testing, and regression-tested minimal fixes.
when_to_use: Use whenever investigating a bug, test failure, unexpected exception, or production regression before editing application code.
---

# Systematic Debugging

Guessing at fixes wastes turns, masks symptoms, and introduces secondary regressions. Systematic debugging isolates the true root cause before any fix is written.

## The Iron Law

**NO FIXES WITHOUT ROOT-CAUSE INVESTIGATION FIRST.**

If you cannot state the exact causal chain from input to failure—backed by observed evidence—you are not ready to edit production code.

## Four-Phase Protocol

1. **Phase 1 — Root-Cause Investigation:** Read the full error message and stack trace, reproduce the failure reliably with a single command, and trace the bad value backward to its origin.
2. **Phase 2 — Pattern Analysis:** Compare the failing path against a working sibling path. List every concrete difference (inputs, types, ordering, state, environment).
3. **Phase 3 — Hypothesis & Single-Variable Testing:** Form **one** explicit falsifiable hypothesis, run **one** minimal probe to test it, and record the observed result. If **3 consecutive hypotheses fail** (or the configured `max_failed_hypotheses` limit is reached), STOP patching and flag `escalate_architecture: true`—the underlying design assumption is likely wrong.
4. **Phase 4 — Regression Test & Minimal Fix:** Write the smallest failing test that reproduces the root cause, apply the minimal root-cause fix, re-run the test and full suite, and call `record_debugging_report`.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "The bug is obvious; I will just patch it quickly." | "Obvious" guesses routinely patch symptoms while leaving the real defect alive. Reproduce and trace first. |
| "I will tweak two or three things at once to save time." | Multi-variable edits destroy causal attribution. Test one hypothesis at a time. |
| "Adding a defensive `if x is None: return` fixes the crash." | Silencing a bad value hides the upstream bug. Trace backward to where `None` was wrongly produced. |
| "The fix is tiny so it does not need a regression test." | Every bug that escaped once can regress again. Lock it in with a failing-then-passing regression test. |
| "Just one more patch attempt after 3 failures." | Three failed hypotheses signal a flawed mental model or architectural issue. Stop and escalate. |

## References

Load `references/four-phase-protocol.md` with `read_skill_file` for root-cause tracing techniques and hypothesis-log examples.
