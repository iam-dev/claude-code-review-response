"""Zone C: trusted publisher. Run by the owner, on the owner's machine, with
the owner's gh. The only place that writes to GitHub.

  python3 respond_publish.py publish RESPONSE --snapshot DIR [--allow-protected PATH]...
                             [--confirm-manifest DIGEST]
  python3 respond_publish.py reconcile OWNER/REPO N
  python3 respond_publish.py recover OWNER/REPO N --run-id ID --confirm-stopped TEXT
                             [--abandon-unresolved "I accept that a duplicate reply may be posted"]
                             [--retry-push | --abandon-run]

Without --confirm-manifest, publish validates everything, writes the
manifest (manifest.json + manifest.md) and stops: zero GitHub writes.

Writes allowed: one fast-forward push of the PR head branch to
https://github.com/<repo>.git (never forced); review-comment replies; at
most one issue comment per run. Nothing else.

Documented limits: no transaction spans REST and git; the local lock does
not stop external writers; one publishing machine.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import artifact  # noqa: E402
import gh  # noqa: E402
import git_safe  # noqa: E402
import guard  # noqa: E402
import journal  # noqa: E402
import ledger_read  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import rconfig  # noqa: E402
import replies  # noqa: E402
import snapshot as snap_mod  # noqa: E402
import triage  # noqa: E402

ABANDON_ACK = "I accept that a duplicate reply may be posted"
RECOVER_WAIT_MINUTES = 15
MAX_BUNDLE = git_safe.MAX_BUNDLE_BYTES
MAX_COMMENT = 64 * 1024
FOOTER = ledger_read.FOOTER
THREAD_KINDS = {"inline_root", "inline_reply"}
RATE_LIMIT_RE = re.compile(r"rate limit|abuse|secondary", re.I)


class Invalid(Exception):
    pass


# ----------------------------------------------------------------- git ops

class GitOps:
    """Real git operations (tests substitute a fake remote)."""

    def __init__(self, proxy: Optional[str] = None):
        self.proxy = proxy

    def mirror(self, repo):
        return git_safe.mirror(repo, proxy=self.proxy)

    def import_repo(self, tag, mirror):
        return git_safe.import_repo(tag, mirror)

    def import_bundle(self, repo, bundle, expected):
        return git_safe.import_bundle(repo, bundle, expected)

    def remote_head(self, repo, branch):
        return git_safe.remote_head(repo, branch, proxy=self.proxy)

    def push(self, import_repo, repo, sha, branch, expected_old):
        """('ok' | 'rejected' | 'ambiguous', detail). Never forced."""
        git_safe.check_repo(import_repo, repo)
        try:
            git_safe.run(["push", "--porcelain", git_safe.github_url(repo), f"{sha}:refs/heads/{branch}"],
                         cwd=import_repo, timeout=120, proxy=self.proxy)
            return "ok", ""
        except git_safe.GitError as exc:
            msg = str(exc)
            if re.search(r"\[rejected\]|non-fast-forward|fetch first|protected branch|403|denied|"
                         r"remote rejected|pre-receive hook declined", msg, re.I):
                return "rejected", msg[:300]
            return "ambiguous", msg[:300]


# ------------------------------------------------------------ private copy

def _copy_private(src: Path, dst: Path, limit: int) -> None:
    """Regular files only (no symlinks, devices, FIFOs, hard links); the size
    limit is enforced while copying."""
    try:
        st = os.lstat(src)
    except FileNotFoundError as exc:
        raise Invalid(f"{src.name}: missing") from exc
    if not stat.S_ISREG(st.st_mode):
        raise Invalid(f"{src.name}: not a regular file")
    if st.st_nlink != 1:
        raise Invalid(f"{src.name}: hard-linked file refused")
    if st.st_size > limit:
        raise Invalid(f"{src.name}: {st.st_size} bytes, over {limit}")
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fst = os.fstat(fd)
        if (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
            raise Invalid(f"{src.name}: changed while opening")
        out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            total = 0
            while True:
                chunk = os.read(fd, 1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise Invalid(f"{src.name}: over {limit} bytes while copying")
                os.write(out, chunk)
            os.fsync(out)
        finally:
            os.close(out)
    finally:
        os.close(fd)


def _load_snapshot(snapshot_dir: Path) -> dict:
    root = (git_safe.state_dir() / "snapshots").resolve()
    d = Path(snapshot_dir)
    if d.is_symlink() or d.resolve().parent != root:
        raise Invalid("snapshot dir must be a zone A snapshot under the state directory")
    s = json.loads((d / "snapshot.json").read_text())
    if s.get("digest") != snap_mod.sha256(snap_mod.canon({k: v for k, v in s.items() if k != "digest"})):
        raise Invalid("snapshot digest mismatch")
    hist = json.loads((d / "history.json").read_text()) if (d / "history.json").exists() else {}
    return s, hist


def _commits(repo: Path, base: str, tip: str) -> List[dict]:
    out = []
    for sha in filter(None, git_safe.run(["rev-list", "--reverse", f"{base}..{tip}"], cwd=repo).split("\n")):
        ids = guard.TRAILER_RE.findall(git_safe.run(["log", "-1", "--format=%B", sha], cwd=repo))
        patch = git_safe.run(["show", "--no-color", "--no-ext-diff", "--format=fuller", "--patch", "--stat", sha],
                             cwd=repo)
        out.append({"sha": sha, "item_id": ids[0] if len(ids) == 1 else None, "patch": patch})
    return out


def marker(run_id: str, item_id: str) -> str:
    return f"<!-- pr-review-response run={run_id} item={item_id} -->"


def _root_item(it: dict, hist: dict) -> str:
    entries = {e["item_id"]: e for e in hist.get("entries") or []}
    for m in it.get("matches") or []:
        e = entries.get(m["prior_item_id"])
        if e:
            return e.get("root_item_id") or e["item_id"]
    return it["item_id"]


# ------------------------------------------------------------- P1 .. P4

def prepare(response_path: Path, snapshot_dir: Path, allow_protected: List[str], runner, git_ops) -> dict:
    """Validate and build the manifest. Never writes to GitHub."""
    attempt = uuid.uuid4().hex
    try:
        snap, hist = _load_snapshot(snapshot_dir)
    except (Invalid, OSError, ValueError) as exc:
        return {"status": "refused", "errors": [f"snapshot: {exc}"]}
    run_id, repo = snap["run_id"], snap["repo"]
    recv = git_safe.private_dir(git_safe.state_dir() / "received" / run_id / attempt)
    response_path = Path(response_path)
    try:
        _copy_private(response_path, recv / "response.json", artifact.MAX_RESPONSE_BYTES)
        resp = json.loads((recv / "response.json").read_text())
    except (Invalid, ValueError, OSError) as exc:
        return {"status": "invalid_artifact", "errors": [str(exc)]}
    errs = artifact.validate(resp, snap)
    if errs:
        return {"status": "invalid_artifact", "errors": errs}
    try:
        entry = rconfig.entry(repo)
    except rconfig.NotAllowed as exc:
        return {"status": "not_allowed", "errors": [str(exc)]}
    config_digest = rconfig.digest(entry)
    if config_digest != snap.get("config_digest"):
        return {"status": "refused", "errors": ["allowlist entry changed since collect: collect again"]}
    if artifact.publishes_nothing(resp):
        return {"status": "nothing_to_publish", "snap": snap, "resp": resp}

    mirror = git_ops.mirror(repo)
    imp = git_ops.import_repo(f"{run_id}-{attempt[:12]}", mirror)
    head = snap["head_sha"]
    if git_safe.run(["cat-file", "-t", head], cwd=imp, check=False).strip() != "commit":
        return {"status": "refused", "errors": [f"head {head} not in the local mirror"]}
    commits: List[dict] = []
    g = {"status": "ok", "protected": [], "errors": []}
    if resp["status"] == "ready":
        try:
            _copy_private(response_path.parent / "fixes.bundle", recv / "fixes.bundle", MAX_BUNDLE)
            git_ops.import_bundle(imp, recv / "fixes.bundle", resp["bundle"])
        except (Invalid, git_safe.InvalidBundle) as exc:
            return {"status": "invalid_artifact", "errors": [f"bundle: {exc}"]}
        tip = resp["fix_head_sha"]
        fixed_ids = [i["item_id"] for i in resp["items"] if i["result"] == "fixed"]
        g = guard.check_commits(imp, head, tip, fixed_ids, snap["limits"])
        if g["status"] == "refused":
            return {"status": "refused", "errors": g["errors"]}
        if sorted(set(allow_protected)) != g["protected"]:
            return {"status": "needs_owner", "protected": g["protected"],
                    "errors": ["--allow-protected must name exactly: " + " ".join(g["protected"])]}
        commits = _commits(imp, head, tip)
        errs = artifact.validate(resp, snap, commits=[{"sha": c["sha"], "item_id": c["item_id"]} for c in commits])
        if errs:
            return {"status": "invalid_artifact", "errors": errs}
    elif allow_protected:
        return {"status": "needs_owner", "errors": ["no commits: --allow-protected must be empty"]}

    # P3: evidence re-checked against blobs at the head (S21); replies built here.
    items_by_id = {it["item_id"]: it for it in snap["items"]}
    errors: List[str] = []
    texts = {}
    for it in resp["items"]:
        if it["result"] in ("pushed_back", "already_addressed", "fixed") and it["fields"]["evidence"]:
            bad = triage.check_evidence(imp, head, it["fields"]["evidence"])
            if bad:
                errors += [f"{it['item_id']}: evidence {b}" for b in bad]
        if it["result"] in artifact.REPLY_RESULTS:
            try:
                text = replies.build(items_by_id[it["item_id"]], it["result"], it["fields"], it["commit"])
            except (replies.Refused, ValueError) as exc:
                errors.append(f"{it['item_id']}: {exc}")
                continue
            hits = replies.lint_reply(text)
            if hits:
                errors.append(f"{it['item_id']}: reply contains {hits}")
            texts[it["item_id"]] = text
    if errors:
        return {"status": "refused", "errors": errors}

    ops: List[dict] = []
    resp_items = {i["item_id"]: i for i in resp["items"]}

    def hist_items(ids):
        return [{"item_id": i, "root_item_id": _root_item(items_by_id[i], hist),
                 "thread_root_id": items_by_id[i].get("thread_root_id"),
                 "fingerprint": items_by_id[i].get("fingerprint"), "verdict": resp_items[i]["verdict"],
                 "result": resp_items[i]["result"], "commit": resp_items[i]["commit"]} for i in ids]
    if resp["status"] == "ready":
        fixed = [i["item_id"] for i in resp["items"] if i["result"] == "fixed"]
        ops.append({"op_id": "push", "kind": "push", "item_ids": fixed,
                    "endpoint": git_safe.github_url(repo), "target_id": None, "body": None, "body_sha256": None,
                    "refspec": f"{resp['fix_head_sha']}:refs/heads/{snap['branch']}",
                    "expected_old": head, "new": resp["fix_head_sha"], "items": hist_items(fixed)})
    grouped = []
    for it in snap["items"]:
        iid = it["item_id"]
        if iid not in texts:
            continue
        if it["kind"] in THREAD_KINDS and isinstance(it.get("thread_root_id"), int):
            body = f"{texts[iid]}\n\n{marker(run_id, iid)}\n\n{FOOTER}"
            ops.append({"op_id": f"reply-{iid}", "kind": "thread_reply", "item_ids": [iid],
                        "endpoint": f"repos/{repo}/pulls/{snap['pr']}/comments/{it['thread_root_id']}/replies",
                        "target_id": it["thread_root_id"], "body": body,
                        "body_sha256": hashlib.sha256(body.encode()).hexdigest(), "refspec": None,
                        "items": hist_items([iid])})
        else:
            grouped.append(iid)
    if grouped:
        parts = []
        for iid in grouped:
            it = items_by_id[iid]
            where = f"`{replies.sanitise(it['path'])}:{it['line']}`" if it.get("path") else f"`{iid}`"
            parts.append(f"**{iid}** ({where}): {texts[iid]}")
        body = "\n\n".join(parts) + "\n\n" + "\n".join(marker(run_id, i) for i in grouped) + f"\n\n{FOOTER}"
        ops.append({"op_id": "issue-comment", "kind": "issue_comment", "item_ids": grouped,
                    "endpoint": f"repos/{repo}/issues/{snap['pr']}/comments", "target_id": None, "body": body,
                    "body_sha256": hashlib.sha256(body.encode()).hexdigest(), "refspec": None,
                    "items": hist_items(grouped)})
    for op in ops:
        if op["body"] is not None and len(op["body"].encode()) > MAX_COMMENT:
            return {"status": "refused", "errors": [f"{op['op_id']}: body over {MAX_COMMENT} bytes"]}

    m_items = []
    for it in resp["items"]:
        si = items_by_id[it["item_id"]]
        m_items.append({"item_id": it["item_id"], "agent": si["agent"], "label": si["label"],
                        "effective_verdict": artifact.effective_verdict(it, resp["approval"]),
                        "result": it["result"], "commit": it["commit"],
                        "reason": it["fields"].get("reason") if it["result"] in ("escalated", "pushed_back") else None})
    m = manifest_mod.build(snap=snap, resp=resp, config_digest=config_digest,
                           commits=commits, items=m_items, operations=ops, allowances=list(allow_protected))
    mdir = git_safe.private_dir(git_safe.state_dir() / "manifests" / run_id)
    mj, mm = mdir / f"{m['digest']}.json", mdir / f"{m['digest']}.md"
    mj.write_text(json.dumps(m, indent=2, sort_keys=True))
    mm.write_text(manifest_mod.render_md(m))
    return {"status": "manifest_ready", "digest": m["digest"], "manifest_json": str(mj), "manifest_md": str(mm),
            "manifest": m, "snap": snap, "resp": resp, "import_repo": imp, "entry": entry}


# ------------------------------------------------------------- P5 .. P9

def _publisher_ok(cfg, runner) -> bool:
    return gh.api("user", runner).get("id") == cfg["publisher_id"]


def _live_items(repo, pr, cfg, runner, hist):
    fb = snap_mod.feedback(repo, pr, runner)
    status, recs = ledger_read.records(repo, pr, cfg["publisher_id"], runner)
    return status, snap_mod.normalise(fb, cfg, recs, hist)


def publish(response_path, snapshot_dir, allow_protected, confirm, runner=gh.default_runner, git_ops=None) -> dict:
    git_ops = git_ops or GitOps()
    ctx = prepare(Path(response_path), Path(snapshot_dir), list(allow_protected or []), runner, git_ops)
    public = {k: v for k, v in ctx.items() if k not in ("manifest", "snap", "resp", "import_repo", "entry")}
    if ctx["status"] != "manifest_ready":
        return public
    if confirm is None:
        return public
    if confirm != ctx["digest"]:
        return {"status": "confirmation_mismatch", "digest": ctx["digest"],
                "note": "the manifest changed; review the new manifest and confirm its digest"}
    snap = ctx["snap"]
    repo, pr = snap["repo"], snap["pr"]
    attempt = journal.lock(repo, pr)
    if attempt is None:
        return {"status": "locked", "lock": journal.read_lock(repo, pr)}
    try:
        res = _locked(ctx, runner, git_ops)
    except Exception:
        try:
            if not journal.open_intents(journal.read(repo, pr)):
                journal.release(repo, pr, attempt)
        except journal.JournalCorrupt:
            pass
        raise
    if not res.pop("keep_lock", False):
        journal.release(repo, pr, attempt)
    return res


def _locked(ctx, runner, git_ops) -> dict:
    snap, resp, m, digest = ctx["snap"], ctx["resp"], ctx["manifest"], ctx["digest"]
    repo, pr, run_id = snap["repo"], snap["pr"], snap["run_id"]
    try:
        recs = journal.read(repo, pr)
    except journal.JournalCorrupt as exc:
        return {"status": "needs_reconciliation", "error": f"journal: {exc}"}
    run = journal.run_state(recs, run_id)
    if run["closed"] == "run_complete" and run["manifest_digest"] == digest:
        return {"status": "already_published"}
    if run["closed"] in ("run_abandoned", "run_failed", "run_complete"):
        return {"status": "run_closed", "closed": run["closed"]}
    if run["manifest_digest"] and run["manifest_digest"] != digest:
        return {"status": "refused", "errors": ["this run was started with a different manifest; "
                                                "resume needs the original approved manifest"]}
    if journal.open_intents(recs):
        return {"status": "needs_reconciliation", "error": "unresolved intents; run reconcile / recover"}

    # Live revalidation under the lock (S19).
    try:
        entry = rconfig.entry(repo)
    except rconfig.NotAllowed as exc:
        return {"status": "not_allowed", "errors": [str(exc)]}
    cfg = entry["respond"]
    if rconfig.digest(entry) != m["config_digest"]:
        return {"status": "refused", "errors": ["allowlist entry changed: build a new manifest"]}
    if not _publisher_ok(cfg, runner):
        return {"status": "publisher_mismatch"}
    ident = snap_mod.identity(repo, pr, runner)
    if ident["state"] != "open":
        return {"status": "pr_closed"}
    if ident["head_repo"].lower() != repo.lower() or ident["branch"] != m["branch"] or \
            ident["author_id"] != snap["author_id"] or ident["author_id"] not in cfg["authors"]:
        return {"status": "refused", "errors": ["head repo, head branch or author changed"]}
    if ident["base_sha"] != snap["base_sha"] or ident["merge_base_sha"] != snap["merge_base_sha"]:
        return {"status": "stale_snapshot", "reason": "base or merge base moved"}

    base, fix = resp["base_head_sha"], resp["fix_head_sha"]
    ready = resp["status"] == "ready"
    push_st = run["ops"].get("push")
    any_completed = any(st == "completed" for st in run["ops"].values())
    # Route (B09, B13, I01): live head x journal for this run.
    route = None
    if ready:
        if ident["head_sha"] == base and push_st != "completed":
            route = "initial"          # also after rejected_retryable / aborted_precheck
        elif ident["head_sha"] == fix and push_st == "completed":
            route = "resume"
    elif ident["head_sha"] == base:
        route = "resume" if any_completed else "initial"
    if route is None:
        return {"status": "stale_snapshot", "reason": "PR head is neither the expected base nor fix head"}

    hist = journal.history(recs)
    led, live = _live_items(repo, pr, cfg, runner, hist)
    if led != "ok":
        return {"status": "needs_reconciliation", "error": "pr-security-review ledger is inconsistent"}
    stopped: List[dict] = []
    new_feedback: List[str] = []
    if route == "initial":
        if snap_mod.feedback_digest(live) != snap["feedback_digest"]:
            return {"status": "needs_retriage", "reason": "feedback changed since collect (new, edited, deleted "
                                                          "comments or review counts)"}
    else:
        _, all_live = _live_items(repo, pr, cfg, runner, {})
        live_by_id = {i["item_id"]: i for i in all_live["items"]}
        snap_items = {i["item_id"]: i for i in snap["items"]}
        new_feedback = sorted(i["item_id"] for i in live["items"] if i["item_id"] not in snap_items)
        for op in m["operations"]:
            if op["kind"] == "push" or run["ops"].get(op["op_id"]) == "completed":
                continue
            for iid in op["item_ids"]:
                li = live_by_id.get(iid)
                if li is None or li["body_sha256"] != snap_items[iid]["body_sha256"]:
                    stopped.append({"op_id": op["op_id"], "item_id": iid,
                                    "why": "deleted" if li is None else "edited"})
                    break

    def intent(op):
        rec = {"kind": "intent", "run_id": run_id, "op_id": op["op_id"], "manifest_digest": digest,
               "op": {k: v for k, v in op.items() if k not in ("items", "body")}, "items": op["items"]}
        journal.append(repo, pr, rec)

    def result(op, status, **kw):
        journal.append(repo, pr, {"kind": "result", "run_id": run_id, "op_id": op["op_id"],
                                  "manifest_digest": digest, "status": status, **kw})

    def close(kind, **kw):
        journal.append(repo, pr, {"kind": kind, "run_id": run_id, "op_id": None, "manifest_digest": digest, **kw})

    # P7 push
    if ready and route == "initial":
        op = m["operations"][0]
        intent(op)
        try:
            remote = git_ops.remote_head(repo, snap["branch"])
        except git_safe.GitError as exc:
            result(op, "aborted_precheck", detail=str(exc)[:200])
            return {"status": "remote_unreadable"}
        if remote != base:
            result(op, "aborted_precheck", detail=f"remote head {remote}")
            close("run_failed", reason="remote moved before push")
            return {"status": "stale_snapshot", "reason": "remote branch moved before the push"}
        outcome, detail = git_ops.push(ctx["import_repo"], repo, fix, snap["branch"], base)
        if outcome == "ok":
            result(op, "completed")
        elif outcome == "rejected":
            result(op, "rejected", detail=detail)
            close("run_failed", reason="push rejected")
            return {"status": "push_rejected", "detail": detail}
        else:
            try:
                landed = git_ops.remote_head(repo, snap["branch"]) == fix
            except git_safe.GitError:
                landed = False
            if not landed:
                return {"status": "needs_reconciliation", "keep_lock": True,
                        "error": "push outcome unknown; run reconcile, then recover"}
            result(op, "completed", detail="confirmed by ls-remote after ambiguous push")

    # P8 operations
    ident2 = snap_mod.identity(repo, pr, runner)
    expected = fix if ready else base
    if ident2["head_sha"] != expected or ident2["state"] != "open":
        return {"status": "needs_reconciliation", "error": "PR head or state changed; no replies posted"}
    stopped_ops = {s["op_id"] for s in stopped}
    statuses = journal.run_state(journal.read(repo, pr), run_id)["ops"]
    for op in m["operations"]:
        if op["kind"] == "push" or statuses.get(op["op_id"]) == "completed" or op["op_id"] in stopped_ops:
            continue
        intent(op)
        try:
            created = gh.api(op["endpoint"], runner, method="POST", body={"body": op["body"]})
        except gh.AmbiguousError:
            return {"status": "needs_reconciliation", "keep_lock": True,
                    "error": f"{op['op_id']}: outcome unknown; not retried"}
        except gh.GhError as exc:
            if exc.status in (403, 429) and RATE_LIMIT_RE.search(exc.message):
                result(op, "rejected_retryable", detail=f"HTTP {exc.status} rate limit")
                return {"status": "rate_limited", "op_id": op["op_id"]}
            result(op, "rejected", detail=f"HTTP {exc.status}")
            close("run_failed", reason=f"{op['op_id']} rejected")
            return {"status": "failed", "op_id": op["op_id"], "error": f"HTTP {exc.status}"}
        result(op, "completed", created_id=(created or {}).get("id"))
    if stopped:
        return {"status": "partial", "stopped": stopped, "new_feedback": new_feedback}
    close("run_complete")
    out = {"status": "completed", "operations": len(m["operations"])}
    if new_feedback:
        out["new_feedback"] = new_feedback
    return out


# --------------------------------------------------------- reconcile / recover

def _find_comment(op: dict, repo: str, pr: int, publisher_id: int, runner) -> Optional[int]:
    if op["kind"] == "thread_reply":
        cands = [c for c in gh.paged(f"repos/{repo}/pulls/{pr}/comments", runner)
                 if c.get("in_reply_to_id") == op["target_id"]]
    else:
        cands = gh.paged(f"repos/{repo}/issues/{pr}/comments", runner)
    for c in cands:
        if (c.get("user") or {}).get("id") == publisher_id and \
                hashlib.sha256((c.get("body") or "").encode()).hexdigest() == op["body_sha256"]:
            return c["id"]
    return None


def _push_view(op, repo, git_ops) -> str:
    try:
        rh = git_ops.remote_head(repo, op["refspec"].split(":refs/heads/", 1)[1])
    except git_safe.GitError:
        return "unreadable"
    if rh == op["new"]:
        return "branch at fix head"
    if rh == op["expected_old"]:
        return "branch at base head"
    return f"branch elsewhere ({rh})"


def reconcile(repo: str, pr: int, runner=gh.default_runner, git_ops=None) -> dict:
    """Read-only."""
    git_ops = git_ops or GitOps()
    try:
        recs = journal.read(repo, pr)
    except journal.JournalCorrupt as exc:
        return {"status": "journal_corrupt", "error": str(exc), "lock": journal.read_lock(repo, pr)}
    pid = rconfig.entry(repo)["respond"]["publisher_id"]
    out = []
    for it in journal.open_intents(recs):
        op = it["op"]
        if op["kind"] == "push":
            view = _push_view(op, repo, git_ops)
        else:
            cid = _find_comment(op, repo, pr, pid, runner)
            view = f"comment {cid} present" if cid else "absent"
        out.append({"run_id": it["run_id"], "op_id": op["op_id"], "kind": op["kind"], "github": view})
    return {"status": "ok", "lock": journal.read_lock(repo, pr), "open_intents": journal.open_intents(recs),
            "operations": out}


def _pid_running(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True


def recover(repo: str, pr: int, run_id: str, confirm_stopped: str, runner=gh.default_runner, git_ops=None,
            abandon_ack: Optional[str] = None, retry_push: bool = False, abandon_run: bool = False,
            now: Optional[float] = None) -> dict:
    git_ops = git_ops or GitOps()
    if not confirm_stopped or not confirm_stopped.strip():
        return {"status": "refused", "reason": "--confirm-stopped is required"}
    if abandon_ack is not None and abandon_ack != ABANDON_ACK:
        return {"status": "refused", "reason": f"--abandon-unresolved must be exactly: {ABANDON_ACK}"}
    if retry_push and abandon_run:
        return {"status": "refused", "reason": "choose one of --retry-push and --abandon-run"}
    lk = journal.read_lock(repo, pr)
    if lk:
        age = ((now or time.time()) - int(lk.get("created_at", 0))) / 60
        if age < RECOVER_WAIT_MINUTES:
            return {"status": "refused", "reason": f"lock is {age:.0f} min old; wait {RECOVER_WAIT_MINUTES} min"}
        if lk.get("host") == socket.gethostname() and _pid_running(lk.get("pid")):
            return {"status": "refused", "reason": f"lock owner pid {lk.get('pid')} is still running"}
    recs = journal.read(repo, pr)
    pid = rconfig.entry(repo)["respond"]["publisher_id"]
    actions, unresolved = [], []
    closes_run = False

    def note(it, status, **kw):
        journal.append(repo, pr, {"kind": "recovered", "run_id": run_id, "op_id": it["op_id"],
                                  "manifest_digest": it.get("manifest_digest"), "status": status, **kw})
        actions.append(f"{it['op_id']}: {status}")

    for it in [i for i in journal.open_intents(recs) if i["run_id"] == run_id]:
        op = it["op"]
        if op["kind"] == "push":
            view = _push_view(op, repo, git_ops)
            if view == "branch at fix head":
                note(it, "completed")
            elif view == "branch at base head":
                if retry_push:
                    note(it, "rejected_retryable")
                elif abandon_run:
                    note(it, "abandoned")
                    closes_run = True
                else:
                    unresolved.append({"op_id": op["op_id"], "github": view,
                                       "next": "the push did not land: --retry-push or --abandon-run"})
            elif view == "unreadable":
                unresolved.append({"op_id": op["op_id"], "github": view})
            else:
                note(it, "abandoned", detail=view)
                closes_run = True
        else:
            cid = _find_comment(op, repo, pr, pid, runner)
            if cid:
                note(it, "completed", created_id=cid)
            elif abandon_ack == ABANDON_ACK:
                note(it, "abandoned")
            else:
                unresolved.append({"op_id": op["op_id"], "github": "absent",
                                   "next": "re-run later, or --abandon-unresolved to accept duplicate risk"})
    if (closes_run or abandon_run) and not unresolved:
        journal.append(repo, pr, {"kind": "run_abandoned", "run_id": run_id, "op_id": None,
                                  "manifest_digest": None})
        actions.append("run abandoned")
    if lk and not journal.open_intents(journal.read(repo, pr)):
        actions.append(f"lock release: {journal.release(repo, pr, lk.get('attempt_id'))}")
    return {"status": "unresolved" if unresolved else "recovered", "actions": actions, "unresolved": unresolved}


# ---------------------------------------------------------------------- CLI

def main(argv=None, runner=gh.default_runner) -> int:
    ap = argparse.ArgumentParser(prog="respond_publish.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("publish")
    p.add_argument("response", type=Path)
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--allow-protected", action="append", default=[])
    p.add_argument("--confirm-manifest", default=None)
    r = sub.add_parser("reconcile")
    r.add_argument("repo")
    r.add_argument("pr", type=int)
    q = sub.add_parser("recover")
    q.add_argument("repo")
    q.add_argument("pr", type=int)
    q.add_argument("--run-id", required=True)
    q.add_argument("--confirm-stopped", required=True)
    q.add_argument("--abandon-unresolved", default=None, help=f"exact text: {ABANDON_ACK!r}")
    g = q.add_mutually_exclusive_group()
    g.add_argument("--retry-push", action="store_true")
    g.add_argument("--abandon-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "publish":
        res = publish(a.response, a.snapshot, a.allow_protected, a.confirm_manifest, runner)
        if res.get("status") == "manifest_ready":
            print(f"Manifest: {res['manifest_md']}\nReview it, then re-run with --confirm-manifest {res['digest']}",
                  file=sys.stderr)
    elif a.cmd == "reconcile":
        res = reconcile(a.repo, a.pr, runner)
    else:
        res = recover(a.repo, a.pr, a.run_id, a.confirm_stopped, runner, abandon_ack=a.abandon_unresolved,
                      retry_push=a.retry_push, abandon_run=a.abandon_run)
    print(json.dumps(res, indent=2, default=str))
    st = res.get("status", "")
    ok = {"completed", "manifest_ready", "already_published", "nothing_to_publish", "recovered", "ok"}
    return 0 if st in ok else 5 if st in ("needs_reconciliation", "unresolved", "partial") else 3


if __name__ == "__main__":
    sys.exit(main())
