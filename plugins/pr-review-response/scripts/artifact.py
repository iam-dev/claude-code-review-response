"""response.json contract: schema, invariant, effective-verdict and
terminal-state matrices (B11, S18, S20). Enforced in zone B by `finalize`
and again, on a private copy, by the publisher. `validate` returns a list of
errors; empty means valid.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import List, Optional

VERSION = 1
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_FREE_TEXT = 1000
MAX_TEST_NAME = 200
MAX_EVIDENCE = 10
SHA_RE = re.compile(r"[0-9a-f]{40}")
EVIDENCE_RE = re.compile(r"[^\s:]+:\d+")

KEYS = {"version", "run_id", "snapshot_digest", "status", "origin", "base_head_sha", "fix_head_sha",
        "bundle", "claims", "guard", "items", "approval", "digest"}
ITEM_KEYS = {"item_id", "verdict", "result", "commit", "fields"}
FIELD_KEYS = {"reason", "question", "plan", "test_name", "evidence"}
VERDICTS = {"accept", "push_back", "clarify", "already_addressed", "escalate"}
RESULTS = {"fixed", "fix_failed", "deferred", "escalated", "skipped", "pushed_back",
           "clarification_asked", "already_addressed"}
PERMITTED = {
    "accept": {"fixed", "fix_failed", "deferred", "escalated", "skipped"},
    "push_back": {"pushed_back", "escalated", "skipped"},
    "clarify": {"clarification_asked", "skipped"},
    "already_addressed": {"already_addressed", "skipped"},
    "escalate": {"escalated", "skipped"},
}
REPLY_RESULTS = {"fixed", "fix_failed", "pushed_back", "clarification_asked", "already_addressed", "escalated"}
NO_REPLY_RESULTS = {"deferred", "skipped"}
ORIGINS = {"ready": {"fixes"},
           "replies_only": {"clarification", "cap", "baseline_failure", "pushback_only"},
           "nothing_to_publish": {"none"}}
REQUIRED_FIELDS = {"fixed": ("plan", "test_name"), "pushed_back": ("reason",),
                   "clarification_asked": ("question",), "escalated": ("reason",)}
NEEDS_EVIDENCE = {"pushed_back", "already_addressed"}


def canon(d) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def compute_digest(resp: dict) -> str:
    return hashlib.sha256(canon({k: v for k, v in resp.items() if k != "digest"})).hexdigest()


def effective_verdict(item: dict, approval: dict) -> str:
    """Triage verdict, changed only by the owner's G1 choices."""
    if item["item_id"] in approval.get("skipped", []):
        return "skip"
    if item["verdict"] == "push_back" and item["item_id"] in approval.get("accepted", []):
        return "accept"
    return item["verdict"]


def publishes_nothing(resp: dict) -> bool:
    return resp.get("status") == "nothing_to_publish"


def _fields(errs: List[str], iid: str, result: str, f) -> None:
    if not isinstance(f, dict) or set(f) != FIELD_KEYS:
        errs.append(f"{iid}: fields must have exactly {sorted(FIELD_KEYS)}")
        return
    for k in ("reason", "question", "plan"):
        v = f[k]
        if v is not None and not isinstance(v, str):
            errs.append(f"{iid}: {k} must be a string")
        elif isinstance(v, str) and len(v) > MAX_FREE_TEXT:
            errs.append(f"{iid}: {k} is {len(v)} chars, over {MAX_FREE_TEXT} (refused, never truncated)")
    tn = f["test_name"]
    if tn is not None and (not isinstance(tn, str) or len(tn) > MAX_TEST_NAME):
        errs.append(f"{iid}: test_name must be a string of at most {MAX_TEST_NAME} chars")
    ev = f["evidence"]
    if not isinstance(ev, list) or len(ev) > MAX_EVIDENCE or \
            not all(isinstance(e, str) and EVIDENCE_RE.fullmatch(e) for e in ev):
        errs.append(f"{iid}: evidence must be a list of at most {MAX_EVIDENCE} 'path:line' strings")
    for k in REQUIRED_FIELDS.get(result, ()):
        if not (isinstance(f.get(k), str) and f[k].strip()):
            errs.append(f"{iid}: result {result} needs {k}")
    if result in NEEDS_EVIDENCE and not ev:
        errs.append(f"{iid}: result {result} needs evidence")


