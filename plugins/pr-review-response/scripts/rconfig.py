"""Trusted configuration for pr-review-response. Never read from a PR.

Shares the allowlist file with pr-security-review
($PR_SECURITY_REVIEW_ALLOWLIST or ~/.config/pr-security-review/allowlist.json).
A repo takes part only if its entry has a `respond` object:

  "respond": {"authors": [int], "publisher_id": int,
              "reviewers": [{"id": int, "agent": str, "review_body": "ignore"|"item"}],
              "test_cmd": [str, ...], "test_timeout_s": int,
              "max_files": int, "max_changed_lines": int,
              "https_proxy": str (optional, the only proxy git may use)}

The `respond` object is strict: unknown keys, bools where ints are expected,
duplicate ids, and shell test commands raise NotAllowed. Other keys of the
entry belong to pr-security-review and are kept as they are.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Optional

PROTECTED_POLICY_VERSION = 1
REQUIRED = {"authors", "publisher_id", "reviewers", "test_cmd", "test_timeout_s",
            "max_files", "max_changed_lines"}
OPTIONAL = {"https_proxy"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "env", "busybox"}
INLINE_CODE_FLAGS = {"-c", "-e", "--eval", "--command"}


class NotAllowed(Exception):
    pass


def allowlist_path() -> Path:
    env = os.environ.get("PR_SECURITY_REVIEW_ALLOWLIST")
    return Path(env) if env else Path.home() / ".config" / "pr-security-review" / "allowlist.json"


def _int(v, what: str, positive: bool = True) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or (positive and v <= 0):
        raise NotAllowed(f"{what} must be a positive integer")
    return v


def _respond(r) -> dict:
    if not isinstance(r, dict):
        raise NotAllowed("'respond' must be an object")
    unknown = set(r) - REQUIRED - OPTIONAL
    if unknown:
        raise NotAllowed(f"unknown respond keys: {sorted(unknown)}")
    missing = REQUIRED - set(r)
    if missing:
        raise NotAllowed(f"missing respond keys: {sorted(missing)}")
    authors = r["authors"]
    if not isinstance(authors, list) or not authors:
        raise NotAllowed("'authors' must be a non-empty list")
    for a in authors:
        _int(a, "author id")
    if len(set(authors)) != len(authors):
        raise NotAllowed("duplicate author ids")
    _int(r["publisher_id"], "publisher_id")
    revs = r["reviewers"]
    if not isinstance(revs, list):
        raise NotAllowed("'reviewers' must be a list")
    ids = []
    for rv in revs:
        if not isinstance(rv, dict) or set(rv) != {"id", "agent", "review_body"}:
            raise NotAllowed("each reviewer needs exactly id, agent, review_body")
        ids.append(_int(rv["id"], "reviewer id"))
        if not isinstance(rv["agent"], str) or not rv["agent"].strip():
            raise NotAllowed("reviewer agent must be a non-empty string")
        if rv["review_body"] not in ("ignore", "item"):
            raise NotAllowed("review_body must be 'ignore' or 'item'")
    if len(set(ids)) != len(ids):
        raise NotAllowed("duplicate reviewer ids")
    cmd = r["test_cmd"]
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
        raise NotAllowed("'test_cmd' must be a non-empty list of non-empty strings")
    if Path(cmd[0]).name in SHELLS or any(x in INLINE_CODE_FLAGS for x in cmd):
        raise NotAllowed("'test_cmd' must not run a shell or inline code")
    for k in ("test_timeout_s", "max_files", "max_changed_lines"):
        _int(r[k], k)
    if "https_proxy" in r and not (isinstance(r["https_proxy"], str) and r["https_proxy"].startswith(("http://", "https://"))):
        raise NotAllowed("'https_proxy' must be an http(s) URL")
    return dict(r)


def entry(repo: str, path: Optional[Path] = None) -> dict:
    p = path or allowlist_path()
    if not p.exists():
        raise NotAllowed(f"no allowlist at {p}")
    try:
        data = json.loads(p.read_text())
    except ValueError as exc:
        raise NotAllowed(f"allowlist is not JSON: {exc}") from exc
    repos = data.get("repos") if isinstance(data, dict) else None
    if not isinstance(repos, dict):
        raise NotAllowed("allowlist has no 'repos' object")
    key = next((k for k in repos if k.lower() == repo.lower()), None)
    if key is None:
        raise NotAllowed(f"{repo} is not in the allowlist")
    e = dict(repos[key])
    if "respond" not in e:
        raise NotAllowed(f"{repo} has no 'respond' object")
    forks = e.get("forks", False)
    if not isinstance(forks, bool):
        raise NotAllowed("'forks' must be a boolean")
    e["forks"] = forks
    e["respond"] = _respond(e["respond"])
    e["repo"] = key
    return e


def digest(e: dict) -> str:
    """sha256 of the canonical entry plus the protected-path policy version."""
    canon = json.dumps({"entry": e, "protected_policy": PROTECTED_POLICY_VERSION},
                       sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()
