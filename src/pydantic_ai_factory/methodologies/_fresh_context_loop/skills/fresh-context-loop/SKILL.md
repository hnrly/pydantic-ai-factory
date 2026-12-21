---
name: fresh-context-loop
description: Work in bounded, fresh-context iterations passing only explicit structured handoff notes from one iteration to the next.
when_to_use: Use for multi-step or iterative tasks where long conversation history causes drift and each iteration must start clean from an explicit handoff.
---

# Fresh-Context Iterative Loop

Long conversations accumulate dead ends, stale assumptions, and drifting focus. A fresh-context loop solves this by starting every iteration clean, passing only the goal and an explicit structured handoff note.

## The Iron Law

**NEVER RELY ON UNWRITTEN MEMORY—EVERY ITERATION MUST END WITH A SELF-CONTAINED HANDOFF NOTE.**

If a fact, decision, or remaining step is not written in the durable workspace or in `record_handoff`, the next fresh iteration will not know it exists.

## Step 1: Start From Current State, Not History

1. Read the goal and the previous iteration's handoff note carefully.
2. Verify the current state of your artifacts before acting—do not assume an earlier iteration's claim holds without checking.
3. Pick **one** concrete, highest-leverage slice of remaining work to finish cleanly in this iteration.

## Step 2: Finish Cleanly and Write the Handoff

Before ending your iteration, call `record_handoff` with:
- **`summary`:** What actually changed and was verified in this round.
- **`completed`:** Concrete items now provably done.
- **`remaining`:** Exact items still outstanding.
- **`next_focus`:** The single best starting point for the next fresh iteration.
- **`complete`:** `true` **only** when every criterion is satisfied and verified; otherwise `false`.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "I will try to squeeze every remaining item into this one iteration." | Over-stuffing a single round causes drift and partial work. Finish one clean slice and hand off clearly. |
| "I can skip `record_handoff` because the work looks mostly done." | Without a handoff note, the next iteration starts blind and repeats work. Always call `record_handoff`. |
| "I will mark `complete: true` and mention the last minor gap in the summary." | Setting `complete: true` terminates the loop prematurely. Only set it when every criterion holds. |
| "The next iteration can infer what is left from my summary." | List every remaining item explicitly in `remaining` so nothing is dropped across the context reset. |

## References

Load `references/handoff-format.md` with `read_skill_file` for compact handoff examples and progress-tracking conventions.
