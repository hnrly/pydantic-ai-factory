---
name: adversarial-refinement
description: Propose minimal, precise rules or edits that hold up under blind adversarial testing with zero false positives on look-alike cases.
when_to_use: Use when proposing a rule, policy, prompt edit, or specification refinement that will be tested by a blind adversary on both positive failure cases and benign look-alike negatives.
---

# Adversarial Refinement

Your proposed rule or edit will be tested by a blind adversary that never sees your reasoning, conversation history, or which test cases are true positives versus benign look-alike negatives. A rule that catches the target failure by over-triggering on look-alikes fails the refinement gate.

## The Iron Law

**TARGET THE STRUCTURAL ROOT CAUSE WITH ZERO FALSE POSITIVES ON LOOK-ALIKES.**

Broad, vague, or surface-phrasing rules catch the failure case only by breaking valid look-alike inputs. Every proposed edit must be minimal, precise, and paired with explicit boundary conditions.

## Step 1: Isolate the Structural Root Cause

1. Compare the failing positive case against the closest valid look-alike case.
2. Identify the **exact discriminating condition** that separates the true failure from the benign look-alike.
3. Reject any rule based on incidental wording, superficial keywords, or formatting quirks that a look-alike could also share.

## Step 2: Draft the Minimal Precise Rule

- State the rule in plain, unambiguous language so two independent replays apply it identically.
- Express **both** sides of the boundary:
  - **Trigger condition:** the exact structural pattern that must be flagged or corrected.
  - **Explicit exclusions:** the nearest benign look-alike patterns that must **not** be flagged.
- Keep the edit minimal—do not rewrite unrelated instructions or expand scope beyond the root defect.

## Step 3: Self-Test Against Adversarial Look-Alikes

Before submitting your proposal, invent at least two adversarial look-alike negatives:
- A valid input that shares surface vocabulary with the failure case but obeys the underlying invariant.
- A valid edge case sitting immediately adjacent to the rule's boundary.

Confirm your rule cleanly rejects the failure case while accepting both look-alikes without ambiguity.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "A broader rule is safer because it catches more bad cases." | Over-broad rules fail blind adversarial testing through false positives on benign look-alikes. |
| "Matching this keyword catches the example failure." | Surface keywords fire on look-alikes and miss paraphrased failures. Target the structural invariant. |
| "The exception is obvious, so I do not need to state it." | A blind adversary has no shared context; unstated exceptions produce inconsistent replays. |
| "Let me also tidy up three neighbouring rules while I am here." | Unrelated edits introduce regressions and obscure which change fixed the defect. Keep edits minimal. |
| "One false positive on a rare look-alike is acceptable." | Adversarial refinement gates on zero false positives across the look-alike set. Tighten the boundary. |

## References

Load `references/boundary-design.md` with `read_skill_file` for templates on writing discriminating conditions, exclusions, and look-alike stress tests.
