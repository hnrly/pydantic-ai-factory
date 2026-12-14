# Interview Question Patterns

## High-Leverage vs. Wasted Questions

| Wasted question | Why it fails | Better alternative |
|---|---|---|
| "What format should the report use?" (when the goal says "Markdown summary") | Already answered by the request. | Extract the fact and record `source: request`. |
| "Should we handle errors cleanly?" | Nobody answers "no"; no real trade-off. | Decide a concrete failure policy and record it as an assumption, or ask about a specific trade-off (e.g. fail-fast vs. partial results). |
| "Who are the users and what is the budget and deadline?" | Bundles three decisions into one question. | Split into focused single-decision questions in the same round. |

## Option Framing Template

For every trade-off question:

1. **Context (1 sentence):** What makes this choice matter for the deliverable.
2. **Option A (Recommended):** Concrete approach, why it fits best, and its main limitation.
3. **Option B:** Real alternative, where it wins, and what it costs.
4. **Option C (optional):** Only when a third genuinely distinct trade-off exists.

## Defaulting Without Asking

Record as an **assumption** (do not ask) when:
- Reversing the choice later is cheap and localised.
- Standard practice strongly favours one option and no constraint contradicts it.
- Both options satisfy every stated criterion equally well.
