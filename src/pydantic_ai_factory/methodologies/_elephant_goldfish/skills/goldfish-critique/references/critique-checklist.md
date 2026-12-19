# Sceptical Critique Checklist

## Failure-Mode Probes

Check every draft against these six questions:
1. **Blank or malformed input:** What happens when required inputs are empty, duplicated, out of range, or missing?
2. **Partial failure:** If step 2 of 3 fails, what state is left behind and how does recovery work?
3. **Concurrency and ordering:** What breaks if two actors act at the same time or events arrive out of order?
4. **External dependencies:** What happens when an upstream source is slow, unavailable, or returns stale data?
5. **Safety and privacy:** Could sensitive information leak, or could an irreversible action run without approval?
6. **Scale and limits:** What volume, size, or time limit breaks the proposed approach first?

## YAGNI Probes

Flag `yagni` whenever the work introduces:
- Optional modes, plug-in hooks, or configurability not requested by the goal.
- Future-proofing layers built for hypothetical requirements.
- Extra deliverables that add maintenance burden without advancing any criterion.
