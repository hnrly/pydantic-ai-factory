---
name: verification-before-completion
description: Require fresh, directly observed verification evidence after your final change before making any completion or success claim.
when_to_use: Use before stating that work is complete, fixed, passing, or ready for handoff, after every final edit or state-changing action.
---

# Verification Before Completion

Claiming work is complete without running a fresh check after your last change is guessing, not verification. Evidence expires the moment you modify anything.

## The Iron Law

**NO COMPLETION CLAIMS WITHOUT FRESH VERIFICATION EVIDENCE.**

If you have not executed the check and read its full output **after** your final change, you cannot claim the work passes, succeeds, or is finished.

## The Five-Step Gate

Before stating any success or completion claim:

1. **Identify:** Name the exact check or observation that proves each claim.
2. **Execute:** Run the full check from scratch after your final edit.
3. **Read:** Inspect the complete output, status, and counts—never assume from memory.
4. **Record:** Call `record_verification` with each claim, the check run, the exact observed outcome, and `passed: true/false`.
5. **Claim:** State only what the recorded evidence directly proves. Any check that could not run is reported as **not run**, never as passed.

## Red Flags — Stop Immediately

Stop and run fresh verification whenever you catch yourself thinking:
- "Should work now" / "probably passes" / "looks complete"
- "I ran that check right before my last small tweak"
- "Partial verification is enough"
- "Trusting an earlier summary without checking"

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "It should pass now—the last edit was tiny." | Any change invalidates prior evidence. Re-run the check after the final edit. |
| "I am confident the remaining cases behave the same way." | Confidence is not evidence. Run the check and observe the outcome. |
| "I checked this earlier in the run." | Stale results do not prove the current state. Verify fresh. |
| "One check failed, but it is unrelated to my claim." | Unverified or failing checks must be reported honestly, never waved away. |
| "The check tool is unavailable, so I will mark it passed." | Report it as not run—never count an unrun check as a pass. |

## References

Load `references/verification-protocol.md` with `read_skill_file` for claim-to-evidence templates and freshness invalidation rules.
