---
name: holdout-verification
description: Produce general, specification-faithful work that satisfies hidden holdout verification scenarios stored outside your context.
when_to_use: Use when your output will be evaluated after completion against hidden holdout scenarios that you cannot inspect during the run.
---

# Holdout Verification

After you finish, your output will be checked against a hidden suite of holdout verification scenarios stored outside your context. You cannot inspect those scenarios, and you cannot tune your work to pass them individually.

## The Iron Law

**SOLVE THE FULL SPECIFICATION, NEVER JUST THE VISIBLE EXAMPLES.**

Visible examples illustrate a handful of points in the input space; holdout scenarios probe the boundaries, combinations, and adversarial corners that examples omit. Any solution that memorises or overfits to visible examples will fail holdout verification.

## Step 1: Extract Every Specification Invariant

1. Read the goal, acceptance criteria, and constraints line by line and list every invariant the output must preserve across **all** valid and invalid inputs.
2. Separate **illustrative examples** from **normative rules**. Treat examples as minimum sanity checks, never as the complete contract.
3. Identify implicit combinations: what happens when two constraints apply simultaneously?

## Step 2: Design for the Unseen Input Space

Before finalising, systematically verify your work against five holdout-prone categories:

1. **Empty and minimal inputs:** blank values, zero items, single-item collections, missing optional fields.
2. **Boundary values:** exact minimums, exact maximums, off-by-one edges, tie-breaking cases.
3. **Malformed and unexpected inputs:** wrong types, duplicate keys, out-of-order sequences, unexpected characters or formatting.
4. **Scale and repetition:** repeated runs, large payloads, deeply nested structures, idempotency.
5. **Cross-constraint interactions:** combinations of flags, rules, or states not shown together in the visible examples.

## Step 3: Eliminate Brittle Assumptions

- Never hard-code answers, lookup tables, or special-case branches tailored to sample inputs.
- Prefer general, deterministic rules derived directly from the specification.
- Verify that every decision is reproducible across repeated evaluations.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "All the visible examples pass, so we are done." | Visible examples are a floor, not a ceiling. Holdout scenarios specifically test what examples do not cover. |
| "Nobody would pass an empty or duplicate input here." | Holdout suites routinely include empty, boundary, and malformed inputs. Handle them deterministically. |
| "Adding a special case for this sample input fixes the failure quickly." | Hard-coding for a visible sample leaves the underlying specification bug intact and fails holdouts. |
| "The specification did not spell out this edge case, so I can skip it." | Derive the most consistent, deterministic behaviour from the specification's invariants and document it. |
| "It worked once, so it is deterministic." | Check ordering, tie-breaking, and state independence so repeated evaluations produce identical results. |

## References

Load `references/holdout-edge-cases.md` with `read_skill_file` for a structured edge-case matrix covering boundary, malformed, and combinatorial scenarios.
