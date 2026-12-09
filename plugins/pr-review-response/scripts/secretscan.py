"""Secret patterns, redaction and marker escaping, vendored from
iam-dev/claude-code-security-review @ da4f093 (plugins/pr-security-review/
scripts/findings.py, MIT). Byte-identical per definition; drift-tested.
Named secretscan (not secrets) so it never shadows the stdlib module.
"""
from __future__ import annotations

import re
from typing import List, Pattern

SECRET_PATTERNS: List[Pattern] = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b\s*[:=]\s*[\"']?[^\s\"']{8,}"),
]


def contains_secret(text: str) -> bool:
    return any(p.search(text or "") for p in SECRET_PATTERNS)


def redact(text: str) -> str:
    """Secondary safeguard only; findings that quote secrets are rejected."""
    out = text or ""
    for p in SECRET_PATTERNS:
        out = p.sub("[REDACTED]", out)
    return out


def escape_markers(text: str) -> str:
    return (text or "").replace("<!--", "&lt;!--").replace("-->", "--&gt;")
