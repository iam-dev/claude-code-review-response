"""Zone A: provenance-checked feedback snapshot (GET only).

`take` reads the PR identity, then all feedback, then the identity again; a
change in between retries once, then reports `stale_snapshot`.
"""
from __future__ import annotations

import hashlib
import json
from typing import Dict, List, Optional, Tuple

import gh
import items as items_mod
import ledger_read
import provenance as prov

VERSION = 1
MAX_BODY = 64 * 1024
MAX_ITEMS = 100


def canon(d) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def identity(repo: str, pr: int, runner) -> dict:
    p = gh.api(f"repos/{repo}/pulls/{pr}", runner)
    head, base = p["head"]["sha"], p["base"]["sha"]
    cmp = gh.api(f"repos/{repo}/compare/{base}...{head}", runner)
    return {"state": p["state"], "head_sha": head, "base_sha": base,
            "merge_base_sha": cmp["merge_base_commit"]["sha"], "branch": p["head"]["ref"],
            "head_repo": ((p["head"].get("repo") or {}).get("full_name") or ""),
            "author_id": (p.get("user") or {}).get("id")}


def scope_status(repo: str, ident: dict, cfg: dict) -> Optional[str]:
    if ident["state"] != "open":
        return "pr_closed"
    if ident["head_repo"].lower() != repo.lower():
        return "fork_not_allowed"
    if ident["author_id"] not in cfg["authors"]:
        return "author_not_allowed"
    return None


def feedback(repo: str, pr: int, runner) -> dict:
    return {"reviews": gh.paged(f"repos/{repo}/pulls/{pr}/reviews", runner),
            "comments": gh.paged(f"repos/{repo}/pulls/{pr}/comments", runner),
            "issue_comments": gh.paged(f"repos/{repo}/issues/{pr}/comments", runner)}


def is_review_round(rv: dict, root_comments: int) -> bool:
    """A submitted review round: it has a non-empty body or at least one root
    (non-reply) inline comment. GitHub wraps every inline *reply* in its own
    review object with an empty body and no root comments; those containers
    are conversation, not rounds, and never count toward the cap. Clean
    rounds (body only) count. pr-security-review rounds come from validated
    ledger records instead."""
    return bool((rv.get("body") or "").strip()) or root_comments > 0


def _uid(o):
    return (o.get("user") or {}).get("id")


