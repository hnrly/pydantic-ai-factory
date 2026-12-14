---
name: test-driven
description: "Enforce Red-Green-Refactor: write a failing test first, implement the minimal fix until green, then refactor while keeping tests green."
---

# Test-Driven Development (Red-Green-Refactor)

Follow Red-Green-Refactor for every behaviour you implement:

1. **Red:** Write or update a focused test proving the desired behaviour, then run the test command and confirm it fails for the expected reason.
2. **Green:** Write the minimal production code required to make the test pass, then re-run the test command and confirm it passes.
3. **Refactor:** Clean up duplication or naming while keeping the test suite green.
