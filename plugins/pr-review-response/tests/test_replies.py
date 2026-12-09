import pytest

import replies

SHA = "0123456789abcdef0123456789abcdef01234567"


def f(**kw):
    d = {"reason": None, "question": None, "plan": None, "test_name": None, "evidence": []}
    d.update(kw)
    return d


def test_fixed_reply_uses_bundle_sha_not_zone_b_text():
    text = replies.build({"item_id": "rc-1"}, "fixed",
                         f(plan="validate host (commit deadbeef)", test_name="test_host"), SHA)
    assert text.startswith(f"Fixed in {SHA[:12]}: ") and "Test added: test_host." in text
    assert "passed" not in text.lower()
    with pytest.raises(ValueError):
        replies.build({"item_id": "rc-1"}, "fixed", f(plan="x", test_name="t"), None)


def test_fixed_without_test():
    text = replies.build({}, "fixed", f(plan="rename the flag", test_name="none: pure rename"), SHA)
    assert text == f"Fixed in {SHA[:12]}: rename the flag. No regression test: pure rename."


@pytest.mark.parametrize("result,fields,expected", [
    ("fix_failed", f(), "Not fixed in this round: the change failed the tests. Escalated to the owner."),
    ("pushed_back", f(reason="host is a constant.", evidence=["app.py:3", "lib/x.py:10"]),
     "Not changing this: host is a constant. Evidence: `app.py:3`, `lib/x.py:10`."),
    ("clarification_asked", f(question="Which caller?"), "Which caller?"),
    ("already_addressed", f(evidence=["app.py:3"]), "Already handled at `app.py:3`."),
    ("escalated", f(reason="review limit reached"), "Escalated to the owner: review limit reached."),
])
def test_templates(result, fields, expected):
    assert replies.build({}, result, fields, None) == expected


def test_overlong_field_refused_not_truncated():
    with pytest.raises(replies.Refused):
        replies.build({}, "pushed_back", f(reason="x" * 1001, evidence=["a.py:1"]), None)


def test_sanitise_mentions_images_html_markers_secrets():
    s = replies.sanitise("ping @octocat ![x](http://e/i.png) <script>a</script> <!-- m --> ghp_" + "a" * 30)
    assert "`@octocat`" in s and "ping @" not in s
    assert "![" not in s and "<script>" not in s and "<!--" not in s
    assert "ghp_" not in s and "[REDACTED]" in s
    assert replies.sanitise("a\x00b\x1bc\nd") == "a b c d"


def test_lint_rejects_performative_phrases_only():
    for bad in ("You're absolutely right", "Great point!", "excellent point", "Good catch", "Thank you",
                "thanks", "you're right about this", "THANKS a lot"):
        assert replies.lint_reply(bad), bad
    for ok in ("The right fix is to validate.", "Thanksgiving release", "Fixed in abc: catch the error.",
               "Not changing this: the point is moot."):
        assert replies.lint_reply(ok) == [], ok
