"""Local publication journal: one JSON-lines file per PR.

  ~/.local/state/pr-review-response/journal/<owner>__<repo>/pr-<n>.jsonl

Each line: {v: 1, seq, run_id, kind, op_id, manifest_digest, ..., sha256}
where sha256 covers the canonical JSON of every other key. kinds:
  intent        op about to be attempted; carries `op` and `items`
  result        outcome of an op: completed | rejected | aborted_precheck |
                rejected_retryable | abandoned
  recovered     owner-driven recovery note (recover)
  run_complete  every required op of the run completed
  run_abandoned / run_failed   explicit terminal states

The file is fsynced after each line and its directory when created. A
partial or bad line, or a seq gap, raises JournalCorrupt: callers report
`needs_reconciliation` and never guess.

The journal records GitHub operations, not items (B15). History for the next
collection is derived from completed operations (S24, I02).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Dict, List

import git_safe

V = 1
CLOSING = {"completed", "rejected", "aborted_precheck", "rejected_retryable", "abandoned"}
TERMINAL_RUN = {"run_complete", "run_abandoned", "run_failed"}
ATTEMPT_RESULTS = {"fixed", "fix_failed"}
REPLY_OPS = {"thread_reply", "issue_comment"}


class JournalCorrupt(Exception):
    pass


def path(repo: str, pr: int) -> Path:
    owner, name = repo.split("/", 1)
    return git_safe.state_dir() / "journal" / f"{owner}__{name}" / f"pr-{int(pr)}.jsonl"


def _canon(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read(repo: str, pr: int) -> List[dict]:
    p = path(repo, pr)
    if not p.exists():
        return []
    raw = p.read_bytes()
    if raw and not raw.endswith(b"\n"):
        raise JournalCorrupt("partial last line")
    out = []
    for n, line in enumerate(raw.split(b"\n")[:-1], start=1):
        try:
            rec = json.loads(line)
        except ValueError as exc:
            raise JournalCorrupt(f"line {n} is not JSON") from exc
        if not isinstance(rec, dict):
            raise JournalCorrupt(f"line {n} is not an object")
        want = rec.pop("sha256", None)
        if want != hashlib.sha256(_canon(rec)).hexdigest():
            raise JournalCorrupt(f"line {n} checksum mismatch")
        if rec.get("v") != V or rec.get("seq") != n:
            raise JournalCorrupt(f"line {n} has bad version or sequence")
        out.append(rec)
    return out


def append(repo: str, pr: int, record: dict) -> dict:
    p = path(repo, pr)
    created_dir = not p.parent.exists()
    git_safe.private_dir(p.parent)
    if created_dir:
        _fsync_dir(p.parent.parent)
    seq = len(read(repo, pr)) + 1
    rec = {**record, "v": V, "seq": seq}
    rec["sha256"] = hashlib.sha256(_canon(rec)).hexdigest()
    new_file = not p.exists()
    fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, _canon(rec) + b"\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    if new_file:
        _fsync_dir(p.parent)
    return rec


def op_states(records: List[dict]) -> Dict[tuple, dict]:
    """{(run_id, op_id): {"intent": rec, "status": last status or None}}."""
    ops: Dict[tuple, dict] = {}
    for r in records:
        key = (r.get("run_id"), r.get("op_id"))
        if r.get("kind") == "intent":
            ops.setdefault(key, {"intent": r, "status": None})["intent"] = r
            ops[key]["status"] = None
        elif r.get("kind") in ("result", "recovered") and key in ops:
            ops[key]["status"] = r.get("status")
    return ops


def open_intents(records: List[dict]) -> List[dict]:
    return [v["intent"] for v in op_states(records).values() if v["status"] not in CLOSING]


def history(records: List[dict]) -> dict:
    """Entries for items of completed ops, answered items, fix attempts per root."""
    per_item: Dict[tuple, dict] = {}
    for (run_id, op_id), st in op_states(records).items():
        if st["status"] != "completed":
            continue
        kind = (st["intent"].get("op") or {}).get("kind")
        for it in st["intent"].get("items") or []:
            key = (run_id, it["item_id"])
            e = per_item.setdefault(key, {**{k: it.get(k) for k in (
                "item_id", "root_item_id", "thread_root_id", "fingerprint", "verdict", "result", "commit")},
                "run_id": run_id, "op_ids": [], "fix_published": False, "reply_published": False})
            e["op_ids"].append(op_id)
            if kind == "push":
                e["fix_published"] = True
            elif kind in REPLY_OPS:
                e["reply_published"] = True
    entries = sorted(per_item.values(), key=lambda e: (e["run_id"], e["item_id"]))
    attempts: Dict[str, int] = {}
    for e in entries:  # one attempt per item per run, whatever ops it was in
        if e["result"] in ATTEMPT_RESULTS:
            root = e["root_item_id"] or e["item_id"]
            attempts[root] = attempts.get(root, 0) + 1
    for e in entries:
        e["attempt"] = e["result"] in ATTEMPT_RESULTS
    answered = sorted({e["item_id"] for e in entries if e["reply_published"]})
    return {"entries": entries, "answered": answered, "attempts": attempts}


# ------------------------------------------------------------------ run state

def run_state(records: List[dict], run_id: str) -> dict:
    """{closed: terminal kind or None, ops: {op_id: last status}, manifest_digest}."""
    mine = [r for r in records if r.get("run_id") == run_id]
    closed = None
    for r in mine:
        if r.get("kind") in TERMINAL_RUN:
            closed = r["kind"]
    ops = {op_id: st["status"] for (rid, op_id), st in op_states(records).items() if rid == run_id}
    digest = next((r.get("manifest_digest") for r in mine if r.get("manifest_digest")), None)
    return {"closed": closed, "ops": ops, "manifest_digest": digest}


# ---------------------------------------------------------------------- lock

def lock_path(repo: str, pr: int) -> Path:
    owner, name = repo.split("/", 1)
    return git_safe.state_dir() / "locks" / f"{owner}__{name}" / f"pr-{int(pr)}.lock"


def read_lock(repo: str, pr: int):
    p = lock_path(repo, pr)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except ValueError:
        return {"corrupt": True}


def lock(repo: str, pr: int):
    """attempt_id if acquired, None if held. Never broken automatically."""
    import socket
    import time
    import uuid
    p = lock_path(repo, pr)
    created_dir = not p.parent.exists()
    git_safe.private_dir(p.parent)
    if created_dir:
        _fsync_dir(p.parent.parent)
    attempt = uuid.uuid4().hex
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "attempt_id": attempt,
                                 "created_at": int(time.time())}).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(p.parent)
    return attempt


def release(repo: str, pr: int, attempt_id: str) -> str:
    cur = read_lock(repo, pr)
    if cur is None:
        return "absent"
    if not attempt_id or cur.get("attempt_id") != attempt_id:
        return "not_owner"
    p = lock_path(repo, pr)
    p.unlink()
    _fsync_dir(p.parent)
    return "ok"
