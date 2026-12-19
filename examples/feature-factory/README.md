# Feature Factory

A full Design -> Build -> Quality -> Release feature factory built by composing `superpowers() | compound()`.

## What it demonstrates

- **`|`-composable packs**: combines Superpowers (`ElephantGoldfish`, `TestDriven`, `SystematicDebugging`, `VerificationBeforeCompletion`, 3-stage `CompartmentalizedReview`) with Compound Engineering (`CodeSimplification`, `CompoundLearning`).
- **Deduplication**: `VerificationBeforeCompletion` appears in both packs and is attached once.
- **Green Lane release**: low-risk diffs flow to PR creation; high-risk diffs pause at a `RiskPolicy` checkpoint.

## Run offline

```bash
uv run pytest tests/test_software_examples.py -k feature_factory
```
