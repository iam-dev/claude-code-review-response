"""Per-commit guard (zone B in finalize, re-run by the publisher on the real
imported commits). Every commit between base and tip is checked on its own,
so a protected change made and reverted inside the range is still seen.

status:
  ok           nothing protected, nothing refused
  needs_owner  protected paths touched: publishable only with the exact
               `--allow-protected PATH` set at G2
  refused      never publishable
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path, PurePosixPath
from typing import List

import git_safe
import secretscan

MAX_BLOB = 1024 * 1024
TRAILER_RE = re.compile(r"^Review-Item:\s*(\S+)\s*$", re.M)

PROTECTED_PREFIXES = (".github/", ".claude/")
PROTECTED_ROOT = {".mcp.json", "CLAUDE.md", "AGENTS.md", "REVIEW_GUIDELINES.md", ".gitattributes",
                  ".gitignore", "pytest.ini", "tox.ini", "noxfile.py"}
PROTECTED_ANY_DEPTH = ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
                       "requirements*.txt", "pyproject.toml", "poetry.lock", "uv.lock", "Pipfile*",
                       "setup.py", "setup.cfg", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "Gemfile*",
                       "conftest.py", "Makefile", "*.mk", "Justfile", "Dockerfile*", "docker-compose*.yml",
                       "docker-compose*.yaml", ".gitattributes", ".gitignore"]
TEST_FILE_GLOBS = ["test_*.py", "*_test.py", "*_test.go", "*.test.*", "*.spec.*"]


def is_protected(path: str) -> bool:
    name = PurePosixPath(path).name
    return (path.startswith(PROTECTED_PREFIXES) or path in PROTECTED_ROOT
            or any(fnmatch.fnmatchcase(name, g) for g in PROTECTED_ANY_DEPTH))


def is_test_file(path: str) -> bool:
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return any(fnmatch.fnmatchcase(name, g) for g in TEST_FILE_GLOBS) or \
        any(p in ("test", "tests", "__tests__", "spec") for p in parts[:-1])


def _changes(repo: Path, parent: str, sha: str):
    """[(old_mode, new_mode, old_blob, new_blob, status, path)] without rename detection."""
    raw = git_safe.run(["diff-tree", "-r", "-z", "--no-renames", "--no-commit-id", parent, sha], cwd=repo)
    tokens = raw.split("\0")
    out, i = [], 0
    while i < len(tokens) - 1:
        meta = tokens[i]
        if not meta.startswith(":"):
            break
        om, nm, ob, nb, st = meta[1:].split(" ")
        out.append((om, nm, ob, nb, st[0], tokens[i + 1]))
        i += 2
    return out


def _added_lines(repo: Path, parent: str, sha: str, path: str) -> List[str]:
    diff = git_safe.run(["diff", "--no-color", "--no-ext-diff", "-U0", parent, sha, "--", path], cwd=repo)
    return [ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]


def check_commits(repo: Path, base: str, tip: str, approved: List[str], cfg: dict) -> dict:
    errors: List[str] = []
    protected: List[str] = []
    files_touched = set()
    changed_lines = 0
    revs = git_safe.run(["rev-list", "--reverse", "--parents", f"{base}..{tip}"], cwd=repo).split("\n")
    revs = [r.split() for r in revs if r]
    prev = base
    for parts in revs:
        sha, parents = parts[0], parts[1:]
        short = sha[:12]
        if len(parents) != 1:
            errors.append(f"{short}: merge commits are not allowed")
            continue
        if parents[0] != prev:
            errors.append(f"{short}: history is not linear from the base")
        prev = sha
        msg = git_safe.run(["log", "-1", "--format=%B", sha], cwd=repo)
        trailers = TRAILER_RE.findall(msg)
        if len(trailers) != 1:
            errors.append(f"{short}: needs exactly one Review-Item trailer (found {len(trailers)})")
        elif trailers[0] not in approved:
            errors.append(f"{short}: Review-Item {trailers[0]} is not an approved accepted item")
        for om, nm, ob, nb, st, path in _changes(repo, parents[0], sha):
            files_touched.add(path)
            if path == ".gitmodules" or nm == "160000" or om == "160000":
                errors.append(f"{short}: submodule change {path}")
                continue
            if nm == "120000":
                errors.append(f"{short}: symlink {path}")
                continue
            if st == "D":
                if is_test_file(path) and path not in protected:
                    protected.append(path)
                if is_protected(path) and path not in protected:
                    protected.append(path)
                continue
            if is_protected(path) and path not in protected:
                protected.append(path)
            if om in ("100644", "100755") and nm in ("100644", "100755") and om != nm and path not in protected:
                protected.append(path)
            if st == "A" and nm == "100755" and path not in protected:
                protected.append(path)
            size = int(git_safe.run(["cat-file", "-s", nb], cwd=repo).strip())
            if size > MAX_BLOB:
                errors.append(f"{short}: {path} is {size} bytes, over {MAX_BLOB}")
                continue
            data = git_safe.run(["cat-file", "blob", nb], cwd=repo, text=False)
            if b"\0" in data[:8000]:
                errors.append(f"{short}: binary file {path}")
                continue
            added = _added_lines(repo, parents[0], sha, path)
            changed_lines += len(added)
            if any(secretscan.contains_secret(ln) for ln in added):
                errors.append(f"{short}: secret pattern in {path}")
        stat = git_safe.run(["diff", "--numstat", parents[0], sha], cwd=repo)
        for ln in stat.splitlines():
            d = ln.split("\t")[1]
            if d.isdigit():
                changed_lines += int(d)
    if len(files_touched) > cfg["max_files"]:
        errors.append(f"{len(files_touched)} files changed, over {cfg['max_files']}")
    if changed_lines > cfg["max_changed_lines"]:
        errors.append(f"{changed_lines} lines changed, over {cfg['max_changed_lines']}")
    if revs and prev != tip:
        errors.append("history does not end at the tip")
    status = "refused" if errors else "needs_owner" if protected else "ok"
    return {"status": status, "protected": sorted(protected), "errors": errors}
