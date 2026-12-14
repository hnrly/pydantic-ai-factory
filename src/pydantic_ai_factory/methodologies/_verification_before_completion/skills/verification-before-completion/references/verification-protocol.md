# Verification Protocol Reference

## Claim-to-Evidence Checklist

For every completion claim you intend to make:

| Field | Requirement |
|---|---|
| **claim** | Single falsifiable statement of what is now true. |
| **check** | Exact verification procedure or command executed after the final change. |
| **observed** | Concrete observed output, status, or measurement—never "looks good". |
| **passed** | `true` only when the observed outcome directly satisfies the claim. |

## Freshness Invalidation Rule

- Any state-changing action (creating, updating, modifying, or deleting an artifact) marks all earlier verification checks **stale**.
- Stale evidence cannot satisfy the completion gate; re-run every affected check and call `record_verification` again before finishing.
