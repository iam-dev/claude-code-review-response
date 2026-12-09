"""Who said it (B12). Classes:

  <agent>      a configured reviewer, or "pr-security-review" (ledger-verified)
  owner        the publisher's own account, without any of our markers
  history      our own earlier replies (marker by publisher_id): not feedback
  unverified   inconsistent provenance (forged marker, root author differs
               from its review's author, unknown parent review)
  unlisted     anyone else

Only agents and owner are actionable. The footer is never evidence.
"""
from __future__ import annotations

import re
from typing import Dict, Optional

import ledger_read

SECURITY_AGENT = "pr-security-review"
OUR_MARKER_RE = re.compile(r"<!-- pr-review-response run=([0-9a-f]{32}) item=([A-Za-z0-9-]+) -->")
NON_ACTIONABLE = {"unverified", "unlisted"}


def _uid(obj: dict) -> Optional[int]:
    return (obj.get("user") or {}).get("id")


def review_class(rv: dict, cfg: dict, sec_records: Dict[int, dict]) -> str:
    uid, pid = _uid(rv), cfg["publisher_id"]
    reviewers = {r["id"]: r["agent"] for r in cfg["reviewers"]}
    if uid != pid and uid not in reviewers:
        return "unlisted"
    marks = ledger_read.MARKER_RE.findall(rv.get("body") or "")
    if marks:
        rec = sec_records.get(rv.get("id"))
        if uid == pid and rec and marks[-1] == (rec.get("run_id"), str(rec.get("k"))) \
                and rv.get("commit_id") == rec.get("head_sha"):
            return SECURITY_AGENT
        return "unverified"
    if uid in reviewers:
        return reviewers[uid]
    return "owner"


def own_author_class(obj: dict, cfg: dict) -> str:
    """Class of a reply or issue comment, by its own author id."""
    uid, pid = _uid(obj), cfg["publisher_id"]
    reviewers = {r["id"]: r["agent"] for r in cfg["reviewers"]}
    if uid == pid:
        return "history" if OUR_MARKER_RE.search(obj.get("body") or "") else "owner"
    if uid in reviewers:
        return reviewers[uid]
    return "unlisted"


def root_comment_class(c: dict, reviews: Dict[int, dict], review_classes: Dict[int, str]) -> str:
    rid = c.get("pull_request_review_id")
    rv = reviews.get(rid)
    if rv is None:
        return "unverified"
    cls = review_classes[rid]
    if cls in NON_ACTIONABLE:
        return cls
    if _uid(c) != _uid(rv):
        return "unverified"
    return cls
