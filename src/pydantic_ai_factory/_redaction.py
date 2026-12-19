"""Secret redaction for logs, OpenTelemetry traces, artifacts, and Board API responses.

This is a side module that any layer may use. It depends only on the standard library
so logging filters, tracing spans, artifact helpers, and the web board all share one
canonical set of credential patterns.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "DEFAULT_REDACTOR",
    "DEFAULT_SECRET_KEYS",
    "DEFAULT_SECRET_PATTERNS",
    "REDACTED",
    "RedactingFilter",
    "SecretRedactor",
    "install_log_redaction",
    "redact_text",
    "redact_value",
]

REDACTED = "[REDACTED]"
"""The text that replaces a secret."""

DEFAULT_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "openai_or_anthropic_key",
        re.compile(r"\bsk-(?:(?:ant|proj|live|test)-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})"),
    ),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,}")),
    ("pypi_token", re.compile(r"\bpypi-[A-Za-z0-9_-]{50,}")),
    ("slack_token", re.compile(r"\b(?:xox[abprs]|xapp)-[A-Za-z0-9-]{20,}")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("pydantic_ai_gateway_key", re.compile(r"\bpaig_[A-Za-z0-9_-]{16,}")),
    ("logfire_token", re.compile(r"\bpylf_v\d+_[A-Za-z0-9_-]{16,}")),
    (
        "private_key_block",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
            r"[\s\S]*?"
            r"-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
        ),
    ),
    (
        "private_key_header",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"),
    ),
    (
        "bearer_token",
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    ),
    (
        "url_credentials",
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)([^/\s@]+)(@)"),
    ),
)
"""The named patterns that find secrets in text, such as API keys and bearer tokens."""

_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")


_AUTHORITY_STOPS = frozenset('/?#"<>\\')


def _redact_url_credentials(text: str, replacement: str) -> str:
    """Redact passwords in ``scheme://user:password@host`` URLs in linear time."""
    if "://" not in text:
        return text
    out: list[str] = []
    pos = 0
    length = len(text)
    while True:
        sep = text.find("://", pos)
        if sep == -1:
            out.append(text[pos:])
            return "".join(out)
        # Verify a valid RFC 3986 scheme immediately precedes "://", ignoring leading punctuation.
        scheme_start = sep
        while scheme_start > pos and text[scheme_start - 1] in _SCHEME_CHARS:
            scheme_start -= 1
        while scheme_start < sep and not text[scheme_start].isalpha():
            scheme_start += 1
        valid_scheme = scheme_start < sep
        authority_start = sep + 3
        # Scan authority up to whitespace, RFC 3986 terminators (/?#), or the next URL's scheme.
        next_sep = text.find("://", authority_start)
        if next_sep != -1:
            limit = next_sep
            while limit > authority_start and text[limit - 1] in _SCHEME_CHARS:
                limit -= 1
        else:
            limit = length
        authority_end = authority_start
        while (
            authority_end < limit
            and not text[authority_end].isspace()
            and text[authority_end] not in _AUTHORITY_STOPS
        ):
            authority_end += 1
        authority = text[authority_start:authority_end]
        at_idx = authority.rfind("@")
        colon_idx = authority.find(":", 0, at_idx) if at_idx > 0 else -1
        if valid_scheme and at_idx > 0 and 0 < colon_idx < at_idx - 1:
            out.append(text[pos : authority_start + colon_idx + 1])
            out.append(replacement)
            out.append(text[authority_start + at_idx : authority_end])
            pos = authority_end
        else:
            out.append(text[pos:authority_start])
            pos = authority_start


DEFAULT_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "auth_token",
        "bearer_token",
        "token",
        "secret",
        "secret_key",
        "client_secret",
        "signing_secret",
        "webhook_secret",
        "password",
        "passwd",
        "private_key",
        "authorization",
    }
)
"""Field names whose values are always redacted, whatever they hold."""


