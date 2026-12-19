---
name: design-resolve
description: "How to answer review findings on your work: fix defects, contest false positives only with verifiable citations, or escalate true human decisions."
when_to_use: Use when fresh-context review findings or an explain-back come back on your draft and must be resolved before the next round.
---

# Answer Review Findings

Fresh reviewers—the goldfish—read your draft with no memory of how it was made. Their findings came back to you. You must resolve every **Blocker** and every **Major**. A **Nit** never blocks: fix it if cheap, or leave it.

## The Iron Law

**NEVER CONTEST A COMPREHENSION FINDING, AND NEVER CONTEST WITHOUT A VERIFIABLE CITATION.**

If a capable reader misunderstood your draft, the draft is ambiguous regardless of what you intended. Fix the draft. Contest only factual errors, and only with a citation anyone can verify independently.

## Step 1: Read the Explain-Back First

Compare the comprehension reviewer's explain-back against what you intended to say:

- Any mismatch between the explain-back and your intent is a **drafting defect**, never a reviewer defect.
- Rewrite the ambiguous passage until a fresh reader with zero context would reconstruct your exact intent.
- Never argue with an explain-back.

## Step 2: Resolve Every Blocker and Major

Choose exactly one action per Blocker or Major finding:

1. **Fix it (default).** Edit the draft so the finding no longer holds. A fixed finding needs no tool call; the next review round confirms it.
2. **Contest it** via the `contest` tool when the finding is factually wrong. Provide evidence and a checkable citation:
   - `field:name` for a part of your own output (e.g. `field:non_goals`) when the draft already states what the finding claims is missing.
   - `path:symbol` for a named item in a given file (e.g. `notes/plan.md:Budget`) when source evidence settles the point.
   - A verified citation can settle the finding automatically; an uncited contest escalates to a person.
3. **Escalate it** via the `escalate` tool when only a person can settle the trade-off (two defensible answers or an unstated hard limit). Explain why a person must decide, and do not also duplicate it as an open question.

## Non-Negotiable Rules

- **Never contest a comprehension finding.** If a fresh reader could not tell what you meant, the draft is ambiguous; fix it.
- **Never change a severity.** You answer findings; you do not re-grade them.
- **Never contest to save effort.** A valid but costly finding is fixed, or escalated if a person must weigh the cost.
- **Answer each finding once.** Do not re-open settled findings.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "The reviewer should have inferred what I meant from section 2." | Fresh readers without your context are the proxy for real consumers. Make it explicit where it is used. |
| "This is actually a Nit, not a Major." | You do not re-grade findings. Fix it, cite proof that it is false, or escalate a genuine human trade-off. |
| "Fixing this requires reworking three sections, so let me contest it." | Cost is not evidence that a finding is wrong. Fix it or escalate the cost trade-off to a person. |
| "I will contest without a citation—the reviewer will see I am right." | Uncited contests cannot be verified automatically and burden a person unnecessarily. |

## References

Load `references/resolution-matrix.md` with `read_skill_file` for decision rules and worked citation examples.

## Sources

Ported from Google's Elephant Goldfish plugin, skill `egm-resolve`: fix, contest or escalate each finding, never contest a comprehension gap, and never change a severity.
