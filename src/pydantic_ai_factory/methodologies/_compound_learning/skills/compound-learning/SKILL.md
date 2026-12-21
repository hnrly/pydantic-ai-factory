---
name: compound-learning
description: Capture non-obvious problems, root causes, and concrete prevention rules as structured lessons so every run makes future runs faster and safer.
when_to_use: Use after resolving a non-trivial obstacle, discovering a hidden constraint, or completing work that yields a reusable rule for future runs.
---

# Compound Learning

Solving a hard problem once is effort; distilling why it happened and how to prevent it next time is compounding leverage.

## The Iron Law

**CAPTURE THE ROOT CAUSE AND PREVENTION RULE WHILE THE EVIDENCE IS FRESH—NEVER RECORD GENERIC PLATITUDES.**

A lesson is only valuable if a future agent reading it cold can recognise the symptom immediately and apply the prevention rule without repeating your investigation.

## Step 1: Decide What Earns a Lesson

Record a lesson via `record_learning` when you encounter:
- A non-obvious constraint or edge case that contradicted initial assumptions.
- A recurring failure mode whose root cause took multiple steps to isolate.
- A proven workflow pattern or decision heuristic that avoids wasted rounds.

Skip trivial or one-off facts that are already obvious from the primary instructions.

## Step 2: Structure Every Lesson for Cold Readers

Every `LearningEntry` must include:
1. **Title:** Specific, searchable name describing the failure mode or pattern.
2. **Symptom:** Exact observable signal a future reader will see first.
3. **Root Cause:** The underlying mechanism—never a restatement of the symptom.
4. **Prevention:** One concrete, actionable rule or check that stops recurrence.
5. **Tags:** 2–5 crisp lookup keywords.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "I will remember this pattern next time without writing it down." | Future runs start with fresh context and zero memory of this session. Record it now. |
| "Writing 'be more careful with inputs' is a good prevention rule." | Platitudes prevent nothing. State the exact check or invariant to enforce. |
| "I should record five minor observations to look thorough." | Low-signal notes dilute the archive. Record only durable, high-leverage lessons. |
| "The symptom and root cause are basically the same sentence." | If you cannot explain *why* it happened separately from *what* happened, dig one level deeper. |

## References

Load `references/learning-template.md` with `read_skill_file` for good vs. poor lesson examples and taxonomy guidelines.
