# Codebase Scouting Checklist

Before asking a person or drafting a design, verify each item directly in the repository:

- **Instructions & conventions:** `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, linter/type-checker config.
- **Package & runtime:** `pyproject.toml` / `package.json` / `Cargo.toml`, lockfiles, existing dependencies, Python/Node version.
- **Architecture boundaries:** module layout, import-linter rules, public `__init__.py` exports.
- **Data layer:** models, schemas, migrations, stores, serialisation formats.
- **Test harness:** test runner command, fixtures, mocks/fakes (`TestModel`, `FunctionModel`), CI workflow commands.
- **Exact path verification:** confirm every `modify`/`delete` path exists and every `create` path does not exist.
