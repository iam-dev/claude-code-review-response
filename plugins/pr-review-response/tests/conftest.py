"""Test helpers: puts scripts/ on sys.path; git repo fixtures."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN.parents[1]
UPSTREAM = Path(__file__).resolve().parent / "upstream_da4f093"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(PLUGIN / "scripts"))

GIT_ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def git(cwd, *args, env=None, check=True) -> str:
    e = {**os.environ, **GIT_ID, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, **(env or {})}
    r = subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd, env=e,
                       capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"git {args}: {r.stderr}")
    return r.stdout.strip()


def commit(repo: Path, files: dict, msg: str = "c") -> str:
    for name, data in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def tmp_repo(tmp_path, monkeypatch):
    """A work repo with one base commit; state dirs redirected under tmp_path."""
    monkeypatch.setenv("PRR_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PRR_DATA_DIR", str(tmp_path / "data"))
    repo = tmp_path / "work"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"app.py": "print('hi')\n"}, "base")
    return repo
