# Spec Traceability Reference

## Criterion-to-Verification Mapping

For every acceptance criterion in the `Design`, record:

| Criterion | Implementation path | Verification oracle | Result |
|---|---|---|---|
| `AC1` | Exact file/symbol implementing it | Exact test name or command run after final edit | Pass / Fail |

## Handling Spec-vs-Code Discrepancies

If a `Design` step cannot be applied literally because the codebase differs:

1. **Check whether it is a minor local detail** (e.g. an import path) or a **contract change** (interface signature, schema, behaviour).
2. Never silently change a public interface or drop an acceptance criterion.
3. Record any unsatisfied criterion honestly as `satisfied=False` in `record_spec_coverage` with the exact blocker.
