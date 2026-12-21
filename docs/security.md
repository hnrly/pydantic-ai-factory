---
title: Security and secret redaction
description: Keep credentials out of logs, traces, artifacts and board responses, and confine what agents can touch.
---

# Security and secret redaction

Agents handle credentials, and credentials leak into text: a log line, a trace, a stored artifact, a web response. The library redacts known secret shapes before they leave in traces and board responses. For logs and artifacts, you turn it on.

```python
from pydantic_ai_factory import (
    Artifact,
    install_log_redaction,
    redact_artifact,
    redact_text,
)

# Scrub credentials from every log record emitted under pydantic_ai_factory.
install_log_redaction()

clean = redact_text("Bearer eyJhbGciOiJIUzI1NiJ9.payload1234567890")
print(clean)
#> Bearer [REDACTED]

artifact = Artifact.create({"note": "ok", "api_key": "plain-secret"})
safe = redact_artifact(artifact)
print(safe.payload["api_key"])
#> [REDACTED]
```

## What is redacted

`DEFAULT_REDACTOR`, a `SecretRedactor`, replaces two kinds of secret with `[REDACTED]`:

- **Text that looks like a credential**: OpenAI and Anthropic keys (`sk-...`), GitHub, PyPI, Slack, AWS, Google, Pydantic AI Gateway and Logfire tokens, private key blocks, `Bearer` tokens, and passwords in `scheme://user:password@host` URLs.
- **Values under a secret-sounding key**, such as `api_key`, `token`, `password`, `client_secret` or `authorization`, in any nested dict.

`redact_text` works on a string, and `redact_value` on nested dicts, lists and tuples. Neither changes its input.

To catch your own secret shapes, extend the default: `DEFAULT_REDACTOR.with_patterns([("internal", re.compile(...))])`. Pass the result as `redactor=` to the functions on this page.

## Where it applies

| Where | How |
|---|---|
| OpenTelemetry spans | Always. String attributes, error messages and stack traces are redacted. |
| Board API responses | By default. `board_app` redacts `/api/board`, `/api/board/events`, `/api/runs`, `/api/runs/{run_id}` and `/api/jobs/{job_id}`. Pass `redactor=None` only for local debugging. |
| Logs | When you call `install_log_redaction()`. It adds a `RedactingFilter` to the `pydantic_ai_factory` logger and the handlers its records reach. Add `RedactingFilter` to other loggers yourself. |
| Artifacts | When you call `redact_artifact`. An artifact with no secrets comes back unchanged. Otherwise you get a new artifact with a new digest, since the content changed. |

Stores do not redact on their own: an artifact you save is kept as it is.

## Confining agents

Redaction cleans up text after the fact. Confinement limits what an agent can reach in the first place. The [software factory](software-factory.md) builds in a sandbox:

- **Locally**, `GitWorktreeWorkspace` keeps file operations inside a throwaway git worktree. Its `worktree_permissions("auto")` holds destructive and network commands for a person's approval.
- **In CI**, `DockerWorkspace` runs in a container with no network by default (`allow_internet_access=False`).

[Build station](build-station.md) has the details.

## Before you push

From a checkout of the repository, the keep-out scan catches credentials, private keys, personal home paths and private terms:

```bash
uv run python scripts/keep_out_scan.py
```
