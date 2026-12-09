import json

import pytest

from conftest import commit, git
from helpers import canon, snap_item

import artifact
import finalize
import git_safe
import snapshot as snap_mod

LIMITS = {"max_files": 20, "max_changed_lines": 400, "test_cmd": ["pytest", "-q"], "test_timeout_s": 60}


def passing(repo, sha):
    return {"sha": sha, "exit": 0, "timed_out": False, "tree_clean_after": True}


def failing(repo, sha):
    return {"sha": sha, "exit": 1, "timed_out": False, "tree_clean_after": True}


def row(item_id, verdict="accept", **kw):
    r = {"item_id": item_id, "verdict": verdict, "evidence": [], "reason": None, "plan": "validate input",
         "test_name": "test_validated", "question": None, "relates_to": None, "complexity": "simple",
         "basis": None}
    r.update(kw)
    return r


def verify_ok(*pairs):
    return {"per_item": [{"item_id": i, "commit": c, "addresses_item": True, "unrelated_paths": [],
                          "weakens_security": False, "weakens_tests": False, "adds_dependency": False,
                          "evidence": ["app.py:1"]} for i, c in pairs],
            "tip": [{"item_id": i, "still_addressed": True, "evidence": ["app.py:1"]} for i, _ in pairs]}


@pytest.fixture
def work(tmp_repo, tmp_path):
    commit(tmp_repo, {"app.py": "def run(h):\n    return h\n"}, "pr head")
    head = git(tmp_repo, "rev-parse", "HEAD")
    w = tmp_path / "zb"
    (w / "out").mkdir(parents=True)

    def setup(items, rows, results=None, verify=None, approval=None, cap=False, baseline=0):
        s = {"version": 1, "run_id": "a" * 32, "repo": "iam-dev/pilot", "pr": 7, "head_sha": head,
             "base_sha": head, "merge_base_sha": head, "branch": "feat/x", "items": items,
             "non_actionable": [], "cap_reached": cap, "cap": {}, "limits": LIMITS}
        s["digest"] = snap_mod.sha256(canon(s))
        (w / "snapshot.json").write_text(json.dumps(s))
        (w / "history.json").write_text(json.dumps({"entries": [], "answered": [], "attempts": {}}))
        (w / "out/triage-checked.json").write_text(json.dumps(
            {"state": "cap" if cap else "clarification" if any(r["verdict"] == "clarify" for r in rows) else "normal",
             "rows": rows, "fix_order": [r["item_id"] for r in rows if r["verdict"] == "accept"], "errors": []}))
        (w / "out/approval.json").write_text(json.dumps(approval or {"accepted": [], "skipped": []}))
        (w / "out/results.json").write_text(json.dumps(results or {}))
        (w / "out/verify.json").write_text(json.dumps(verify or {"per_item": [], "tip": []}))
        (w / "out/baseline.json").write_text(json.dumps({"sha": head, "exit": baseline}))
        return s
    return {"repo": tmp_repo, "head": head, "w": w, "setup": setup}


def fix_commit(repo, item, files):
    for k, v in files.items():
        (repo / k).write_text(v)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"fix {item}\n\nReview-Item: {item}")
    return git(repo, "rev-parse", "HEAD")


def run(work, tests=passing):
    return finalize.finalize(work["w"], work["repo"], run_tests=tests)


def test_ready_response_valid_and_bundle_exported(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "def run(h):\n    return str(h)\n"})
    s = work["setup"]([snap_item(1), snap_item(2)],
                      [row("rc-1"), row("rc-2", "push_back", basis="incorrect", reason="r", evidence=["app.py:1"])],
                      results={"rc-1": {"result": "fixed", "commit": c1}}, verify=verify_ok(("rc-1", c1)))
    res = run(work)
    assert res["status"] == "ready", res
    r = json.loads((work["w"] / "out/response.json").read_text())
    assert r["fix_head_sha"] == c1 and r["bundle"]["tip"] == c1
    assert artifact.validate(r, s) == []
    assert git_safe.sha256_file(work["w"] / "out/fixes.bundle") == r["bundle"]["sha256"]
    assert r["claims"]["tests"][0]["exit"] == 0


def test_unrelated_change_rejected_by_verifier(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "x\n", "other.py": "y\n"})
    v = verify_ok(("rc-1", c1))
    v["per_item"][0]["unrelated_paths"] = ["other.py"]
    work["setup"]([snap_item(1)], [row("rc-1")], results={"rc-1": {"result": "fixed", "commit": c1}}, verify=v)
    res = run(work)
    assert res["status"] == "refused" and any("rc-1" in e and "unrelated" in e for e in res["errors"])
    assert not (work["w"] / "out/response.json").exists()


