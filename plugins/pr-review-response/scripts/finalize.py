"""Zone B finalize: turn triage, owner choices (G1), fix results and verifier
output into response.json + fixes.bundle, or refuse.

For a `ready` result: final test run at the tip (non-zero → refused), the
per-commit guard, both verifier passes (per item, and once at the tip for
all fixed items: S16), bundle export, and artifact.validate against the real
exported commits. Everything here is a claim to the publisher, which
re-checks what it can.

Inputs in WORK/out/: triage-checked.json, approval.json, results.json,
verify.json, baseline.json. Outputs: out/response.json, out/fixes.bundle.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Dict, List

import artifact
import git_safe
import guard
import snapshot as snap_mod

CAP_REASON = "review limit reached"
BASELINE_REASON = "the test suite fails at the PR head before any change"
MAX_EVIDENCE = 10


def _load(p: Path, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def _load_snapshot(work: Path) -> dict:
    s = json.loads((work / "snapshot.json").read_text())
    body = {k: v for k, v in s.items() if k != "digest"}
    if s.get("digest") != snap_mod.sha256(snap_mod.canon(body)):
        raise ValueError("snapshot digest mismatch")
    return s


def _fields(row: dict, **over) -> dict:
    f = {"reason": row.get("reason"), "question": row.get("question"), "plan": row.get("plan"),
         "test_name": row.get("test_name"), "evidence": list(row.get("evidence") or [])[:MAX_EVIDENCE]}
    f.update(over)
    return f


def _verifier_errors(verify: dict, fixed: List[dict]) -> List[str]:
    errs = []
    per = {v.get("item_id"): v for v in verify.get("per_item") or []}
    tip = {v.get("item_id"): v for v in verify.get("tip") or []}
    for it in fixed:
        iid = it["item_id"]
        v = per.get(iid)
        if v is None or v.get("commit") != it["commit"]:
            errs.append(f"{iid}: no verifier result for commit {it['commit'][:12]}")
        else:
            if v.get("addresses_item") is not True:
                errs.append(f"{iid}: verifier: the commit does not address the item")
            if v.get("unrelated_paths"):
                errs.append(f"{iid}: verifier: unrelated paths {v['unrelated_paths']}")
            for k in ("weakens_security", "weakens_tests", "adds_dependency"):
                if v.get(k) is not False:
                    errs.append(f"{iid}: verifier: {k}")
        t = tip.get(iid)
        if t is None or t.get("still_addressed") is not True:
            errs.append(f"{iid}: verifier at the final tip: no longer addressed")
    return errs


def _commits(repo: Path, base: str, tip: str) -> List[dict]:
    out = []
    for sha in filter(None, git_safe.run(["rev-list", "--reverse", f"{base}..{tip}"], cwd=repo).split("\n")):
        msg = git_safe.run(["log", "-1", "--format=%B", sha], cwd=repo)
        ids = guard.TRAILER_RE.findall(msg)
        out.append({"sha": sha, "item_id": ids[0] if len(ids) == 1 else None})
    return out


def finalize(work: Path, fixes_repo: Path, run_tests: Callable[[Path, str], dict]) -> dict:
    s = _load_snapshot(work)
    checked = _load(work / "out/triage-checked.json")
    if checked is None or checked.get("errors"):
        return {"status": "refused", "errors": ["triage has errors or was not checked"]}
    approval = _load(work / "out/approval.json", {"accepted": [], "skipped": []})
    results: Dict[str, dict] = _load(work / "out/results.json", {})
    verify = _load(work / "out/verify.json", {"per_item": [], "tip": []})
    baseline = _load(work / "out/baseline.json", {"exit": 0})
    baseline_failed = baseline.get("exit") != 0
    state = checked["state"]
    rows = {r["item_id"]: r for r in checked["rows"]}
    head = s["head_sha"]
    tip = git_safe.run(["rev-parse", "HEAD"], cwd=fixes_repo).strip()

    items = []
    for it in s["items"]:
        iid = it["item_id"]
        row = rows[iid]
        eff = artifact.effective_verdict({"item_id": iid, "verdict": row["verdict"]}, approval)
        commit = None
        f = _fields(row)
        if eff == "skip":
            result = "skipped"
        elif eff == "accept":
            if state == "cap":
                result, f = "escalated", _fields(row, reason=CAP_REASON)
            elif baseline_failed:
                result, f = "escalated", _fields(row, reason=BASELINE_REASON)
            elif state == "clarification":
                result = "deferred"
            else:
                res = results.get(iid) or {}
                result = res.get("result") if res.get("result") in ("fixed", "fix_failed") else "deferred"
                commit = res.get("commit") if result == "fixed" else None
        else:
            result = {"push_back": "pushed_back", "clarify": "clarification_asked",
                      "already_addressed": "already_addressed", "escalate": "escalated"}[eff]
            if result == "escalated" and not (f["reason"] or "").strip():
                f["reason"] = "needs the owner"
        items.append({"item_id": iid, "verdict": row["verdict"], "result": result, "commit": commit, "fields": f})

    fixed = [i for i in items if i["result"] == "fixed"]
    results_set = {i["result"] for i in items}
    errors: List[str] = []
    claims = {"tests": [], "verification": verify}
    g = {"status": "ok", "protected": [], "errors": []}
    bundle = None
    if fixed:
        status, origin = "ready", "fixes"
        final = run_tests(fixes_repo, tip)
        claims["tests"].append(final)
        if final.get("sha") != tip or final.get("exit") != 0 or final.get("timed_out") or \
                not final.get("tree_clean_after"):
            errors.append("final test run at the tip failed")
        g = guard.check_commits(fixes_repo, head, tip, [i["item_id"] for i in fixed], s["limits"])
        errors += g["errors"]
        errors += _verifier_errors(verify, fixed)
    else:
        if tip != head:
            errors.append("the fixes branch has commits but no item is fixed")
        if not results_set & artifact.REPLY_RESULTS:
            status, origin = "nothing_to_publish", "none"
        elif state == "cap":
            status, origin = "replies_only", "cap"
        elif "clarification_asked" in results_set:
            status, origin = "replies_only", "clarification"
        elif baseline_failed and any(artifact.effective_verdict(i, approval) == "accept" for i in items):
            status, origin = "replies_only", "baseline_failure"
        else:
            status, origin = "replies_only", "pushback_only"
    if errors:
        return {"status": "refused", "errors": errors, "guard": g}

    commits = None
    out_bundle = work / "out/fixes.bundle"
    if status == "ready":
        if out_bundle.exists():
            out_bundle.unlink()
        bundle = git_safe.export_bundle(fixes_repo, head, tip, out_bundle, run_id=s["run_id"])
        commits = _commits(fixes_repo, head, tip)
    resp = {"version": artifact.VERSION, "run_id": s["run_id"], "snapshot_digest": s["digest"],
            "status": status, "origin": origin, "base_head_sha": head,
            "fix_head_sha": tip if status == "ready" else None, "bundle": bundle, "claims": claims,
            "guard": g, "items": items,
            "approval": {"accepted": list(approval.get("accepted", [])), "skipped": list(approval.get("skipped", []))}}
    resp["digest"] = artifact.compute_digest(resp)
    errs = artifact.validate(resp, s, commits=commits)
    if errs:
        if out_bundle.exists():
            out_bundle.unlink()
        return {"status": "refused", "errors": errs, "guard": g}
    tmp = work / "out/.response.json.tmp"
    tmp.write_text(json.dumps(resp, indent=2, sort_keys=True))
    os.replace(tmp, work / "out/response.json")
    return {"status": status, "origin": origin, "guard": g, "items": len(items), "fixed": len(fixed)}
