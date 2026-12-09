"""Deterministic checks on the triager's output (zone B; the evidence check
is re-run by the publisher in zone C, S21).

Triager row: {item_id, verdict, evidence: ["path:line"], reason, plan,
test_name, question, relates_to, complexity, basis}. `check` returns the
rows with forced escalations applied, the run state (normal | clarification |
cap), the fix order and any errors that make the triage unusable.
"""
from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional

import git_safe

VERDICTS = {"accept", "push_back", "clarify", "already_addressed", "escalate"}
BASES = {"incorrect", "breaks_existing", "yagni", "lacks_context", "conflicts_owner_decision", "out_of_scope"}
LABEL_RANK = {"blocker": 0, "should-fix": 1, "nit": 2, "unlabeled": 2}
COMPLEXITY_RANK = {"simple": 0, "moderate": 1, "complex": 2}
ROW_KEYS = {"item_id", "verdict", "evidence", "reason", "plan", "test_name", "question", "relates_to",
            "complexity", "basis"}
EVIDENCE_RE = re.compile(r"(.+):(\d+)")
MAX_ATTEMPTS = 2


def check_evidence(repo: Path, sha: str, evidence: List[str]) -> List[str]:
    """Each 'path:line' must name a regular file blob at `sha` and a line in range."""
    errs = []
    for ev in evidence or []:
        m = EVIDENCE_RE.fullmatch(ev) if isinstance(ev, str) else None
        if not m:
            errs.append(f"{ev!r}: not path:line")
            continue
        path, line = m.group(1), int(m.group(2))
        if path.startswith("/") or ".." in path.split("/") or posixpath.normpath(path) != path:
            errs.append(f"{ev}: path must be relative and normalised")
            continue
        out = git_safe.run(["ls-tree", "-z", sha, "--", path], cwd=repo, check=False)
        entry = out.split("\0")[0]
        meta, _, name = entry.partition("\t")
        parts = meta.split()
        if name != path or len(parts) != 3:
            errs.append(f"{ev}: no such file at {sha[:12]}")
            continue
        mode, kind, blob = parts
        if kind != "blob" or mode not in ("100644", "100755"):
            errs.append(f"{ev}: not a regular file (mode {mode})")
            continue
        data = git_safe.run(["cat-file", "blob", blob], cwd=repo, text=False)
        n = data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)
        if not 1 <= line <= n:
            errs.append(f"{ev}: line {line} out of range (1..{n})")
    return errs


def _escalate(row: dict, why: str) -> dict:
    return {**row, "verdict": "escalate", "reason": why, "forced": True}


def check(rows: List[dict], snap: dict, history: dict, repo: Optional[Path] = None,
          head_sha: Optional[str] = None,
          evidence_checker: Optional[Callable[[Path, str, List[str]], List[str]]] = None) -> dict:
    checker = evidence_checker or check_evidence
    head_sha = head_sha or snap["head_sha"]
    errors: List[str] = []
    items = {it["item_id"]: it for it in snap["items"]}
    entries = {e["item_id"]: e for e in history.get("entries") or []}
    attempts = history.get("attempts") or {}
    ids = [r.get("item_id") for r in rows]
    for iid in sorted(set(ids), key=str):
        if ids.count(iid) > 1:
            errors.append(f"{iid} triaged more than once")
        if iid not in items:
            errors.append(f"{iid} is not a triageable snapshot item")
    for iid in items:
        if iid not in ids:
            errors.append(f"{iid} was not triaged")
    out: List[dict] = []
    seen = set()
    for r in rows:
        iid = r.get("item_id")
        if iid not in items or iid in seen:
            continue
        seen.add(iid)
        if set(r) != ROW_KEYS or r["verdict"] not in VERDICTS:
            errors.append(f"{iid}: bad triage row")
            continue
        it = items[iid]
        if r["verdict"] == "push_back" and r["basis"] not in BASES:
            errors.append(f"{iid}: push_back needs basis in {sorted(BASES)}")
            continue
        row = dict(r)
        candidates = []
        for m in it.get("matches") or []:
            if m["prior_item_id"] not in candidates:
                candidates.append(m["prior_item_id"])
        rel = r.get("relates_to")
        fp_priors = [m["prior_item_id"] for m in it.get("matches") or [] if m["how"] == "fingerprint"]
        if len(candidates) > 1:
            row = _escalate(row, "ambiguous match to earlier items " + ", ".join(candidates))
        elif rel and fp_priors and rel not in fp_priors:
            row = _escalate(row, f"ambiguous: triager relates it to {rel}, fingerprint to {fp_priors[0]}")
        else:
            prior = candidates[0] if candidates else rel
            pe = entries.get(prior) if prior else None
            if pe and pe.get("result") == "pushed_back":
                row = _escalate(row, f"raised again after it was pushed back ({prior})")
            elif pe and attempts.get(pe.get("root_item_id") or prior, 0) >= MAX_ATTEMPTS:
                row = _escalate(row, f"already fixed {MAX_ATTEMPTS} times ({prior})")
        if row["verdict"] == "push_back" and row["basis"] == "conflicts_owner_decision":
            row = _escalate(row, "conflicts with an owner decision: " + (r.get("reason") or ""))
        if row["verdict"] in ("push_back", "already_addressed"):
            if not row["evidence"]:
                row = _escalate(row, "no evidence for " + row["verdict"])
            else:
                bad = checker(repo, head_sha, row["evidence"]) if repo is not None else ["no repo to check evidence"]
                if bad:
                    row = _escalate(row, "evidence did not resolve: " + "; ".join(bad)[:500])
        out.append(row)
    state = "cap" if snap.get("cap_reached") else \
        "clarification" if any(r["verdict"] == "clarify" for r in out) else "normal"
    accepted = [r for r in out if r["verdict"] == "accept"]
    order = sorted(accepted, key=lambda r: (LABEL_RANK.get(items[r["item_id"]]["label"], 2),
                                            COMPLEXITY_RANK.get(r.get("complexity"), 1),
                                            r["item_id"]))
    return {"state": state, "rows": out, "fix_order": [r["item_id"] for r in order], "errors": errors}
