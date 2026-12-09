import os
import subprocess
from pathlib import Path

import pytest

from conftest import commit, git

import git_safe


def test_inherited_git_env_dropped(monkeypatch, tmp_path):
    monkeypatch.setenv("PRR_STATE_DIR", str(tmp_path / "s"))
    for k, v in {"GIT_DIR": "/evil", "GIT_SSH_COMMAND": "evil", "GIT_CONFIG_PARAMETERS": "'core.x=1'",
                 "SSH_AUTH_SOCK": "/tmp/a", "HTTPS_PROXY": "http://p", "http_proxy": "http://p",
                 "PATH": "/evil/bin:/usr/bin"}.items():
        monkeypatch.setenv(k, v)
    e = git_safe.env()
    assert not any(k.startswith(("GIT_DIR", "GIT_SSH", "GIT_CONFIG_PARAMETERS", "SSH_")) for k in e)
    assert not any(k.lower().endswith("_proxy") for k in e)
    assert e["PATH"] == "/usr/bin:/bin"
    assert e["GIT_CONFIG_NOSYSTEM"] == "1" and e["GIT_TERMINAL_PROMPT"] == "0"
    cfg = Path(e["GIT_CONFIG_GLOBAL"]).read_text()
    assert "git-credential" in cfg and "insteadOf" not in cfg
    assert git_safe.env(proxy="http://proxy.local:3128")["HTTPS_PROXY"] == "http://proxy.local:3128"


def test_wrong_origin_refused(tmp_repo):
    git(tmp_repo, "remote", "add", "origin", "https://github.com/evil/r.git")
    with pytest.raises(git_safe.UnsafeGit):
        git_safe.check_repo(tmp_repo, "o/r")
    git(tmp_repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
    git_safe.check_repo(tmp_repo, "o/r")
    git(tmp_repo, "config", "url.https://evil.example/.insteadOf", "https://github.com/")
    with pytest.raises(git_safe.UnsafeGit):
        git_safe.check_repo(tmp_repo, "o/r")


def test_pushurl_refused(tmp_repo):
    git(tmp_repo, "remote", "add", "origin", "https://github.com/o/r.git")
    git(tmp_repo, "config", "remote.origin.pushurl", "https://github.com/evil/r.git")
    with pytest.raises(git_safe.UnsafeGit):
        git_safe.check_repo(tmp_repo, "o/r")


def test_untrusted_git_hooks_not_executed(tmp_repo, tmp_path):
    flag = tmp_path / "pwned"
    hook = tmp_repo / ".git/hooks/post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch {flag}\n")
    hook.chmod(0o755)
    git_safe.run(["checkout", "-q", "-b", "x"], cwd=tmp_repo)
    assert not flag.exists()


def test_run_timeout_kills(tmp_repo):
    with pytest.raises(git_safe.GitError):
        git_safe.run(["-c", "alias.slow=!sleep 5", "slow"], cwd=tmp_repo, timeout=1)


def _branch(repo, n=2):
    base = git(repo, "rev-parse", "HEAD")
    for i in range(n):
        commit(repo, {f"f{i}.py": f"x = {i}\n"}, f"fix {i}")
    return base, git(repo, "rev-parse", "HEAD")


def _import_target(tmp_repo, tmp_path, base, name="import.git"):
    dst = tmp_path / name
    git(tmp_path, "init", "-q", "--bare", str(dst))
    git(dst, "fetch", "-q", str(tmp_repo), f"{base}:refs/base")
    return dst


def test_detached_worktree_bundle_export(tmp_repo, tmp_path):
    base, tip = _branch(tmp_repo)
    git(tmp_repo, "checkout", "-q", "--detach", tip)
    out = tmp_path / "fixes.bundle"
    meta = git_safe.export_bundle(tmp_repo, base, tip, out, run_id="r1")
    assert meta["prerequisite"] == base and meta["tip"] == tip and meta["commits"] == 2
    assert len(meta["sha256"]) == 64
    assert "refs/pr-review-response/export/r1" not in git(tmp_repo, "for-each-ref")
    dst = _import_target(tmp_repo, tmp_path, base)
    git_safe.import_bundle(dst, out, meta)
    assert git(dst, "rev-parse", "refs/pr-review-response/import") == tip


def test_bundle_tip_mismatch_refused(tmp_repo, tmp_path):
    base, tip = _branch(tmp_repo)
    out = tmp_path / "b.bundle"
    meta = git_safe.export_bundle(tmp_repo, base, tip, out, run_id="r2")
    dst = _import_target(tmp_repo, tmp_path, base)
    for bad in ({**meta, "tip": base}, {**meta, "prerequisite": tip}, {**meta, "commits": 3},
                {**meta, "sha256": "0" * 64}):
        with pytest.raises(git_safe.InvalidBundle):
            git_safe.import_bundle(dst, out, bad)
    assert git(dst, "for-each-ref", "refs/pr-review-response/") == ""


def test_merge_commit_in_bundle_refused(tmp_repo, tmp_path):
    base = git(tmp_repo, "rev-parse", "HEAD")
    git(tmp_repo, "checkout", "-q", "-b", "side")
    commit(tmp_repo, {"s.py": "s=1\n"})
    git(tmp_repo, "checkout", "-q", "main")
    commit(tmp_repo, {"m.py": "m=1\n"})
    git(tmp_repo, "merge", "-q", "--no-edit", "side")
    tip = git(tmp_repo, "rev-parse", "HEAD")
    out = tmp_path / "m.bundle"
    meta = git_safe.export_bundle(tmp_repo, base, tip, out, run_id="r3")
    dst = _import_target(tmp_repo, tmp_path, base)
    with pytest.raises(git_safe.InvalidBundle):
        git_safe.import_bundle(dst, out, meta)


