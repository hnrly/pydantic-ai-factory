# Incident Response Factory

An autonomous AI SRE and security triage factory that routes inbound `AlertEvent` signals to security containment or standard remediation.

## What it demonstrates

- **`Signal` + `accept`**: `accept_alert` converts `AlertEvent` signals into scoped incident `Goal`s.
- **`Route`**: deterministic plain-code routing sends `P1` and security alerts to `security_containment` and other alerts to `standard_remediation`.
- **`CompartmentalizedReview` + `CompoundLearning`**: reviews containment safety independently and captures structured postmortem lessons across runs.
- **Custom skill via `pydantic_ai_harness.Skills`**: loads `skills/incident-triage/SKILL.md`.
- **Conditional `Checkpoint(when=...)`**: pauses for Incident Commander approval on `P1` incidents while allowing `P2`/`P3` fixes to flow.

## Run offline

```bash
uv run pytest tests/test_non_software_examples.py -k incident_response
```