def normalise(fb: dict, cfg: dict, sec_records: List[dict], hist: dict) -> dict:
    """Items, non-actionable entries and review counts from raw feedback."""
    pid = cfg["publisher_id"]
    review_body_policy = {r["agent"]: r["review_body"] for r in cfg["reviewers"]}
    recs = {r["review_id"]: r for r in sec_records}
    reviews = {rv["id"]: rv for rv in fb["reviews"] if rv.get("state") != "PENDING"}
    rclass = {rid: prov.review_class(rv, cfg, recs) for rid, rv in reviews.items()}
    roots_by_review: Dict[int, int] = {}
    for c in fb["comments"]:
        if c.get("in_reply_to_id") is None and c.get("pull_request_review_id") is not None:
            roots_by_review[c["pull_request_review_id"]] = roots_by_review.get(c["pull_request_review_id"], 0) + 1

    # Review counts per agent (cap). Security reviews come from ledger records;
    # a review that is only the container of a reply does not count.
    counted: Dict[str, List[dict]] = {}
    for rid, rv in sorted(reviews.items(), key=lambda kv: (kv[1].get("submitted_at") or "", kv[0])):
        cls = rclass[rid]
        if cls in prov.NON_ACTIONABLE or cls in ("owner", prov.SECURITY_AGENT):
            continue
        if is_review_round(rv, roots_by_review.get(rid, 0)):
            counted.setdefault(cls, []).append(rv)
    cap = {agent: len(rvs) for agent, rvs in counted.items()}
    if sec_records:
        cap[prov.SECURITY_AGENT] = len(sec_records)
    review_k = {rv["id"]: n for rvs in counted.values() for n, rv in enumerate(rvs, 1)}
    review_k.update({r["review_id"]: r["k"] for r in sec_records})

    out: List[dict] = []
    non: List[dict] = []

    def add(item_id, kind, agent, author_id, body, **kw):
        if agent in prov.NON_ACTIONABLE:
            non.append({"id": item_id, "author_id": author_id, "class": agent})
            return
        if agent == "history":
            return
        if len((body or "").encode()) > MAX_BODY:
            non.append({"id": item_id, "author_id": author_id, "class": "too_large"})
            return
        it = {"item_id": item_id, "kind": kind, "agent": agent, "author_id": author_id,
              "review_id": kw.get("review_id"), "review_k": review_k.get(kw.get("review_id")),
              "in_reply_to_id": kw.get("in_reply_to_id"), "thread_root_id": kw.get("thread_root_id"),
              "path": kw.get("path"), "line": kw.get("line"), "original_line": kw.get("original_line"),
              "outdated": bool(kw.get("outdated")), "commit_id": kw.get("commit_id"),
              "label": items_mod.parse_label(body), "updated_at": kw.get("updated_at"),
              "body_sha256": sha256((body or "").encode()), "body": body or ""}
        it["fingerprint"] = items_mod.fingerprint(it)
        out.append(it)

    for rid, rv in sorted(reviews.items()):
        cls, body = rclass[rid], rv.get("body") or ""
        if cls == prov.SECURITY_AGENT:
            for n, f in enumerate(items_mod.out_of_diff(body), 1):
                add(f"rvf-{rid}-{n}", "out_of_diff", cls, _uid(rv), f["body"], review_id=rid,
                    path=f["path"], line=f["line"], original_line=f["line"], commit_id=rv.get("commit_id"),
                    updated_at=rv.get("submitted_at"))
        elif body.strip() and (cls == "owner" or review_body_policy.get(cls) == "item" or cls in prov.NON_ACTIONABLE):
            add(f"rv-{rid}", "review_body", cls, _uid(rv), body, review_id=rid,
                commit_id=rv.get("commit_id"), updated_at=rv.get("submitted_at"))
    for c in sorted(fb["comments"], key=lambda c: c["id"]):
        common = dict(review_id=c.get("pull_request_review_id"), path=c.get("path"), line=c.get("line"),
                      original_line=c.get("original_line"), outdated=c.get("line") is None,
                      commit_id=c.get("commit_id"), updated_at=c.get("updated_at"))
        if c.get("in_reply_to_id") is None:
            cls = prov.root_comment_class(c, reviews, rclass)
            add(f"rc-{c['id']}", "inline_root", cls, _uid(c), c.get("body"), thread_root_id=c["id"], **common)
        else:
            cls = prov.own_author_class(c, cfg)
            add(f"rr-{c['id']}", "inline_reply", cls, _uid(c), c.get("body"),
                in_reply_to_id=c["in_reply_to_id"], thread_root_id=c["in_reply_to_id"], **common)
    for c in sorted(fb["issue_comments"], key=lambda c: c["id"]):
        cls = prov.own_author_class(c, cfg)
        add(f"ic-{c['id']}", "issue_comment", cls, _uid(c), c.get("body"), updated_at=c.get("updated_at"))

    answered = set(hist.get("answered") or [])
    kept = [it for it in out if it["item_id"] not in answered]
    for it in kept:
        it["matches"] = items_mod.matches(it, hist)
    if len(kept) > MAX_ITEMS:
        for it in kept[MAX_ITEMS:]:
            non.append({"id": it["item_id"], "author_id": it["author_id"], "class": "over_limit"})
        kept = kept[:MAX_ITEMS]
    return {"items": kept, "non_actionable": non, "cap": cap}


def feedback_digest(norm: dict) -> str:
    """Digest of normalised feedback, independent of history matching (S12)."""
    items = [{k: v for k, v in it.items() if k not in ("matches", "body")} for it in norm["items"]]
    return sha256(canon({"items": items, "non_actionable": norm["non_actionable"], "cap": norm["cap"]}))


def take(repo: str, pr: int, cfg: dict, runner, hist: dict) -> Tuple[str, Optional[dict]]:
    """('ok' | scope status | 'needs_reconciliation' | 'stale_snapshot', data)."""
    for _ in range(2):
        first = identity(repo, pr, runner)
        bad = scope_status(repo, first, cfg)
        if bad:
            return bad, None
        fb = feedback(repo, pr, runner)
        led_status, recs = ledger_read.records(repo, pr, cfg["publisher_id"], runner)
        second = identity(repo, pr, runner)
        if first == second:
            if led_status != "ok":
                return "needs_reconciliation", None
            return "ok", {"identity": first, "norm": normalise(fb, cfg, recs, hist)}
    return "stale_snapshot", None
