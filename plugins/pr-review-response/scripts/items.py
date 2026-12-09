"""Feedback normalisation: labels, fingerprints, out-of-diff findings, matching.

A fingerprint is only a *candidate* for "same issue", never an identity (N14).
Items without a path or line get no fingerprint (N13).
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Dict, List, Optional

SECURITY_AGENT = "pr-security-review"
LABELS = ("blocker", "should-fix", "nit")
LABEL_RE = re.compile(r"^\s*\*\*(blocker|should-fix|nit)\*\*")
SEC_LINE_RE = re.compile(r"^\s*\*\*(blocker|should-fix|nit)\*\* · (\S+) · (\S+)")
CODEX_RE = re.compile(r"!\[(P[0-3]) Badge\]\(https://img\.shields\.io/badge/P[0-3]-")
CODEX_LABELS = {"P0": "blocker", "P1": "blocker", "P2": "should-fix", "P3": "nit"}
OUT_OF_DIFF_HEADER = "Findings outside the diff:"
BULLET_RE = re.compile(r"^- `([^`\n]+):(\d+)` (.*)$")
LINE_BUCKET = 5


def parse_label(body: str) -> str:
    body = body or ""
    m = LABEL_RE.match(body)
    if m:
        return m.group(1)
    m = CODEX_RE.search(body[:400])
    if m:
        return CODEX_LABELS[m.group(1)]
    return "unlabeled"


def _line(item: dict) -> Optional[int]:
    ln = item.get("original_line")
    return ln if ln is not None else item.get("line")


def fingerprint(item: dict) -> Optional[str]:
    path, line = item.get("path"), _line(item)
    if not path or line is None:
        return None
    key = [item.get("agent"), path]
    if item.get("agent") == SECURITY_AGENT:
        m = SEC_LINE_RE.match(item.get("body") or "")
        if m:
            key += [m.group(3), m.group(2)]  # category, severity
    key.append(int(line) // LINE_BUCKET)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def out_of_diff(review_body: str) -> List[dict]:
    """Bullets of a pr-security-review body's 'Findings outside the diff:' list."""
    lines = (review_body or "").split("\n")
    try:
        start = lines.index(OUT_OF_DIFF_HEADER)
    except ValueError:
        return []
    out = []
    for ln in lines[start + 1:]:
        m = BULLET_RE.match(ln)
        if not m:
            break
        out.append({"path": m.group(1), "line": int(m.group(2)), "body": m.group(3)})
    return out


def matches(item: dict, history: dict) -> List[dict]:
    """Thread match first, then fingerprint candidates (S11)."""
    out: List[dict] = []
    entries = history.get("entries") or []
    root = item.get("thread_root_id")
    if root is not None:
        for e in entries:
            if e["item_id"] != item["item_id"] and (e.get("thread_root_id") == root or e["item_id"] == f"rc-{root}"):
                m = {"prior_item_id": e["item_id"], "how": "thread"}
                if m not in out:
                    out.append(m)
    fp = item.get("fingerprint")
    if fp:
        for e in entries:
            if e.get("fingerprint") == fp and e["item_id"] != item["item_id"]:
                m = {"prior_item_id": e["item_id"], "how": "fingerprint"}
                if m not in out and not any(x["prior_item_id"] == e["item_id"] for x in out):
                    out.append(m)
    return out