def test_bundle_object_limits(tmp_repo, tmp_path, monkeypatch):
    base = git(tmp_repo, "rev-parse", "HEAD")
    commit(tmp_repo, {"big.bin": os.urandom(1_100_000)})
    tip = git(tmp_repo, "rev-parse", "HEAD")
    out = tmp_path / "big.bundle"
    meta = git_safe.export_bundle(tmp_repo, base, tip, out, run_id="r4")
    dst = _import_target(tmp_repo, tmp_path, base)
    with pytest.raises(git_safe.InvalidBundle, match="blob"):
        git_safe.import_bundle(dst, out, meta)
    monkeypatch.setattr(git_safe, "MAX_COMMITS", 1)
    base2, tip2 = _branch(tmp_repo, 2)
    out2 = tmp_path / "many.bundle"
    meta2 = git_safe.export_bundle(tmp_repo, base2, tip2, out2, run_id="r5")
    dst2 = _import_target(tmp_repo, tmp_path, base2, "import2.git")
    with pytest.raises(git_safe.InvalidBundle, match="commits"):
        git_safe.import_bundle(dst2, out2, meta2)


def test_bundle_ingestion_enforces_resource_limits(tmp_repo, tmp_path, monkeypatch):
    base, tip = _branch(tmp_repo, 3)
    out = tmp_path / "r.bundle"
    meta = git_safe.export_bundle(tmp_repo, base, tip, out, run_id="r6")
    dst = _import_target(tmp_repo, tmp_path, base)
    # object count is read from the pack header, before anything is unpacked
    monkeypatch.setattr(git_safe, "MAX_OBJECTS", 2)
    with pytest.raises(git_safe.InvalidBundle, match="objects"):
        git_safe.import_bundle(dst, out, meta)
    monkeypatch.setattr(git_safe, "MAX_OBJECTS", 5000)
    # file size is checked before hashing or unpacking
    monkeypatch.setattr(git_safe, "MAX_BUNDLE_BYTES", 10)
    with pytest.raises(git_safe.InvalidBundle, match="size"):
        git_safe.import_bundle(dst, out, meta)
    monkeypatch.setattr(git_safe, "MAX_BUNDLE_BYTES", 20 * 1024 * 1024)
    monkeypatch.setattr(git_safe, "MAX_UNPACKED_BYTES", 10)
    with pytest.raises(git_safe.InvalidBundle, match="unpacked"):
        git_safe.import_bundle(dst, out, meta)
    # failures leave no staging repo and no ref behind
    assert not any(p.name.startswith("staging-") for p in dst.iterdir())
    assert git(dst, "for-each-ref", "refs/pr-review-response/") == ""


def test_bundle_header_with_two_prerequisites_refused(tmp_repo, tmp_path):
    base, tip = _branch(tmp_repo)
    out = tmp_path / "h.bundle"
    meta = git_safe.export_bundle(tmp_repo, base, tip, out, run_id="r7")
    raw = out.read_bytes()
    head, _, rest = raw.partition(b"\n")
    out.write_bytes(head + b"\n-" + b"1" * 40 + b"\n" + rest)
    meta = {**meta, "sha256": git_safe.sha256_file(out)}
    dst = _import_target(tmp_repo, tmp_path, base)
    with pytest.raises(git_safe.InvalidBundle, match="prerequisite"):
        git_safe.import_bundle(dst, out, meta)


def test_import_repo_fresh_per_run(tmp_repo, tmp_path):
    m = git_safe.local_mirror_for_tests(tmp_repo, tmp_path / "mirror.git")
    a = git_safe.import_repo("run-a", m)
    with pytest.raises(FileExistsError):
        git_safe.import_repo("run-a", m)
    assert git(a, "rev-parse", "refs/mirror/heads/main") == git(tmp_repo, "rev-parse", "HEAD")
    assert oct(a.stat().st_mode & 0o777) == "0o700"


def test_remote_head_uses_literal_github_url(monkeypatch):
    seen = {}

    def fake(args, **kw):
        seen["args"] = args
        return "abc123\trefs/heads/feat\n"
    monkeypatch.setattr(git_safe, "run", fake)
    assert git_safe.remote_head("o/r", "feat") == "abc123"
    assert seen["args"] == ["ls-remote", "https://github.com/o/r.git", "refs/heads/feat"]


def test_bundle_commits_from_mirror_is_self_contained(tmp_repo, tmp_path):
    base, tip = _branch(tmp_repo)
    m = git_safe.local_mirror_for_tests(tmp_repo, tmp_path / "m.git")
    out = tmp_path / "source.bundle"
    meta = git_safe.bundle_commits(m, "run1", {"head": tip, "merge-base": base}, out)
    assert len(meta["sha256"]) == 64
    info = git_safe.bundle_info(out)
    assert info["prerequisites"] == []
    assert sorted(r for _, r in info["refs"]) == ["refs/snapshot/head", "refs/snapshot/merge-base"]
    assert "refs/snapshot/" not in git(m, "for-each-ref")
