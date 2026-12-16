# Fresh-Context Handoff Format

## Good vs. Weak Handoff Notes

| Weak handoff | Strong handoff |
|---|---|
| `summary: "Made good progress."`, `remaining: ["finish the rest"]` | `summary: "Completed sections 1 and 2 and verified all figures against source table."`, `completed: ["Section 1 draft", "Section 2 draft"]`, `remaining: ["Draft section 3 risk table", "Run final consistency check"]`, `next_focus: "Draft section 3 risk table using Appendix B."`, `complete: false` |

## Completion Discipline

Set `complete: true` only when:
1. `remaining` is empty.
2. Every stated goal criterion has been verified in the current state.
3. No unresolved blockers or open contradictions remain.
