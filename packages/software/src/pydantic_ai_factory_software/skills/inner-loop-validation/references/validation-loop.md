# Inner-Loop Validation Reference

## Example `.factory/validation.yaml`

```yaml
checks:
  - name: format
    command: uv run ruff format --check .
  - name: lint
    command: uv run ruff check .
  - name: types
    command: uv run pyright
  - name: tests
    command: uv run pytest -q
```

## Triage Order When Multiple Checks Fail

1. **Syntax & formatting errors first:** Resolve parse errors and formatting diffs so line numbers stabilise.
2. **Import & architecture boundary errors second:** Fix module placement and dependency direction before typing details.
3. **Type errors third:** Resolve strict type errors at interface boundaries; many unit-test bugs disappear once types align.
4. **Test failures last:** Run the single failing test first to isolate the root cause, then re-run the full suite.

## Freshness Rule

A passing check result expires the moment any file in the workspace is edited. Only outputs captured **after the final edit** count as evidence.
