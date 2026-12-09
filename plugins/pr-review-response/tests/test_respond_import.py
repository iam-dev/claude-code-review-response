import json
import os
import stat

import pytest

from conftest import commit, git
from helpers import canon

import git_safe
import respond
import snapshot as snap_mod


@pytest.fixture
def snap_dir(tmp_repo, tmp_path):
    commit(tmp_repo, {"pkg/a.py": "x = 1\n", "run.sh": "echo hi\n"})
    os.chmod(tmp_repo / "run.sh", 0o755)
    (tmp_repo / "evil").symlink_to("/home")
    git(tmp_repo, "add", "-A")
    git(tmp_repo, "commit", "-q", "-m", "head")
    head = git(tmp_repo, "rev-parse", "HEAD")
    mb = git(tmp_repo, "rev-parse", "HEAD~2")
    m = git_safe.local_mirror_for_tests(tmp_repo, tmp_path / "m.git")
    d = tmp_path / "snap"
    (d / "items").mkdir(parents=True)
    meta = git_safe.bundle_commits(m, "r1", {"head": head, "merge-base": mb}, d / "source.bundle")
    s = {"version": 1, "run_id": "a" * 32, "head_sha": head, "merge_base_sha": mb, "items": [],
         "non_actionable": [], "source_bundle_sha256": meta["sha256"]}
    s["digest"] = snap_mod.sha256(canon(s))
    (d / "snapshot.json").write_text(json.dumps(s))
    (d / "history.json").write_text("{}")
    return d, head


def test_import_extracts_head_read_only(snap_dir, tmp_path):
    d, head = snap_dir
    w = tmp_path / "zb"
    res = respond.import_snapshot(d, w)
    assert res["status"] == "ok"
    assert (w / "src/pkg/a.py").read_text() == "x = 1\n"
    assert os.access(w / "src/run.sh", os.X_OK)
    assert not (w / "src/evil").exists() and not (w / "src/evil").is_symlink()
    manifest = json.loads((w / "src_manifest.json").read_text())
    assert manifest["symlinks"] == ["evil"] and manifest["head_sha"] == head
    assert not (w / "src/pkg/a.py").stat().st_mode & stat.S_IWUSR
    assert git(w / "repo.git", "rev-parse", "refs/snapshot/head") == head


def test_import_refuses_tampered_snapshot(snap_dir, tmp_path):
    d, _ = snap_dir
    s = json.loads((d / "snapshot.json").read_text())
    s["head_sha"] = "0" * 40
    (d / "snapshot.json").write_text(json.dumps(s))
    assert respond.import_snapshot(d, tmp_path / "w")["status"] == "invalid_snapshot"


def test_import_refuses_tampered_bundle(snap_dir, tmp_path):
    d, _ = snap_dir
    with open(d / "source.bundle", "ab") as f:
        f.write(b"x")
    assert respond.import_snapshot(d, tmp_path / "w")["status"] == "invalid_snapshot"
