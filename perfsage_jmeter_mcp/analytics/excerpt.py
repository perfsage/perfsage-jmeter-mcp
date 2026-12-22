"""Make third-party process output safe to put in errors and reports."""

from __future__ import annotations

import re

_MAX_CHARS = 2_000
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SECRETS = (
    (
        re.compile(
            r"""(?i)(authorization["']?\s*[:=]\s*["']?)(?:(?:bearer|basic|token)\s+)?[^\s"',;]+"""
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (
        re.compile(
            r"""(?i)((?:token|password|passwd|secret|api[_-]?key)["']?\s*[=:]\s*)"""
            r"""(?:"[^"]*"|'[^']*'|[^\s&"',;)]+)"""
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s]*@"), r"\1[REDACTED]@"),
    (re.compile(r"rvl_[A-Za-z0-9_-]+"), "[REDACTED]"),
)


def strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE.sub("", text)


def sanitized_excerpt(text: str) -> str:
    """Strip ANSI codes, redact obvious secrets, then keep at most ``_MAX_CHARS``.

    Both ends survive truncation: tracebacks put the reason last.
    """
    cleaned = strip_ansi(text).strip()
    for pattern, replacement in _SECRETS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) <= _MAX_CHARS:
        return cleaned
    half = _MAX_CHARS // 2 - 30
    marker = f" ... [truncated {len(cleaned) - 2 * half} chars] ... "
    return f"{cleaned[:half]}{marker}{cleaned[-half:]}"
