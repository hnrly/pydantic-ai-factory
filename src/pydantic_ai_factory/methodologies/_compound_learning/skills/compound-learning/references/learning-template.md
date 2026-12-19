# Compound Learning Template & Quality Bar

## High-Signal vs. Low-Signal Lessons

| Weak lesson | Why it fails | Strong lesson |
|---|---|---|
| "Double-check edge cases before finishing." | Generic platitude; no trigger or mechanism. | "Empty-collection inputs bypass the default aggregation step; always verify zero-item and single-item inputs explicitly." |
| "The lookup returned the wrong entry." | States symptom only; omits root cause and prevention. | "Symptom: secondary source overwrote primary entry. Root cause: merge kept last match instead of first. Prevention: enforce keep-first precedence and verify with a conflicting-pair check." |

## Category Taxonomy

- `pitfall`: Unexpected failure mode and how to avoid it.
- `pattern`: Repeatable technique that consistently works well.
- `constraint`: Non-obvious boundary or policy discovered during work.
- `decision`: Trade-off resolved with evidence that future runs should keep consistent.
