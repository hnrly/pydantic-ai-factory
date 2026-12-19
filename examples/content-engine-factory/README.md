# Content Engine Factory

A brand-safe GTM launch factory that drafts blog and social content in parallel, hardens it with `AdversarialRefinement`, and verifies hidden brand-safety rules with `HoldoutVerification`.

## What it demonstrates

- **`Signal` + `accept`**: `accept_launch_brief` converts `LaunchBrief` signals into scoped launch `Goal`s.
- **`Parallel`**: runs `draft_blog` and `draft_social` concurrently before editorial QA.
- **`AdversarialRefinement` + `HoldoutVerification`**: blind replay catches off-brand hype while hidden holdout scenarios enforce compliance rules outside the writer's context.
- **Custom skill via `pydantic_ai_harness.Skills`**: loads `skills/brand-voice/SKILL.md`.
- **Conditional `Checkpoint(when=...)`**: pauses for Marketing Lead sign-off on `tier1` launches while letting `tier2` announcements flow.

## Run offline

```bash
uv run pytest tests/test_non_software_examples.py -k content_engine
```
