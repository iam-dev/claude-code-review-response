"""Reply text, built by the publisher from templates (S17). Zone B supplies
only fields; facts (the commit SHA) come from the imported bundle. Free
text is sanitised and capped at 1,000 characters; longer text is refused,
never truncated. The marker and footer are added by the publisher.
"""
from __future__ import annotations

import re
from typing import List, Optional

import secretscan

MAX_FREE_TEXT = 1000
PERFORMATIVE = ["absolutely right", "great point", "excellent point", "good catch", "thank you", "thanks",
                "you're right"]
_LINT_RES = [re.compile(r"(?<![a-z])" + re.escape(p).replace("'", "['’]") + r"(?![a-z])", re.I)
             for p in PERFORMATIVE]
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MENTION = re.compile(r"(?<![\w`])@([A-Za-z0-9][A-Za-z0-9-]*(?:/[A-Za-z0-9._-]+)?)")


class Refused(ValueError):
    pass


def sanitise(text: Optional[str]) -> str:
    if text is None:
        return ""
    if len(text) > MAX_FREE_TEXT:
        raise Refused(f"free text is {len(text)} chars, over {MAX_FREE_TEXT}")
    t = _CTRL.sub(" ", text)
    t = _IMAGE.sub("[image removed]", t)
    t = secretscan.escape_markers(secretscan.redact(t))
    t = t.replace("<", "&lt;").replace(">", "&gt;")
    t = _MENTION.sub(lambda m: f"`@{m.group(1)}`", t)
    return re.sub(r" {2,}", " ", t).strip()


def lint_reply(text: str) -> List[str]:
    return [p for p, rx in zip(PERFORMATIVE, _LINT_RES) if rx.search(text or "")]


def _sentence(t: str) -> str:
    return t.rstrip().rstrip(".")


def _evidence(ev: List[str]) -> str:
    return ", ".join(f"`{sanitise(e)}`" for e in ev)


def build(item: dict, result: str, fields: dict, commit: Optional[str]) -> str:
    if result == "fixed":
        if not commit or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("fixed reply needs the commit SHA from the imported bundle")
        plan = _sentence(sanitise(fields.get("plan")))
        tn = sanitise(fields.get("test_name"))
        if tn.lower().startswith("none:"):
            return f"Fixed in {commit[:12]}: {plan}. No regression test: {_sentence(tn[5:].strip())}."
        return f"Fixed in {commit[:12]}: {plan}. Test added: {_sentence(tn)}."
    if result == "fix_failed":
        return "Not fixed in this round: the change failed the tests. Escalated to the owner."
    if result == "pushed_back":
        reason = sanitise(fields.get("reason")).rstrip()
        if not reason.endswith("."):
            reason += "."
        return f"Not changing this: {reason} Evidence: {_evidence(fields.get('evidence') or [])}."
    if result == "clarification_asked":
        return sanitise(fields.get("question"))
    if result == "already_addressed":
        return f"Already handled at {_evidence(fields.get('evidence') or [])}."
    if result == "escalated":
        return f"Escalated to the owner: {_sentence(sanitise(fields.get('reason')))}."
    raise ValueError(f"result {result} has no reply")