def validate(resp: dict, snap: dict, commits: Optional[List[dict]] = None) -> List[str]:
    """`commits` = [{sha, item_id}] read from the real bundle (trailers), when available."""
    errs: List[str] = []
    if not isinstance(resp, dict) or set(resp) != KEYS:
        return [f"response keys must be exactly {sorted(KEYS)}"]
    if len(canon(resp)) > MAX_RESPONSE_BYTES:
        errs.append("response over 1 MB")
    if resp["digest"] != compute_digest(resp):
        errs.append("digest mismatch")
    if resp["version"] != VERSION:
        errs.append("unsupported version")
    if resp["snapshot_digest"] != snap["digest"] or resp["run_id"] != snap["run_id"]:
        errs.append("snapshot_digest/run_id do not match the snapshot")
    if resp["base_head_sha"] != snap["head_sha"]:
        errs.append("base_head_sha is not the snapshot head")
    status, origin = resp["status"], resp["origin"]
    if status not in ORIGINS or origin not in ORIGINS[status]:
        return errs + [f"bad status/origin {status!r}/{origin!r}"]

    triageable = [it["item_id"] for it in snap["items"]]
    non_actionable = {n["id"] for n in snap["non_actionable"]}
    items = resp["items"]
    if not isinstance(items, list) or not all(isinstance(i, dict) and set(i) == ITEM_KEYS for i in items):
        return errs + [f"each item must have exactly {sorted(ITEM_KEYS)}"]
    ids = [i["item_id"] for i in items]
    for iid in sorted(set(ids)):
        if ids.count(iid) > 1:
            errs.append(f"{iid} appears more than once")
        if iid in non_actionable:
            errs.append(f"{iid} is non-actionable and must not appear")
        elif iid not in triageable:
            errs.append(f"{iid} is not a snapshot item")
    for iid in triageable:
        if iid not in ids:
            errs.append(f"{iid} is missing from the response")

    appr = resp["approval"]
    if not isinstance(appr, dict) or set(appr) != {"accepted", "skipped"}:
        return errs + ["approval must have exactly accepted, skipped"]
    acc, skp = appr["accepted"], appr["skipped"]
    for name, lst in (("accepted", acc), ("skipped", skp)):
        if not isinstance(lst, list) or len(set(lst)) != len(lst):
            errs.append(f"approval.{name} must be unique")
        for iid in lst if isinstance(lst, list) else []:
            if iid not in triageable:
                errs.append(f"approval.{name} names {iid}, not a triaged item")
    if isinstance(acc, list) and isinstance(skp, list) and set(acc) & set(skp):
        errs.append("approval.accepted and approval.skipped must be disjoint")

    by_id = {i["item_id"]: i for i in items}
    for iid, it in by_id.items():
        if it["verdict"] not in VERDICTS or it["result"] not in RESULTS:
            errs.append(f"{iid}: bad verdict or result")
            continue
        if iid in acc and it["verdict"] not in ("push_back", "accept"):
            errs.append(f"{iid}: owner accept overrides only push_back (verdict {it['verdict']})")
        eff = effective_verdict(it, appr)
        if eff == "skip":
            if it["result"] != "skipped":
                errs.append(f"{iid}: skipped by the owner but result is {it['result']}")
        else:
            if it["result"] == "skipped":
                errs.append(f"{iid}: result skipped but not in approval.skipped")
            elif it["result"] not in PERMITTED[eff]:
                errs.append(f"{iid}: effective verdict {it['verdict'] if eff == it['verdict'] else eff} "
                            f"does not permit result {it['result']}")
        if it["result"] == "fixed":
            if not (isinstance(it["commit"], str) and SHA_RE.fullmatch(it["commit"])):
                errs.append(f"{iid}: fixed needs a commit")
        elif it["commit"] is not None:
            errs.append(f"{iid}: result {it['result']} must not carry a commit")
        _fields(errs, iid, it["result"], it["fields"])

    results = [i["result"] for i in items]
    fixed = [i for i in items if i["result"] == "fixed"]
    eff_accept = [i for i in items if effective_verdict(i, appr) == "accept"]
    if fixed and "clarification_asked" in results:
        errs.append("a clarification is pending: no fixed result may be published")
    if fixed and snap.get("cap_reached"):
        errs.append("cap reached: no fixed result may be published")

    if status == "ready":
        b = resp["bundle"]
        if not fixed:
            errs.append("ready needs at least one fixed item")
        if not isinstance(b, dict) or set(b) != {"sha256", "prerequisite", "tip", "commits"}:
            errs.append("ready needs a bundle {sha256, prerequisite, tip, commits}")
        else:
            if b["prerequisite"] != snap["head_sha"] or b["tip"] != resp["fix_head_sha"]:
                errs.append("bundle prerequisite/tip do not match base and fix head")
            if b["commits"] != len(fixed):
                errs.append("bundle commit count differs from fixed items")
    else:
        if resp["bundle"] is not None or resp["fix_head_sha"] is not None:
            errs.append(f"{status} must have bundle = null and fix_head_sha = null")
        if fixed:
            errs.append(f"{status} must not contain fixed results")
    if status == "replies_only":
        if not any(r in REPLY_RESULTS for r in results):
            errs.append("no replies: status must be nothing_to_publish")
        if origin == "clarification":
            if "clarification_asked" not in results:
                errs.append("clarification origin needs a clarification_asked item")
            for i in eff_accept:
                if i["result"] not in ("deferred",):
                    errs.append(f"{i['item_id']}: under clarification an accepted item is deferred")
        elif origin in ("cap", "baseline_failure"):
            if origin == "cap" and not snap.get("cap_reached"):
                errs.append("cap origin but the snapshot cap is not reached")
            for i in eff_accept:
                if i["result"] != "escalated":
                    errs.append(f"{i['item_id']}: under {origin} an accepted item is escalated")
        elif origin == "pushback_only":
            if "deferred" in results or "clarification_asked" in results:
                errs.append("pushback_only allows no deferred or clarification results")
    if status == "nothing_to_publish" and any(r not in NO_REPLY_RESULTS for r in results):
        errs.append("nothing_to_publish allows only skipped/deferred results")

    if commits is not None:
        fixed_ids = {i["item_id"]: i for i in fixed}
        seen = {}
        for c in commits:
            if c.get("item_id") not in fixed_ids:
                errs.append(f"commit {c.get('sha', '')[:12]} names {c.get('item_id')}, not a fixed item")
            seen.setdefault(c.get("item_id"), []).append(c.get("sha"))
        for iid, it in fixed_ids.items():
            shas = seen.get(iid, [])
            if len(shas) != 1:
                errs.append(f"{iid}: needs exactly one exported commit, found {len(shas)}")
            elif shas[0] != it["commit"]:
                errs.append(f"{iid}: commit does not match the exported commit")
    return errs
