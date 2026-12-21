---
name: test-driven
description: "Enforce strict Red-Green-Refactor: write a failing test first, watch it fail for the expected reason, write minimal code to pass, then refactor while green."
when_to_use: Use when implementing any feature, bugfix, or behavioural change in software where test-driven development (Red-Green-Refactor) is required.
---

# Test-Driven Development (Red-Green-Refactor)

Write the test first. Watch it fail. Write minimal code to pass. Refactor while green. If you did not watch the test fail before writing production code, you do not know whether the test actually proves the behaviour.

## The Iron Law

**NO PRODUCTION CODE WITHOUT A FAILING TEST FIRST.**

Wrote production code before the test? Delete it and start over from Red. Do not keep it as "reference", do not adapt it while writing tests, and do not skip watching the failure.

## Step 1: RED — Write One Minimal Failing Test

- Write one focused test describing the exact desired behaviour (one behaviour per test, clear sentence-style name, real assertions—not mocks asserting mock return values).
- Run the test command and **verify it fails**.
- Confirm it fails **for the expected reason** (missing behaviour or assertion failure, not a typo, syntax error, or broken import). If it passes immediately, you are testing existing behaviour—fix the test.

## Step 2: GREEN — Write Minimal Code to Pass

- Write the simplest production code that makes the failing test pass.
- Do not add extra features, speculative abstractions, or untested options during Green.
- Re-run the targeted test and verify it passes, with zero warnings or errors.

## Step 3: REFACTOR — Clean Up While Green

- Only after Green: remove duplication, improve naming, extract focused helpers.
- Re-run the full relevant test suite after every refactor step to confirm everything stays green.
- Repeat the cycle for the next behaviour or edge case.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "This change is too simple to need a test first." | Simple code still breaks. Writing the test first takes seconds and proves the oracle works. |
| "I will write the tests right after I finish the implementation." | Tests written after code pass immediately and never prove they can catch the defect they claim to guard. |
| "I already wrote the code—deleting it is wasteful." | Sunk-cost fallacy. Keeping unverified code guarantees untested paths; reset and drive from Red. |
| "Testing this requires too much setup, so I will mock everything." | Hard-to-test code is a design smell. Simplify the interface and test real behaviour over mocks. |
| "Running the test before coding is redundant—I know it will fail." | Watching the actual failure verifies the test targets the right symbol and asserts the right condition. |

## References

Load `references/tdd-patterns.md` with `read_skill_file` for good vs. bad Red-Green-Refactor examples, bugfix regression test rules, and testing anti-patterns.
