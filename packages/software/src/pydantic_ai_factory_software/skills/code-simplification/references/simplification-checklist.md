# Code Simplification Checklist

## High-Value Simplifications

- **Guard clauses over deep nesting:** Invert preconditions and return early instead of nesting 3+ levels deep.
- **Delete speculative indirection:** Inline single-use wrapper classes or pass-through helpers that add no boundary or clarity.
- **Remove dead branches:** Delete unreachable `else` paths, unused parameters, and leftover debug scaffolding.
- **Name intent directly:** Rename vague identifiers (`data`, `res`, `tmp`) to domain-accurate names.

## Avoid These Anti-Patterns

- Nested ternary expressions (`a if x else b if y else c`).
- Changing error types, log formats, or return ordering during a "simplification" pass.
- Reformatting or reorganising unrelated files outside the task diff.