def test_missing_verifier_entry_refused(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "x\n"})
    work["setup"]([snap_item(1)], [row("rc-1")], results={"rc-1": {"result": "fixed", "commit": c1}},
                  verify={"per_item": [], "tip": []})
    assert run(work)["status"] == "refused"


def test_later_fix_cannot_undo_earlier_fix(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "safe\n"})
    c2 = fix_commit(work["repo"], "rc-2", {"app.py": "unsafe again\n"})
    v = verify_ok(("rc-1", c1), ("rc-2", c2))
    v["tip"][0]["still_addressed"] = False
    work["setup"]([snap_item(1), snap_item(2)], [row("rc-1"), row("rc-2")],
                  results={"rc-1": {"result": "fixed", "commit": c1}, "rc-2": {"result": "fixed", "commit": c2}},
                  verify=v)
    res = run(work)
    assert res["status"] == "refused" and any("rc-1" in e and "tip" in e for e in res["errors"])


def test_final_suite_failure_blocks_publish(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "x\n"})
    work["setup"]([snap_item(1)], [row("rc-1")], results={"rc-1": {"result": "fixed", "commit": c1}},
                  verify=verify_ok(("rc-1", c1)))
    res = run(work, tests=failing)
    assert res["status"] == "refused" and any("final" in e for e in res["errors"])


def test_guard_refusal_blocks_publish(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "x\n", "cfg.py": "K = 'ghp_" + "a" * 30 + "'\n"})
    work["setup"]([snap_item(1)], [row("rc-1")], results={"rc-1": {"result": "fixed", "commit": c1}},
                  verify=verify_ok(("rc-1", c1)))
    res = run(work)
    assert res["status"] == "refused" and any("secret" in e for e in res["errors"])


def test_protected_path_reported_not_refused(work):
    c1 = fix_commit(work["repo"], "rc-1", {"app.py": "x\n", "requirements.txt": "flask\n"})
    work["setup"]([snap_item(1)], [row("rc-1")], results={"rc-1": {"result": "fixed", "commit": c1}},
                  verify=verify_ok(("rc-1", c1)))
    res = run(work)
    assert res["status"] == "ready" and res["guard"] == {"status": "needs_owner", "protected": ["requirements.txt"],
                                                         "errors": []}


def test_clarification_state_defers_accepted(work):
    work["setup"]([snap_item(1), snap_item(2)], [row("rc-1"), row("rc-2", "clarify", question="Which caller?")])
    res = run(work)
    r = json.loads((work["w"] / "out/response.json").read_text())
    assert (r["status"], r["origin"]) == ("replies_only", "clarification")
    assert {i["item_id"]: i["result"] for i in r["items"]} == {"rc-1": "deferred", "rc-2": "clarification_asked"}


def test_cap_state_escalates_accepted(work):
    work["setup"]([snap_item(1)], [row("rc-1")], cap=True)
    run(work)
    r = json.loads((work["w"] / "out/response.json").read_text())
    assert r["origin"] == "cap" and r["items"][0]["result"] == "escalated"
    assert r["items"][0]["fields"]["reason"] == "review limit reached"


def test_baseline_failure_escalates_accepted(work):
    work["setup"]([snap_item(1)], [row("rc-1")], baseline=1)
    run(work)
    r = json.loads((work["w"] / "out/response.json").read_text())
    assert r["origin"] == "baseline_failure" and r["items"][0]["result"] == "escalated"


def test_fix_failed_and_skipped(work):
    work["setup"]([snap_item(1), snap_item(2)], [row("rc-1"), row("rc-2")],
                  results={"rc-1": {"result": "fix_failed", "commit": None}},
                  approval={"accepted": [], "skipped": ["rc-2"]})
    run(work)
    r = json.loads((work["w"] / "out/response.json").read_text())
    assert (r["status"], r["origin"]) == ("replies_only", "pushback_only")
    assert {i["item_id"]: i["result"] for i in r["items"]} == {"rc-1": "fix_failed", "rc-2": "skipped"}


def test_all_skipped_nothing_to_publish(work):
    work["setup"]([snap_item(1)], [row("rc-1")], approval={"accepted": [], "skipped": ["rc-1"]})
    run(work)
    r = json.loads((work["w"] / "out/response.json").read_text())
    assert r["status"] == "nothing_to_publish" and r["bundle"] is None
