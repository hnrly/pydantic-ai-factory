# Autonomous Fix Loop

A Ralph-Wiggum-style autonomous CI repair loop built from `bare() | SoftwareMethodologies(...)`.

## What it demonstrates

- **Swappable from `bare()`**: strips every default methodology and adds only what a tight repair loop needs.
- **Fresh-context iterations**: uses `FreshContextLoop` to iterate against failing checks with structured `HandoffNote` state (`require_handoff=True`, `require_complete=True`).
- **CI signal intake**: accepts `ci.failed` signals and validates fixes in clean-room Quality.

## Run offline

```bash
uv run pytest tests/test_software_examples.py -k autonomous_fix_loop
```
