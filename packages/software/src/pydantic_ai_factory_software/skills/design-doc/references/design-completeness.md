# Design Completeness Audit

Check every item before submitting a `Design`:

1. **Traceability:** Every goal maps to at least one acceptance criterion; every acceptance criterion maps to at least one verification check by number.
2. **File coverage:** The union of file paths across `steps` equals the exact set of file paths in `changes` (no orphan changes, no unlisted step paths).
3. **Zero-Decision check:** Every new or modified interface states its exact name, parameters, return type, and error behaviour.
4. **Alternatives check:** At least one genuine alternative has concrete pros, cons, and a trade-off-based rejection reason.
5. **Edge-case check:** `behaviour` explicitly specifies what happens on blank, duplicate, out-of-range, and failing inputs.
