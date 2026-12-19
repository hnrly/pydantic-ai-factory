# TDD Patterns & Anti-Patterns

## Bugfix Cycle

1. Reproduce the bug with a minimal failing test first (RED).
2. Confirm the test fails with the exact bug symptom.
3. Apply the smallest fix in production code (GREEN).
4. Re-run the regression test and the surrounding suite; refactor if needed (REFACTOR).

## Good vs. Bad Tests

| Anti-pattern | Better practice |
|---|---|
| Testing mock behaviour (`assert mock.called`) instead of real outcomes | Test real state transitions, return values, or side effects; use `TestModel`/`FunctionModel` for agent tests. |
| Bundling five unrelated assertions in one test | One focused behaviour per test with a descriptive sentence name. |
| Writing a test that passes before the fix | Always run RED first and verify the failure message matches the missing behaviour. |
| Over-engineering during GREEN | Write the minimal code that passes the current RED test, then generalise when the next RED test demands it. |
