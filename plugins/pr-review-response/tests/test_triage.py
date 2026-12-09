import re

import pytest

from conftest import PLUGIN, commit, git
from helpers import snap_item, snapshot

import triage


def row(item_id, verdict="accept", **kw):
    r = {"item_id": item_id, "verdict": verdict, "evidence": [], "reason": None, "plan": "fix it",
         "test_name": "test_x", "question": None, "relates_to": None, "complexity": "simple", "basis": None}
    r.update(kw)
    return r


def hist(*entries):
    return {"entries": list(entries), "answered": [e["item_id"] for e in entries],
            "attempts": {}}


def h(item_id, result, fp=None, root=None):
    return {"item_id": item_id, "root_item_id": root or item_id, "thread_root_id": None, "fingerprint": fp,
            "verdict": "x", "result": result, "commit": None, "run_id": "r0"}


@pytest.fixture
def blob_repo(tmp_repo):
    commit(tmp_repo, {"a.py": "1\n2\n3\n"})
    (tmp_repo / "link").symlink_to("/etc/passwd")
    git(tmp_repo, "add", "link")
    git(tmp_repo, "commit", "-q", "-m", "link")
    return tmp_repo, git(tmp_repo, "rev-parse", "HEAD")


def test_evidence_validated_against_blob_not_worktree(blob_repo):
    repo, head = blob_repo
    (repo / "a.py").write_text("\n".join(str(i) for i in range(20)))  # worktree differs
    assert triage.check_evidence(repo, head, ["a.py:3"]) == []
    errs = triage.check_evidence(repo, head, ["a.py:8"])
    assert errs and "line" in errs[0]
    assert triage.check_evidence(repo, head, ["missing.py:1"])


@pytest.mark.parametrize("ev", ["link:1", "../a.py:1", "/etc/passwd:1", "a.py:0", "a.py", "./a.py:1"])
def test_symlink_evidence_escape_refused(blob_repo, ev):
    repo, head = blob_repo
    assert triage.check_evidence(repo, head, [ev])


def _check(rows, items, history=None, repo=None, head=None, cap=False):
    s = snapshot(items, cap_reached=cap)
    return triage.check(rows, s, history or hist(), repo=repo, head_sha=head, evidence_checker=lambda *a: [])


def test_rephrased_finding_escalates_when_matched():
    items = [snap_item(2, matches=[{"prior_item_id": "rc-1", "how": "fingerprint"}])]
    out = _check([row("rc-2")], items, hist(h("rc-1", "pushed_back")))
    (r,) = out["rows"]
    assert r["verdict"] == "escalate" and "pushed back" in r["reason"]


def test_relates_to_prior_pushback_escalates():
    out = _check([row("rc-2", relates_to="rc-1")], [snap_item(2)], hist(h("rc-1", "pushed_back")))
    assert out["rows"][0]["verdict"] == "escalate"


def test_ambiguous_match_escalates():
    items = [snap_item(3, matches=[{"prior_item_id": "rc-1", "how": "fingerprint"},
                                   {"prior_item_id": "rc-2", "how": "fingerprint"}])]
    out = _check([row("rc-3")], items, hist(h("rc-1", "fixed"), h("rc-2", "fixed")))
    assert out["rows"][0]["verdict"] == "escalate" and "ambiguous" in out["rows"][0]["reason"]
    items = [snap_item(3, matches=[{"prior_item_id": "rc-1", "how": "fingerprint"}])]
    out = _check([row("rc-3", relates_to="rc-2")], items, hist(h("rc-1", "fixed"), h("rc-2", "fixed")))
    assert out["rows"][0]["verdict"] == "escalate"


def test_prior_item_fixed_twice_escalates():
    items = [snap_item(3, matches=[{"prior_item_id": "rc-1", "how": "thread"}])]
    hs = hist(h("rc-1", "fixed"))
    hs["attempts"] = {"rc-1": 2}
    assert _check([row("rc-3")], items, hs)["rows"][0]["verdict"] == "escalate"


def test_conflicts_owner_decision_escalates():
    out = _check([row("rc-1", "push_back", basis="conflicts_owner_decision", reason="owner chose X",
                      evidence=["a.py:1"])], [snap_item(1)])
    assert out["rows"][0]["verdict"] == "escalate"


def test_push_back_needs_known_basis():
    out = _check([row("rc-1", "push_back", basis="because", reason="r", evidence=["a.py:1"])], [snap_item(1)])
    assert out["errors"]


def test_any_clarify_is_clarification_state():
    out = _check([row("rc-1"), row("rc-2", "clarify", question="which?")], [snap_item(1), snap_item(2)])
    assert out["state"] == "clarification"


def test_cap_state():
    assert _check([row("rc-1")], [snap_item(1)], cap=True)["state"] == "cap"


def test_fix_order_blocker_first_simple_first():
    items = [snap_item(1, label="nit"), snap_item(2, label="should-fix"), snap_item(3, label="blocker"),
             snap_item(4, label="blocker")]
    rows = [row("rc-1"), row("rc-2"), row("rc-3", complexity="complex"), row("rc-4", complexity="simple")]
    out = _check(rows, items)
    assert out["fix_order"] == ["rc-4", "rc-3", "rc-2", "rc-1"]


def test_triage_must_cover_every_item_once():
    out = _check([row("rc-1"), row("rc-1")], [snap_item(1), snap_item(2)])
    assert any("rc-2" in e for e in out["errors"]) and any("more than once" in e for e in out["errors"])
    out = _check([row("rr-9")], [snap_item(1)])
    assert any("rr-9" in e for e in out["errors"])


def test_bad_evidence_escalates_pushback(blob_repo):
    repo, head = blob_repo
    s = snapshot([snap_item(1)])
    out = triage.check([row("rc-1", "push_back", basis="incorrect", reason="r", evidence=["a.py:99"])],
                       s, hist(), repo=repo, head_sha=head)
    assert out["rows"][0]["verdict"] == "escalate" and "evidence" in out["rows"][0]["reason"]


def frontmatter(path):
    m = re.match(r"---\n(.*?)\n---\n", path.read_text(), re.S)
    return dict(line.split(": ", 1) for line in m.group(1).splitlines())


def test_reviewer_agents_still_have_no_edit_or_bash():
    fm = frontmatter(PLUGIN / "agents/review-triager.md")
    assert [t.strip() for t in fm["tools"].split(",")] == ["Read", "Grep", "Glob", "Write"]


def test_receiving_md_has_mit_attribution():
    text = (PLUGIN / "skills/pr-review-response/references/receiving.md").read_text()
    assert "obra/superpowers" in text and "MIT" in text and "Jesse Vincent" in text
    assert "Permission is hereby granted" in text


def test_fix_verifier_is_read_only():
    fm = frontmatter(PLUGIN / "agents/fix-verifier.md")
    assert [t.strip() for t in fm["tools"].split(",")] == ["Read", "Grep", "Glob", "Write"]
    text = (PLUGIN / "skills/pr-review-response/references/verify.md").read_text()
    for key in ("addresses_item", "unrelated_paths", "weakens_security", "weakens_tests", "adds_dependency",
                "still_addressed"):
        assert key in text
