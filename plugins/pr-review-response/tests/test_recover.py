import json

import pytest

from conftest import CODEX_ID, REPO, sha
from pubfx import Crash, age_lock, pub  # noqa: F401

import journal
import respond_publish


def posts(p):
    return [x for x in p["gh"].posts if x[0] == "POST"]


def test_recover_refuses_without_confirmation_or_young_lock(pub):
    case = pub["make"]()
    pub["ops"].push_plan = ["crash_after"]
    with pytest.raises(Crash):
        pub["publish"](case)
    run = case["snapshot"]["run_id"]
    assert respond_publish.recover(REPO, 7, run, "", runner=pub["gh"], git_ops=pub["ops"])["status"] == "refused"
    assert respond_publish.recover(REPO, 7, run, "killed", runner=pub["gh"], git_ops=pub["ops"])["status"] == "refused"
    r = respond_publish.recover(REPO, 7, run, "killed", runner=pub["gh"], git_ops=pub["ops"],
                                abandon_ack="yes please")
    assert r["status"] == "refused"


def test_crash_before_push_can_be_recovered(pub):
    case = pub["make"]()
    pub["ops"].push_plan = ["crash_before"]
    with pytest.raises(Crash):
        pub["publish"](case)
    age_lock()
    run = case["snapshot"]["run_id"]
    r = respond_publish.recover(REPO, 7, run, "killed", runner=pub["gh"], git_ops=pub["ops"])
    assert r["status"] == "unresolved" and "retry-push" in json.dumps(r)
    r = respond_publish.recover(REPO, 7, run, "killed", runner=pub["gh"], git_ops=pub["ops"], retry_push=True)
    assert r["status"] == "recovered"
    assert pub["publish"](case)["status"] == "completed"


def test_unexpected_remote_head_allows_safe_abandonment(pub):
    case = pub["make"]()
    pub["ops"].push_plan = ["crash_before"]
    with pytest.raises(Crash):
        pub["publish"](case)
    pub["ops"].set_remote(sha("someone else"))
    age_lock()
    r = respond_publish.recover(REPO, 7, case["snapshot"]["run_id"], "killed", runner=pub["gh"], git_ops=pub["ops"])
    assert r["status"] == "recovered"
    recs = journal.read(REPO, 7)
    assert recs[-1]["kind"] == "run_abandoned" and not journal.open_intents(recs)
    assert not journal.lock_path(REPO, 7).exists()
    assert pub["publish"](case)["status"] == "run_closed" and posts(pub) == []


def test_unreadable_remote_keeps_intent_open(pub):
    case = pub["make"]()
    pub["ops"].push_plan = ["crash_before"]
    with pytest.raises(Crash):
        pub["publish"](case)
    pub["ops"].unreadable = True
    age_lock()
    r = respond_publish.recover(REPO, 7, case["snapshot"]["run_id"], "killed", runner=pub["gh"], git_ops=pub["ops"])
    assert r["status"] == "unresolved" and journal.lock_path(REPO, 7).exists()


def test_grouped_issue_comment_recovered_as_one_operation(pub):
    case = pub["make"]()
    pub["gh"].post_plan = ["ok", "ok", "landed"]  # issue comment landed, response lost
    assert pub["publish"](case)["status"] == "needs_reconciliation"
    age_lock()
    r = respond_publish.recover(REPO, 7, case["snapshot"]["run_id"], "killed", runner=pub["gh"], git_ops=pub["ops"])
    assert r["status"] == "recovered"
    h = journal.history(journal.read(REPO, 7))
    assert "ic-201" in h["answered"]
    res = pub["publish"](case)
    assert res["status"] == "completed" and len(posts(pub)) == 3


def test_abandoned_comment_not_treated_as_completed(pub):
    case = pub["make"]()
    pub["gh"].post_plan = ["ok", "lost"]
    pub["publish"](case)
    age_lock()
    respond_publish.recover(REPO, 7, case["snapshot"]["run_id"], "killed", runner=pub["gh"], git_ops=pub["ops"],
                            abandon_ack=respond_publish.ABANDON_ACK)
    h = journal.history(journal.read(REPO, 7))
    assert "rc-102" not in h["answered"] and "rc-101" in h["answered"]


def test_reconcile_is_read_only(pub):
    case = pub["make"]()
    pub["gh"].post_plan = ["ok", "lost"]
    pub["publish"](case)
    before = journal.path(REPO, 7).read_bytes()
    n = len(pub["gh"].posts)
    rc = respond_publish.reconcile(REPO, 7, runner=pub["gh"], git_ops=pub["ops"])
    assert rc["lock"] and len(rc["open_intents"]) == 1
    assert journal.path(REPO, 7).read_bytes() == before and len(pub["gh"].posts) == n
