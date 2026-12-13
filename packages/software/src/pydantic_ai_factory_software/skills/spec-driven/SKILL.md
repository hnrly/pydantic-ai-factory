---
name: spec-driven
description: Implement strictly against the approved Design specification and record criterion-by-criterion verification coverage.
---

# Spec-Driven Development

Treat the approved `Design` as the contract for this build:

1. Implement every file change listed in the design's `changes` and follow the ordered `steps`.
2. Respect every `non_goals` boundary; do not add unrequested scope.
3. Before finishing, call `record_spec_coverage` with every acceptance criterion from the design, whether it is satisfied, and the concrete check or test that proved it.
