---
name: compartmentalized-review
description: Produce clear, self-contained work that survives an independent three-stage read-only review covering general quality, domain standards, and team rules.
when_to_use: Use when your submitted work will pass through an independent three-stage compartmentalized review (general quality, domain standards, team rules) with zero shared conversation history.
---

# Compartmentalized Review

Your output will be evaluated by three independent, read-only review stages that see only what you submit—never your reasoning trace, intermediate drafts, or conversation history:

1. **General review** checks clarity, completeness, internal consistency, and edge cases from cold start.
2. **Domain standards** checks alignment with applicable domain practices, invariants, and specialist norms.
3. **Team rules** checks compliance with organisation-specific rules, policies, and formatting contracts.

## The Iron Law

**NOTHING UNWRITTEN EXISTS—EVERY CLAIM, DECISION, AND EDGE CASE MUST BE SELF-CONTAINED AND VERIFIABLE FROM THE SUBMITTED ARTIFACT ALONE.**

If a reviewer needs your private context to understand why a choice is safe or complete, the submission fails Stage 1 before Stage 2 even begins.

## Step 1: Prepare for Stage 1 (General Quality)

Before submitting, audit the artifact as an outsider with zero prior context:

- **Completeness:** Every stated requirement and acceptance criterion is explicitly addressed, with nothing deferred to implicit follow-ups.
- **Internal consistency:** Names, counts, definitions, and constraints agree across every section.
- **Edge cases:** Blank, missing, boundary, and malformed inputs have explicit, deterministic behaviour.
- **Traceability:** Every factual claim cites its concrete source or evidence rather than asserting "verified" or "handled".

## Step 2: Prepare for Stage 2 (Domain Standards)

- Verify every applicable domain standard and checklist item is satisfied directly in the artifact.
- Avoid clever shortcuts that violate established domain invariants; where a deviation is genuinely necessary, document the rationale and trade-off explicitly.

## Step 3: Prepare for Stage 3 (Team Rules)

- Check every organisation rule, policy boundary, naming convention, and required structure line by line.
- Eliminate all critical and high-severity defects before submitting—relying on the reviewer to catch obvious violations wastes review rounds.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "The reviewer will see from the context why I chose this." | Reviewers are compartmentalized and see zero conversation history. Put the rationale in the artifact. |
| "I will let Stage 1 catch any minor gaps and fix them next round." | Each review round costs time and budget. Self-audit against all three stages before submitting. |
| "This team rule is pedantic and does not affect the outcome." | Stage 3 enforces team rules deterministically; violations block acceptance regardless of overall quality. |
| "The domain standard is implied by my approach." | Make compliance observable so a read-only domain reviewer can verify it without guessing. |
| "Only one edge case is unhandled, and it is unlikely." | Stage 1 specifically probes boundary and malformed inputs. Handle it explicitly before submission. |

## References

Load `references/three-stage-rubric.md` with `read_skill_file` for the full three-stage self-audit checklist and severity thresholds.
