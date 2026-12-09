import pytest

from conftest import sha
from helpers import r_item, redigest, response, snap_item, snapshot

import artifact

C1 = sha("c1")


def commits_for(*pairs):
    return [{"sha": s, "item_id": i} for s, i in pairs]


def ok(snap, resp, commits=()):
    errs = artifact.validate(resp, snap, commits=list(commits))
    assert errs == [], errs


def bad(snap, resp, commits=(), match=None):
    errs = artifact.validate(resp, snap, commits=list(commits))
    assert errs, "expected refusal"
    if match:
        assert any(match in e for e in errs), errs


def test_valid_ready_response():
    s = snapshot([snap_item(1), snap_item(2)])
    r = response(s, [r_item("rc-1", "accept", "fixed", C1), r_item("rc-2", "push_back", "pushed_back")],
                 commits=[1])
    ok(s, r, commits_for((C1, "rc-1")))


def test_fixed_item_without_matching_commit_refused():
    s = snapshot([snap_item(1)])
    r = response(s, [r_item("rc-1", "accept", "fixed", C1)], commits=[1])
    bad(s, r, commits_for((C1, "rc-9")), "rc-1")
    bad(s, r, [], "rc-1")
    bad(s, r, commits_for((C1, "rc-1"), (sha("c2"), "rc-1")), "exactly one")


def test_skipped_item_with_commit_refused():
    s = snapshot([snap_item(1), snap_item(2)])
    r = response(s, [r_item("rc-1", "accept", "fixed", C1), r_item("rc-2", "accept", "skipped", sha("c2"))],
                 skipped=["rc-2"], commits=[1])
    bad(s, r, commits_for((C1, "rc-1")), "commit")


def test_replies_only_with_bundle_refused():
    s = snapshot([snap_item(1)])
    r = response(s, [r_item("rc-1", "push_back", "pushed_back")], status="replies_only", origin="pushback_only")
    r["bundle"] = {"sha256": "1" * 64, "prerequisite": s["head_sha"], "tip": C1, "commits": 1}
    bad(s, redigest(r), match="bundle")


def test_duplicate_or_missing_item_refused():
    s = snapshot([snap_item(1), snap_item(2)], non_actionable=[{"id": "rr-9", "author_id": 5, "class": "unlisted"}])
    one = r_item("rc-1", "push_back", "pushed_back")
    bad(s, response(s, [one], status="replies_only", origin="pushback_only"), match="rc-2")
    two = r_item("rc-2", "push_back", "pushed_back")
    bad(s, response(s, [one, two, one], status="replies_only", origin="pushback_only"), match="more than once")
    rr = r_item("rr-9", "push_back", "pushed_back")
    bad(s, response(s, [one, two, rr], status="replies_only", origin="pushback_only"), match="rr-9")


def test_clarification_only_cannot_publish_fixed_results():
    s = snapshot([snap_item(1), snap_item(2)])
    r = response(s, [r_item("rc-1", "clarify", "clarification_asked"), r_item("rc-2", "accept", "fixed", C1)],
                 commits=[1])
    bad(s, r, commits_for((C1, "rc-2")), "clarification")
    r2 = response(s, [r_item("rc-1", "clarify", "clarification_asked"), r_item("rc-2", "accept", "deferred")],
                  status="replies_only", origin="clarification")
    ok(s, r2)


def test_cap_state_turns_accept_into_escalated():
    s = snapshot([snap_item(1), snap_item(2)], cap_reached=True)
    good = response(s, [r_item("rc-1", "accept", "escalated", reason="review limit reached"),
                        r_item("rc-2", "push_back", "pushed_back")], status="replies_only", origin="cap")
    ok(s, good)
    deferred = response(s, [r_item("rc-1", "accept", "deferred"), r_item("rc-2", "push_back", "pushed_back")],
                        status="replies_only", origin="cap")
    bad(s, deferred)
    fixed = response(s, [r_item("rc-1", "accept", "fixed", C1), r_item("rc-2", "push_back", "pushed_back")],
                     commits=[1])
    bad(s, fixed, commits_for((C1, "rc-1")), "cap")


def test_all_skipped_is_nothing_to_publish():
    s = snapshot([snap_item(1), snap_item(2)])
    items = [r_item("rc-1", "accept", "skipped"), r_item("rc-2", "push_back", "skipped")]
    ok(s, response(s, items, status="nothing_to_publish", origin="none", skipped=["rc-1", "rc-2"]))
    bad(s, response(s, items, status="replies_only", origin="pushback_only", skipped=["rc-1", "rc-2"]),
        match="nothing_to_publish")
    assert artifact.publishes_nothing(response(s, items, status="nothing_to_publish", origin="none",
                                               skipped=["rc-1", "rc-2"]))


def test_invalid_verdict_result_combination_refused():
    s = snapshot([snap_item(1)])
    r = response(s, [r_item("rc-1", "push_back", "fixed", C1)], commits=[1])
    bad(s, r, commits_for((C1, "rc-1")), "push_back")
    r2 = response(s, [r_item("rc-1", "push_back", "fixed", C1)], accepted=["rc-1"], commits=[1])
    ok(s, r2, commits_for((C1, "rc-1")))
    r3 = response(s, [r_item("rc-1", "clarify", "pushed_back")], status="replies_only", origin="pushback_only")
    bad(s, r3, match="clarify")


def test_accepted_and_skipped_sets_disjoint():
    s = snapshot([snap_item(1)])
    r = response(s, [r_item("rc-1", "push_back", "skipped")], status="nothing_to_publish", origin="none",
                 accepted=["rc-1"], skipped=["rc-1"])
    bad(s, r, match="disjoint")
    r2 = response(s, [r_item("rc-1", "push_back", "skipped")], status="nothing_to_publish", origin="none",
                  skipped=["rc-1", "rc-1"])
    bad(s, r2, match="unique")
    r3 = response(s, [r_item("rc-1", "push_back", "skipped")], status="nothing_to_publish", origin="none",
                  skipped=["rc-1", "rc-404"])
    bad(s, r3, match="rc-404")
    r4 = response(s, [r_item("rc-1", "push_back", "skipped")], status="nothing_to_publish", origin="none")
    bad(s, r4, match="skipped")


def test_overlong_or_missing_fields_refused():
    s = snapshot([snap_item(1)])
    long = r_item("rc-1", "push_back", "pushed_back", reason="x" * 1001)
    bad(s, response(s, [long], status="replies_only", origin="pushback_only"), match="1000")
    noev = r_item("rc-1", "push_back", "pushed_back", evidence=[])
    bad(s, response(s, [noev], status="replies_only", origin="pushback_only"), match="evidence")
    many = r_item("rc-1", "push_back", "pushed_back", evidence=["app.py:1"] * 11)
    bad(s, response(s, [many], status="replies_only", origin="pushback_only"), match="evidence")


def test_digest_and_snapshot_binding():
    s = snapshot([snap_item(1)])
    r = response(s, [r_item("rc-1", "push_back", "pushed_back")], status="replies_only", origin="pushback_only")
    r["origin"] = "cap"
    bad(s, r, match="digest")
    r = redigest({**r, "snapshot_digest": "0" * 64})
    bad(s, r, match="snapshot")
