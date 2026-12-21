# Three-Stage Compartmentalized Review Rubric

## Stage 1: General Quality Self-Audit

- [ ] Can a capable reader with zero prior context reconstruct the goal, approach, and verification from the submission alone?
- [ ] Are all terms specific to the work defined before first use?
- [ ] Do all cross-references, counts, and labels match across sections?
- [ ] Are blank, boundary, and malformed inputs handled explicitly?

## Stage 2: Domain Standards Self-Audit

- [ ] Does the work adhere to every active domain skill and specialist standard?
- [ ] Are domain-specific failure modes, safety limits, and invariants explicitly addressed?
- [ ] Is every deviation from standard practice justified with a concrete trade-off?

## Stage 3: Team Rules Self-Audit

- [ ] Does the submission satisfy every organisation policy, naming rule, and required section?
- [ ] Are forbidden patterns, unapproved dependencies, or scope-creep additions absent?

## Severity Gate

- **Critical / High:** Always blocks acceptance. Resolve before submitting.
- **Medium / Low:** Fix when cheap; never allow an accumulation of medium defects to mask a structural flaw.
