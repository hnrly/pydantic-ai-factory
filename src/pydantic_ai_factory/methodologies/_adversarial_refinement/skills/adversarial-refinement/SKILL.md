---
name: adversarial-refinement
description: Propose minimal, precise rules or edits that hold up under blind adversarial testing with zero false positives on look-alike cases.
---

# Adversarial Refinement

Your proposed rule or edit will be tested by a blind adversary that never sees your reasoning, conversation history, or which test cases are positive versus look-alike negatives.

1. Keep every proposed rule minimal, concrete, and unambiguous so independent replays apply it consistently.
2. Target the true root failure pattern rather than surface phrasing that could trigger on benign look-alike cases.
3. State explicit boundary conditions and exceptions when similar valid inputs must not be flagged.
