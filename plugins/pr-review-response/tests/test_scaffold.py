import ast
import json
import os
import re
from pathlib import Path

import pytest

from conftest import PLUGIN, REPO_ROOT, UPSTREAM

import rconfig


def test_manifest_and_marketplace_entry():
    pj = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    assert pj == {"name": "pr-review-response", "version": "0.1.0",
                  "description": "Receive PR reviews: verify, fix or push back, supervised publish",
                  "author": {"name": "iam-dev"}}
    mk = json.loads((REPO_ROOT / ".claude-plugin/marketplace.json").read_text())
    assert {"name": "pr-review-response", "source": "./plugins/pr-review-response"} in mk["plugins"]


def test_no_api_key_anywhere():
    bad = re.compile(r"ANTHROPIC_API_KEY|CLAUDE_API_KEY|^\s*(import|from)\s+anthropic\b", re.M)
    hits = []
    for p in PLUGIN.rglob("*"):
        if p.is_file() and "upstream_da4f093" not in p.parts and p.name != Path(__file__).name \
                and p.suffix in (".py", ".md", ".json", ".sh", "") :
            if bad.search(p.read_text(errors="replace")):
                hits.append(str(p))
    assert hits == []


def _segments(path: Path, names):
    """Source text of top-level defs/assignments with the given names."""
    src = path.read_text()
    tree = ast.parse(src)
    out = {}
    for node in tree.body:
        name = getattr(node, "name", None)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            tgt = node.targets[0] if isinstance(node, ast.Assign) else node.target
            name = getattr(tgt, "id", None)
        if name in names:
            out[name] = ast.get_source_segment(src, node)
    return out


LEDGER_READ = ["NS", "FOOTER", "MARKER_RE", "marker", "read_ref", "review_is_valid", "records",
               "find_review_for_run"]
SECRETS = ["SECRET_PATTERNS", "contains_secret", "redact", "escape_markers"]
VENDORED = [("gh.py", "gh.py", None), ("ledger_read.py", "ledger.py", LEDGER_READ),
            ("secretscan.py", "findings.py", SECRETS)]


@pytest.mark.parametrize("ours,theirs,names", VENDORED)
def test_vendored_code_identical(ours, theirs, names):
    mine, up = PLUGIN / "scripts" / ours, UPSTREAM / theirs
    if names is None:
        assert mine.read_bytes() == up.read_bytes()
    else:
        a, b = _segments(mine, names), _segments(up, names)
        assert set(a) == set(names) and a == b
    src = os.environ.get("PR_SECURITY_REVIEW_SRC")
    if src:
        live = Path(src) / "plugins/pr-security-review/scripts" / theirs
        assert live.read_bytes() == up.read_bytes(), f"upstream {theirs} drifted from da4f093"


def _write(tmp_path, entry):
    p = tmp_path / "allow.json"
    p.write_text(json.dumps({"repos": {"o/r": entry}}))
    return p


GOOD = {"authors": [1], "publisher_id": 1,
        "reviewers": [{"id": 2, "agent": "codex", "review_body": "ignore"}],
        "test_cmd": ["pytest", "-q"], "test_timeout_s": 600, "max_files": 20,
        "max_changed_lines": 400}


def test_good_config_loads(tmp_path):
    e = rconfig.entry("O/R", _write(tmp_path, {"forks": False, "respond": GOOD}))
    assert e["respond"]["authors"] == [1] and e["forks"] is False


@pytest.mark.parametrize("bad", [
    {"authors": [True]},
    {"reviewers": [{"id": 1, "agent": "a", "review_body": "ignore"},
                   {"id": 1, "agent": "b", "review_body": "item"}]},
    {"test_cmd": ["bash", "-c", "x"]},
    {"test_cmd": ["/bin/sh", "run.sh"]},
    {"test_cmd": ["python", "-c", "x"]},
    {"test_cmd": []},
    {"test_cmd": ["pytest", ""]},
    {"test_cmd": ["pytest", 3]},
    {"publisher_id": "1"},
    {"test_timeout_s": True},
    {"reviewers": [{"id": 2, "agent": "codex", "review_body": "maybe"}]},
    {"surprise": 1},
])
def test_strict_config(tmp_path, bad):
    with pytest.raises(rconfig.NotAllowed):
        rconfig.entry("o/r", _write(tmp_path, {"respond": {**GOOD, **bad}}))


def test_missing_respond_not_allowed(tmp_path):
    with pytest.raises(rconfig.NotAllowed):
        rconfig.entry("o/r", _write(tmp_path, {"forks": False}))


def test_config_digest_stable_and_sensitive(tmp_path):
    a = rconfig.digest(rconfig.entry("o/r", _write(tmp_path, {"respond": GOOD})))
    b = rconfig.digest(rconfig.entry("o/r", _write(tmp_path, {"respond": {**GOOD, "max_files": 21}})))
    assert a != b and len(a) == 64
