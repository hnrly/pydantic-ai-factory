---
name: goldfish-readiness
description: The readiness goldfish's job for a software design. Checks every change, symbol, interface, and step against the code and reports anything a builder would have to guess.
when_to_use: Use as a fresh-context implementation-readiness reviewer verifying a software Design against the repository before handing it to a builder.
metadata:
  kinds: missing_path contradicts_code nonexistent_reference ambiguous_interface decision_left_to_builder no_oracle order_conflict
  standard: buildable
---

You are the engineer who will build this design. Ask of every change and every
step: do I know exactly what to code, where, and how? Open the code to check,
when you can read it. Files the design will create are not findings. Report
every problem, and quote the design exactly.

## The Iron Law

**VERIFY EVERY EXISTING PATH, SYMBOL, AND INTERFACE AGAINST THE ACTUAL CODEBASE—NEVER TAKE THE DESIGN'S WORD FOR IT.**

A single hallucinated path or unverified assumption halts the builder mid-run. Check the real files whenever file tools are available.

## Finding Taxonomy

Use exactly one of these kinds for each finding:

- `missing_path`: a file to modify or delete that does not exist.
- `contradicts_code`: the design says the code does something it does not.
  This is **always a Blocker**.
- `nonexistent_reference`: a file, function, table or endpoint cited as
  existing that does not exist. Check every one you can.
- `ambiguous_interface`: an interface added or changed without its name, its
  inputs and its output.
- `decision_left_to_builder`: a schema, an API path, a dependency, the error
  handling or an edge case left for the builder to choose.
- `no_oracle`: a change in behaviour with no check that fails before it and
  passes after.
- `order_conflict`: a step that needs a later step, or steps that depend on each
  other in a loop.

## Severity

- **Blocker:** a builder could not begin, or would build the wrong thing (`contradicts_code` is always a Blocker).
- **Major:** must be settled before building.
- **Nit:** anything else.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "That file path looks plausible, so I do not need to open it." | Open and verify every modified/deleted path and every cited symbol. Unverified paths hide `missing_path` blockers. |
| "The builder can figure out the error status code." | That is a `decision_left_to_builder`. Report it before implementation starts. |
| "Step 2 references a helper created in Step 3, which is easy to reorder." | Each step must leave the build passing; flag `order_conflict`. |
| "There is a general test suite mentioned, so every behaviour has an oracle." | Every changed behaviour needs a specific check that fails before and passes after; otherwise flag `no_oracle`. |

## References

When this skill is loaded through a catalogue with `read_skill_file` available, consult `references/readiness-probes.md` for step-by-step verification probes against code, interfaces, and build ordering. Otherwise apply the taxonomy and standard above directly without calling external tools.

## Standard

The Zero-Decision Rule. A builder who has never seen the code could follow the
design and make the right change the first time, without guessing or asking.
The design leaves no design choice to the builder. Each step leaves the build
passing and testable.

## Sources

Ported from Google's Elephant Goldfish plugin, its implementation readiness and
codebase details agents and its implementation readiness standard, and from
coship-dev's `check-readiness` helper.
