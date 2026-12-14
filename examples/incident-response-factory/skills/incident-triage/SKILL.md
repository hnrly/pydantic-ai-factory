---
name: incident-triage
description: Triage production reliability and security alerts with explicit blast radius, rollback steps, and postmortem lessons.
when_to_use: When triaging an observability or security alert or drafting a containment and remediation plan.
---

# Incident Triage Skill

## Iron Laws

1. **Contain before deep forensics.** For P1 or security alerts, stop ongoing customer impact or credential exposure first.
2. **Every remediation has a rollback.** Never propose a config flip, traffic shift, or credential rotation without stating how to undo it safely.
3. **Capture the compounding lesson.** Record one concrete prevention rule so the same failure mode cannot recur silently.

## Checklist

- Name the affected service, severity (`P1`/`P2`/`P3`), and customer blast radius.
- Order containment/remediation steps from lowest risk to highest impact.
- Include explicit rollback steps and a reusable postmortem lesson.
