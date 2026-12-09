import os

import pytest

from conftest import commit, git

import guard

CFG = {"max_files": 20, "max_changed_lines": 400}


def fix(repo, files, item="rc-1", msg="fix", extra_trailer=""):
    for name, data in files.items():
        p = repo / name
        if data is None:
            git(repo, "rm", "-q", name)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    git(repo, "add", "-A")
    trailer = f"\n\nReview-Item: {item}" if item else ""
    git(repo, "commit", "-q", "--allow-empty", "-m", msg + trailer + extra_trailer)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def base(tmp_repo):
    commit(tmp_repo, {"tests/test_app.py": "def test_a(): pass\n", "run.py": "x = 1\n"})
    return tmp_repo, git(tmp_repo, "rev-parse", "HEAD")


def check(repo, b, approved=("rc-1", "rc-2"), cfg=CFG):
    return guard.check_commits(repo, b, git(repo, "rev-parse", "HEAD"), list(approved), cfg)


def test_clean_commits_ok(base):
    repo, b = base
    fix(repo, {"app.py": "print('safe')\n"})
    fix(repo, {"run.py": "x = 2\n"}, item="rc-2")
    assert check(repo, b) == {"status": "ok", "protected": [], "errors": []}


def test_intermediate_commit_protected_change_refused(base):
    repo, b = base
    fix(repo, {".github/workflows/ci.yml": "on: push\n"})
    fix(repo, {".github/workflows/ci.yml": None}, item="rc-2")  # net diff: nothing in .github
    res = check(repo, b)
    assert res["status"] == "needs_owner" and ".github/workflows/ci.yml" in res["protected"]


@pytest.mark.parametrize("path", ["web/package.json", "svc/a/requirements-dev.txt", "x/go.sum", "deep/Cargo.lock",
                                  "pkg/conftest.py", "Dockerfile.dev", "docker-compose.test.yaml", "AGENTS.md",
                                  ".claude/settings.json", "build/rules.mk", "sub/pyproject.toml"])
def test_nested_dependency_manifest_protected(base, path):
    repo, b = base
    fix(repo, {path: "x\n"})
    res = check(repo, b)
    assert res["status"] == "needs_owner" and res["protected"] == [path]


def test_submodule_change_refused(base):
    repo, b = base
    fix(repo, {".gitmodules": "[submodule \"x\"]\n\tpath = x\n\turl = https://example.com/x\n"})
    assert check(repo, b)["status"] == "refused"
    repo2, b2 = base
    git(repo, "reset", "-q", "--hard", b)
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{b},vendor/lib")
    git(repo, "commit", "-q", "-m", "gitlink\n\nReview-Item: rc-1")
    assert check(repo, b)["status"] == "refused"


def test_symlink_binary_exec_bit_and_test_deletion(base):
    repo, b = base
    (repo / "link").symlink_to("/etc/passwd")
    fix(repo, {})
    assert check(repo, b)["status"] == "refused"
    git(repo, "reset", "-q", "--hard", b)
    fix(repo, {"blob.bin": b"\x00\x01\x02binary"})
    assert check(repo, b)["status"] == "refused"
    git(repo, "reset", "-q", "--hard", b)
    os.chmod(repo / "run.py", 0o755)
    fix(repo, {})
    res = check(repo, b)
    assert res["status"] == "needs_owner" and res["protected"] == ["run.py"]
    git(repo, "reset", "-q", "--hard", b)
    fix(repo, {"tests/test_app.py": None})
    res = check(repo, b)
    assert res["status"] == "needs_owner" and res["protected"] == ["tests/test_app.py"]
    git(repo, "reset", "-q", "--hard", b)
    git(repo, "mv", "tests/test_app.py", "tests/renamed.py")
    fix(repo, {})
    assert "tests/test_app.py" in check(repo, b)["protected"]


def test_trailer_rules(base):
    repo, b = base
    fix(repo, {"a.py": "1\n"}, item=None)
    assert check(repo, b)["status"] == "refused"
    git(repo, "reset", "-q", "--hard", b)
    fix(repo, {"a.py": "1\n"}, item="rc-9")
    assert check(repo, b)["status"] == "refused"
    git(repo, "reset", "-q", "--hard", b)
    fix(repo, {"a.py": "1\n"}, extra_trailer="\nReview-Item: rc-2")
    assert check(repo, b)["status"] == "refused"


def test_merge_refused(base):
    repo, b = base
    git(repo, "checkout", "-q", "-b", "side")
    fix(repo, {"s.py": "1\n"})
    git(repo, "checkout", "-q", "main")
    fix(repo, {"m.py": "1\n"}, item="rc-2")
    git(repo, "merge", "-q", "--no-edit", "side")
    assert check(repo, b)["status"] == "refused"


def test_secret_and_large_blob_refused(base):
    repo, b = base
    fix(repo, {"cfg.py": "TOKEN = 'ghp_" + "a" * 30 + "'\n"})
    res = check(repo, b)
    assert res["status"] == "refused" and any("secret" in e for e in res["errors"])
    git(repo, "reset", "-q", "--hard", b)
    fix(repo, {"big.txt": ("y" * 99 + "\n") * 11000})
    assert check(repo, b, cfg={"max_files": 20, "max_changed_lines": 100000})["status"] == "refused"


def test_totals_over_limits_refused(base):
    repo, b = base
    fix(repo, {f"f{i}.py": "1\n" for i in range(3)})
    assert check(repo, b, cfg={"max_files": 2, "max_changed_lines": 400})["status"] == "refused"
    assert check(repo, b, cfg={"max_files": 20, "max_changed_lines": 2})["status"] == "refused"
