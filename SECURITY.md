# Security

Pydantic AI Factory is pre-release alpha software (`0.4.0`). It is a Python library you run in your own infrastructure, with your own model keys. There is no hosted service.

## What to keep in mind

- **Evidence is never approval.** Model output, diffs, and review findings are untrusted evidence. Plain-code gates and human `Checkpoint`s decide; a model never approves its own work.
- **Keep keys out of stores and logs.** Keep provider keys in environment variables, never in code, fixtures, or checked-in files. Use `SecretRedactor` (`DEFAULT_REDACTOR`) and `install_log_redaction()` to redact secrets from OpenTelemetry spans, logs, and Board API responses.
- **Treat run stores as private.** Run records and artifacts can contain prompts, diffs, and model replies. Protect SQLite files, Postgres databases, and S3 buckets accordingly.
- **Isolate code execution.** When running stations that write or execute code (such as `build_station` and `quality_station`), use `GitWorktreeWorkspace` with `worktree_permissions()` locally and `DockerWorkspace` (`--network none` by default) or a cloud sandbox in CI and unattended production runs.
- **Authenticate board callers and enforce checkpoint authorisation.** When serving the web board (`board_app`), put it behind authentication middleware or an authenticating reverse proxy so unauthenticated callers cannot read run details, and supply `actor_of` (or `who`) to resolve the caller's `Actor` from that verified identity (without it, `board_app` accepts caller-supplied identities). Pair it with `CheckpointAuthorizer` (the default) or a custom `Authorizer` so only authorised actors can start runs or approve, request changes, or reject a waiting run.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting on this repository. If it is not enabled, contact the maintainer privately through their GitHub profile before sharing details. Please do not put credentials or exploit details in a public issue.

There is no formal response-time SLA during pre-release. Use the latest version and pin your dependencies.