@dataclass(frozen=True)
class SecretRedactor:
    """Pure, immutable redactor for text and nested JSON-compatible structures."""

    patterns: tuple[tuple[str, re.Pattern[str]], ...] = field(
        default_factory=lambda: DEFAULT_SECRET_PATTERNS
    )
    sensitive_keys: frozenset[str] = field(default_factory=lambda: DEFAULT_SECRET_KEYS)
    replacement: str = REDACTED

    def redact_text(self, text: str) -> str:
        """Return ``text`` with every matching secret replaced by :attr:`replacement`."""
        result = text
        for name, pattern in self.patterns:
            if name == "url_credentials":
                result = _redact_url_credentials(result, self.replacement)
            elif name == "bearer_token":
                result = pattern.sub(f"Bearer {self.replacement}", result)
            else:
                result = pattern.sub(self.replacement, result)
        return result

    def is_sensitive_key(self, key: str) -> bool:
        """Return ``True`` when a mapping key names a secret field."""
        normalised = key.strip().lower().replace("-", "_")
        if normalised in self.sensitive_keys:
            return True
        if normalised.startswith("x_"):
            return normalised[2:] in self.sensitive_keys
        return False

    def redact_value(self, value: Any) -> Any:
        """Recursively redact strings and sensitive mapping entries without mutating ``value``."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            out: dict[Any, Any] = {}
            for key, item in value.items():  # pyright: ignore[reportUnknownVariableType]
                if isinstance(key, str) and self.is_sensitive_key(key):
                    out[key] = self.replacement if item is not None else None
                else:
                    out[key] = self.redact_value(item)
            return out
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]  # pyright: ignore[reportUnknownVariableType]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)  # pyright: ignore[reportUnknownVariableType]
        return value

    def contains_secret(self, text: str) -> bool:
        """Return ``True`` if ``text`` matches any configured secret pattern."""
        return self.redact_text(text) != text

    def with_patterns(
        self, extra_patterns: Sequence[tuple[str, re.Pattern[str]]]
    ) -> SecretRedactor:
        """Return a new redactor extending :attr:`patterns` with ``extra_patterns``."""
        return SecretRedactor(
            patterns=(*self.patterns, *extra_patterns),
            sensitive_keys=self.sensitive_keys,
            replacement=self.replacement,
        )


DEFAULT_REDACTOR = SecretRedactor()
"""A `SecretRedactor` with the default patterns and keys."""


def redact_text(text: str, *, redactor: SecretRedactor = DEFAULT_REDACTOR) -> str:
    """Redact credentials from ``text`` using ``redactor``."""
    return redactor.redact_text(text)


def redact_value(value: Any, *, redactor: SecretRedactor = DEFAULT_REDACTOR) -> Any:
    """Recursively redact credentials from ``value`` using ``redactor``."""
    return redactor.redact_value(value)


class RedactingFilter(logging.Filter):
    """Standard :class:`logging.Filter` that redacts secrets before records leave the logger."""

    def __init__(self, redactor: SecretRedactor = DEFAULT_REDACTOR) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._redactor.redact_text(record.msg)
        if record.args:
            if isinstance(record.args, Mapping):
                record.args = self._redactor.redact_value(record.args)
            else:
                record.args = tuple(self._redactor.redact_value(arg) for arg in record.args)
        if record.exc_info and record.exc_text is None:
            record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip()
        if isinstance(record.exc_text, str):
            record.exc_text = self._redactor.redact_text(record.exc_text)
        return True


def install_log_redaction(
    logger_name: str = "pydantic_ai_factory",
    *,
    redactor: SecretRedactor = DEFAULT_REDACTOR,
) -> RedactingFilter:
    """Attach a :class:`RedactingFilter` to ``logger_name`` and its handlers.

    Python's ``logging`` module runs logger-level filters only on records emitted
    directly to that logger, not on records propagated from child loggers such as
    ``pydantic_ai_factory.serve._board.detail``. Installing the filter on both the
    logger and the handlers that receive its propagated records ensures child-logger
    messages and tracebacks are redacted before leaving the process.
    """
    logger = logging.getLogger(logger_name)
    flt: RedactingFilter | None = None
    for existing in logger.filters:
        if isinstance(existing, RedactingFilter):
            flt = existing
            break
    if flt is None:
        flt = RedactingFilter(redactor)
        logger.addFilter(flt)
    handlers: list[logging.Handler] = list(logger.handlers)
    if logger.propagate:
        parent = logger.parent
        while parent is not None:
            handlers.extend(parent.handlers)
            parent = parent.parent if parent.propagate else None
    for handler in handlers:
        if not any(isinstance(existing, RedactingFilter) for existing in handler.filters):
            handler.addFilter(flt)
    return flt
