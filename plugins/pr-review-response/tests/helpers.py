"""Builders for snapshot / response dicts used across tests."""
from __future__ import annotations

import copy
import hashlib
import json

from conftest import BASE, HEAD, MBASE, OWNER_ID, REPO, sha

RUN = "a" * 32


def canon(d) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def snap_item(n, agent="codex", label="blocker", path="app.py", line=3, **kw):
    it = {"item_id": f"rc-{n}", "kind": "inline_root", "agent": agent, "author_id": 199175422,
          "review_id": 1, "review_k": 1, "in_reply_to_id": None, "thread_root_id": n, "path": path,
          "line": line, "original_line": line, "outdated": False, "commit_id": HEAD, "label": label,
          "updated_at": "t", "body_sha256": "0" * 64, "fingerprint": sha(f"fp{n}"), "matches": []}
    it.update(kw)
    return it


def snapshot(items, cap_reached=False, non_actionable=()):
    s = {"version": 1, "run_id": RUN, "repo": REPO, "pr": 7, "head_sha": HEAD, "base_sha": BASE,
         "merge_base_sha": MBASE, "branch": "feat/x", "head_repo": REPO, "author_id": OWNER_ID,
         "state": "open", "publisher_id": OWNER_ID, "config_digest": "c" * 64, "collected_at": 1,
         "cap": {"codex": 1}, "cap_reached": cap_reached, "items": items,
         "non_actionable": list(non_actionable), "feedback_digest": "f" * 64,
         "source_bundle_sha256": "b" * 64}
    s["digest"] = hashlib.sha256(canon(s)).hexdigest()
    return s


def fields(**kw):
    f = {"reason": None, "question": None, "plan": None, "test_name": None, "evidence": []}
    f.update(kw)
    return f


def r_item(item_id, verdict, result, commit=None, **f):
    defaults = {
        "fixed": dict(plan="validate host", test_name="test_host_validated"),
        "fix_failed": dict(plan="validate host"),
        "pushed_back": dict(reason="the value is a constant.", evidence=["app.py:1"]),
        "clarification_asked": dict(question="Which caller do you mean?"),
        "already_addressed": dict(evidence=["app.py:1"]),
        "escalated": dict(reason="needs the owner"),
    }.get(result, {})
    return {"item_id": item_id, "verdict": verdict, "result": result, "commit": commit,
            "fields": fields(**{**defaults, **f})}


def response(snap, items, status="ready", origin="fixes", accepted=(), skipped=(), fix_head=None,
             bundle=None, commits=()):
    r = {"version": 1, "run_id": snap["run_id"], "snapshot_digest": snap["digest"], "status": status,
         "origin": origin, "base_head_sha": snap["head_sha"],
         "fix_head_sha": fix_head if status == "ready" else None,
         "bundle": bundle if status == "ready" else None,
         "claims": {"tests": [], "verification": []}, "guard": {"status": "ok", "protected": []},
         "items": items, "approval": {"accepted": list(accepted), "skipped": list(skipped)}}
    if status == "ready" and bundle is None:
        r["bundle"] = {"sha256": "1" * 64, "prerequisite": snap["head_sha"], "tip": fix_head or sha("tip"),
                       "commits": len(commits)}
        r["fix_head_sha"] = r["bundle"]["tip"]
    r["digest"] = hashlib.sha256(canon(r)).hexdigest()
    return r


def redigest(r):
    r = copy.deepcopy(r)
    r.pop("digest", None)
    r["digest"] = hashlib.sha256(canon(r)).hexdigest()
    return r
