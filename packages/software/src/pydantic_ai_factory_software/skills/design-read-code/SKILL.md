---
name: design-read-code
description: "How to ground a software design in the existing codebase before asking a person anything: what to read in order, what facts to extract, and exact path citations."
when_to_use: Use at the start of software design work before asking questions or drafting, whenever repository files are available to inspect.
---

# Ground the Design in the Code

A design that ignores the code that exists makes a builder guess. Before you ask
anything, read what you are given, and take every fact you can from it.

## The Iron Law

**NEVER INVENT A FILE PATH, SYMBOL, SCHEMA, OR DEPENDENCY—VERIFY IT IN THE REPOSITORY FIRST.**

Every path you plan to modify must exist, every path you plan to create must not yet exist, and every cited function, table, or endpoint must have been read directly from the codebase.

## What to Read, in Order

1. **The goal.** Every requirement, success criterion and constraint in it is
   kept in the design, and none is added.
2. **The repository's instruction files and skills,** when you can read them:
   `AGENTS.md`, `CLAUDE.md`, and any skills the repository offers. They say how
   the project is built and what it expects.
3. **The entry points.** Where the program starts: its command, its web routes,
   its main module.
4. **The data.** The schema, migrations or models, and where data is stored.
5. **The configuration.** How it is built, run and deployed, and which
   dependencies it already has.
6. **The tests.** How the project proves its behaviour, and what a new check
   should look like.

If you have no file tools, the goal and the conversation are all you have.
Do not invent a codebase: design for what the goal says, and record any
choice the code would have settled as an assumption or an open question.

## What to Take from the Code

- Fit the design to the code that exists. **Reuse** a module, a pattern or a
  dependency that is already there before adding one.
- Take facts, not guesses: names of files, functions, tables and endpoints as
  they are written.
- Record a decision the code settles with the source `code`, and say where.
- Never ask a person what the code already answers.

## Cite Every Path Exactly

- Write each path from the repository's root, exactly as it is spelled.
- A file you will change must exist; a file you will create must not.
- Name a function, table or endpoint only if you have seen it, or if the design
  creates it.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "Standard projects put this in `src/routes.py`, so I can cite it without checking." | Unchecked paths fail readiness review as `missing_path` or `nonexistent_reference`. Read the file first. |
| "Let me ask the user which database or test runner they use." | `pyproject.toml`, `package.json`, and existing tests already answer this. Never ask what the code settles. |
| "I will introduce a new helper library to make this cleaner." | Reuse existing modules and dependencies before adding a new dependency. |
| "I read the entry point; I can guess the model fields." | Guessing schemas causes `contradicts_code` blockers. Inspect the actual model definitions. |

## References

Load `references/codebase-scouting.md` with `read_skill_file` for a compact scouting checklist covering config files, test harnesses, and symbol verification.

## Sources

Ported from Google's Elephant Goldfish plugin, the scouts of its `egm-bootstrap`
skill and its codebase details reviewer, and from coship-dev's `design` skill,
"read the code to answer what you can".
