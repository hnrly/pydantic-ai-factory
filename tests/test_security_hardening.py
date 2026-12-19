"""Security hardening tests: secret redaction, sandbox confinement, and keep-out scanning."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pydantic_ai.workspaces import LocalWorkspaceBackend

from pydantic_ai_factory import (
    DEFAULT_REDACTOR,
    REDACTED,
    Artifact,
    Factory,
    Goal,
    MemoryStore,
    RedactingFilter,
    SecretRedactor,
    StationContext,
    install_log_redaction,
    redact_artifact,
    redact_text,
    redact_value,
    station,
)
from pydantic_ai_factory._tracing import annotate, mark_error
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app
from pydantic_ai_factory_software.workspaces import (
    DockerWorkspace,
    GitWorktreeWorkspace,
    worktree_permissions,
)
from scripts.keep_out_scan import parse_terms, scan_text

# Construct synthetic test credentials dynamically so keep_out_scan never flags this test file.
_FAKE_OPENAI = "sk-" + "proj-" + ("A1b2C3d4E5" * 3)
_FAKE_GH = "ghp_" + ("9z8y7x6w5v" * 4)
_FAKE_AWS = "AKIA" + "0123456789ABCDEF"
_FAKE_PEM = "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBg==\n-----END " + "PRIVATE KEY-----"
_FAKE_URL = "https://service:" + "s3cr3tP4ss" + "@db.internal:5432/factory"
_FAKE_BEARER = "Bearer " + ("eyJhbGciOiJIUzI1NiJ9." + "payload1234567890")
_FAKE_PAIG = "paig_" + ("AbCdEf0123456789" * 2)
_FAKE_LOGFIRE = "pylf_v1_" + ("us_0123456789abcdef" * 2)


class _Report(BaseModel):
    summary: str
    headers: dict[str, str]


def test_secret_redactor_scrubs_credentials_and_sensitive_keys() -> None:
    text = (
        f"openai={_FAKE_OPENAI} gh={_FAKE_GH} aws={_FAKE_AWS} db={_FAKE_URL} "
        f"auth={_FAKE_BEARER} gw={_FAKE_PAIG} lf={_FAKE_LOGFIRE}"
    )
    cleaned = redact_text(text)
    assert _FAKE_OPENAI not in cleaned
    assert _FAKE_GH not in cleaned
    assert _FAKE_AWS not in cleaned
    assert _FAKE_PAIG not in cleaned
    assert _FAKE_LOGFIRE not in cleaned
    assert "s3cr3tP4ss" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "https://service:[REDACTED]@db.internal:5432/factory" in cleaned
    assert f"Bearer {REDACTED}" in cleaned

    pem_cleaned = redact_text(f"key:\n{_FAKE_PEM}\ndone")
    assert "MIIEvQIBADANBg==" not in pem_cleaned
    assert REDACTED in pem_cleaned

    nested = {
        "api_key": "plain-secret-value",
        "X-Webhook-Secret": "whsec_1234",
        "safe": "visible",
        "items": [{"password": "hunter2", "note": f"token {_FAKE_GH}"}],
    }
    redacted_nested = redact_value(nested)
    assert redacted_nested["api_key"] == REDACTED
    assert redacted_nested["X-Webhook-Secret"] == REDACTED
    assert redacted_nested["safe"] == "visible"
    assert redacted_nested["items"][0]["password"] == REDACTED
    assert _FAKE_GH not in redacted_nested["items"][0]["note"]
    # Input dict must not be mutated.
    assert nested["api_key"] == "plain-secret-value"


def test_logging_redacting_filter_scrubs_messages_and_args() -> None:
    logger = logging.getLogger("pydantic_ai_factory.test_redaction")
    logger.setLevel(logging.INFO)
    records: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = _Capture()
    flt = install_log_redaction("pydantic_ai_factory.test_redaction")
    assert isinstance(flt, RedactingFilter)
    # Installing twice returns the existing filter instead of duplicating it.
    assert install_log_redaction("pydantic_ai_factory.test_redaction") is flt
    logger.addHandler(handler)
    try:
        logger.info("Using key %s and %s", _FAKE_OPENAI, {"password": "pw"})
    finally:
        logger.removeHandler(handler)
        logger.removeFilter(flt)

    assert len(records) == 1
    assert _FAKE_OPENAI not in records[0]
    assert "'password': '[REDACTED]'" in records[0]


def test_tracing_annotate_and_mark_error_redact_secrets() -> None:
    attrs: dict[str, Any] = {}
    statuses: list[str] = []

    class _FakeSpan:
        def is_recording(self) -> bool:
            return True

        def set_attribute(self, key: str, value: Any) -> None:
            attrs[key] = value

        def set_status(self, status: Any) -> None:
            statuses.append(status.description)

    fake_span: Any = _FakeSpan()
    annotate(fake_span, {"factory.note": f"leaked {_FAKE_OPENAI}", "factory.tags": [_FAKE_GH]})
    mark_error(fake_span, f"failed with {_FAKE_URL}")

    assert _FAKE_OPENAI not in attrs["factory.note"]
    assert _FAKE_GH not in attrs["factory.tags"][0]
    assert "s3cr3tP4ss" not in statuses[0]


def test_redact_artifact_preserves_clean_digest_and_rehashes_redacted_payload() -> None:
    clean = Artifact.create(_Report(summary="All good", headers={"x-env": "prod"}))
    assert redact_artifact(clean) is clean

    dirty = Artifact.create(
        _Report(
            summary=f"Used {_FAKE_OPENAI}",
            headers={"authorization": _FAKE_BEARER, "x-env": "prod"},
        )
    )
    redacted = redact_artifact(dirty)
    assert redacted.ref != dirty.ref
    assert _FAKE_OPENAI not in redacted.payload.summary
    assert redacted.payload.headers["authorization"] == REDACTED
    assert redacted.payload.headers["x-env"] == "prod"
    redacted.verify()


@pytest.mark.anyio
async def test_board_api_redacts_secrets_in_run_detail_and_board_views(tmp_path: Path) -> None:
    @station
    async def produce(ctx: StationContext, goal: Goal) -> str:
        return f"Connected to {_FAKE_URL} using {_FAKE_OPENAI}"

    def build_factory(model: Any) -> Factory:
        del model
        return Factory("redacted-board", [produce])

    store = MemoryStore()
    dispatcher = SQLiteDispatcher(tmp_path / "jobs.db")
    factory = build_factory(None)
    run = await factory.run(Goal(f"Deploy with {_FAKE_GH}"), store=store)

    app = board_app(build_factory, store, dispatcher)
    client = TestClient(app)

    board_resp = client.get("/api/board")
    assert board_resp.status_code == 200
    assert _FAKE_GH not in board_resp.text
    assert _FAKE_OPENAI not in board_resp.text
    assert "s3cr3tP4ss" not in board_resp.text

    detail_resp = client.get(f"/api/runs/{run.run_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert _FAKE_OPENAI not in (detail["output"] or "")
    assert "s3cr3tP4ss" not in (detail["output"] or "")
    assert REDACTED in (detail["output"] or "")

    # Opt-out with redactor=None returns raw output when explicitly requested.
    raw_client = TestClient(board_app(build_factory, store, dispatcher, redactor=None))
    raw_detail = raw_client.get(f"/api/runs/{run.run_id}").json()
    assert _FAKE_OPENAI in (raw_detail["output"] or "")


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


@pytest.mark.posix_only
@pytest.mark.anyio
async def test_git_worktree_workspace_and_docker_workspace_enforce_confinement(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("top-secret-outside", encoding="utf-8")
    _init_git_repo(repo)

    with GitWorktreeWorkspace(repo) as ws:
        wt_path = ws.worktree_path
        assert wt_path is not None
        backend = LocalWorkspaceBackend(wt_path)

        # Writing inside the worktree never mutates the main checkout.
        readme = str(wt_path / "README.md")
        await backend.write_bytes(readme, b"modified in worktree\n")
        assert (repo / "README.md").read_text(encoding="utf-8") == "original\n"
        assert (wt_path / "README.md").read_text(encoding="utf-8") == "modified in worktree\n"

        # Relative traversal paths are rejected outright by LocalWorkspaceBackend.
        with pytest.raises((PermissionError, ValueError)):
            await backend.read_bytes("../outside-secret.txt")

        # Symlink pointing outside the worktree resolves outside wt_path.
        escape_link = wt_path / "escape_link.txt"
        escape_link.symlink_to(outside)
        resolved = Path(await backend.realpath(str(escape_link)))
        assert not resolved.is_relative_to(wt_path.resolve())

    # Ephemeral worktree is removed after exiting the context manager.
    assert not wt_path.exists()

    # Default worktree permissions hold dangerous/network commands for human approval.
    perms = worktree_permissions("auto")
    assert perms.mode == "auto"

    # DockerWorkspace defaults to no internet access for hermetic CI runs.
    docker_ws = DockerWorkspace(image="python:3.13-slim")
    assert docker_ws.allow_internet_access is False


def test_keep_out_scan_catches_credentials_private_keys_and_private_terms() -> None:
    sample = "\n".join(
        [
            f"key = '{_FAKE_OPENAI}'",
            _FAKE_PEM.splitlines()[0],
            "path = '/" + "home/alice/project'",
            "secret = 'ProjectOrion'",
            f"allowed = '{_FAKE_GH}'  # keep-out: allow",
        ]
    )
    terms = parse_terms("ProjectOrion")
    findings = scan_text("src/example.py", sample, terms)
    rules = [f.rule for f in findings]
    assert "credential" in rules
    assert "private key" in rules
    assert "personal home directory" in rules
    assert "private term 1" in rules
    # Line 5 carried keep-out: allow and must not be flagged.
    assert all(f.line != 5 for f in findings)
    assert DEFAULT_REDACTOR.contains_secret(_FAKE_OPENAI)
    assert not SecretRedactor().contains_secret("completely clean text")
