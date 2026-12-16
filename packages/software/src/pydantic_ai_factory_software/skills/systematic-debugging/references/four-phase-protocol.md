# Four-Phase Debugging Protocol

## Root-Cause Tracing Backward

When a failure surfaces deep in a call stack:
1. Record the exact bad value and invariant violated at the crash site.
2. Inspect the immediate caller: did it construct the bad value or receive it?
3. Repeat upward until you reach the boundary where the invalid state first entered.
4. Fix the defect at the origin (and optionally add boundary validation where appropriate), never only at the deepest symptom.

## Hypothesis Log Example

```text
Reproduction: uv run pytest tests/test_auth.py::test_refresh_expired_token -q
Hypothesis 1: Clock skew causes expiry comparison to use naive UTC vs aware UTC.
  Experiment: Print tzinfo on token.expires_at and now() in the failing test.
  Observed: Both are UTC-aware; expires_at is 300s in the future -> REJECTED.
Hypothesis 2: Refresh token lookup normalises user_id differently from storage.
  Experiment: Log raw vs stored key in TokenStore.get().
  Observed: Stored key is lowercased, lookup key is mixed-case -> CONFIRMED.
Regression test: tests/test_auth.py::test_refresh_mixed_case_user_id
Fix: Normalise user_id in TokenStore.get() using the shared _normalise_key() helper.
```
