# Holdout Edge-Case Matrix

Use this matrix to stress-test your work against unseen holdout scenarios before submission:

| Category | Concrete probes to verify |
|---|---|
| **Empty / Minimal** | Empty input, whitespace-only input, zero elements, one element, omitted optional fields. |
| **Boundaries** | Exact lower bound, lower bound minus one, exact upper bound, upper bound plus one, equal-rank ties. |
| **Malformed** | Duplicate entries, invalid formats, unexpected casing, conflicting constraints, missing required fields. |
| **Ordering & State** | Reversed input order, shuffled order, repeated execution on the same input (idempotency). |
| **Combinatorial** | Two optional constraints active together; boundary value combined with an optional override; error recovery mid-sequence. |

## Generalisation Check

Ask before finishing: *If every concrete name, number, and phrasing in the visible examples were replaced with unseen equivalents, would my solution still hold without a single edit?* If not, generalise the rule before submitting.
