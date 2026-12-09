"""End-to-end-ish publisher scenario: real zone A collect (fake GitHub),
real zone B finalize (synthetic triage/verifier output), fake remote git."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from conftest import CODEX_ID, OWNER_ID, REPO, commit, git

import finalize
import git_safe
import respond_ctl
import respond_publish


class Crash(BaseException):
    """Simulates the publisher being killed."""


class FakeGitOps:
    """Remote = a dict of branch heads plus a local origin repo with the objects."""

    def __init__(self, origin: Path, fake_gh, tmp: Path):
        self.origin, self.gh, self.tmp = origin, fake_gh, tmp
        self.push_plan = []    # "ok" | "reject" | "lost" | "landed" | "crash_after" | "crash_before"
        self.pushes = []
        self.unreadable = False
        self.force_seen = False

    @property
    def remote(self):
        return self.gh.pr["head"]["sha"]

    def set_remote(self, sha):
        self.gh.pr["head"]["sha"] = sha

    def mirror(self, repo):
        m = self.tmp / "mirror.git"
        if not m.exists():
            git_safe.run(["init", "-q", "--bare", str(m)])
        git_safe.run(["fetch", "-q", str(self.origin), "+refs/heads/*:refs/heads/*"], cwd=m,
                     allow_file_protocol=True)
        return m

    def import_repo(self, tag, mirror):
        return git_safe.import_repo(tag, mirror)

    def import_bundle(self, repo, bundle, expected):
        return git_safe.import_bundle(repo, bundle, expected)

    def remote_head(self, repo, branch):
        if self.unreadable:
            raise git_safe.GitError("ls-remote failed")
        return self.remote

    def push(self, import_repo, repo, sha, branch, expected_old):
        args = ["push", f"https://github.com/{repo}.git", f"{sha}:refs/heads/{branch}"]
        self.pushes.append(args)
        if any(a.startswith("+") or a in ("-f", "--force", "--force-with-lease") for a in args):
            self.force_seen = True
        plan = self.push_plan.pop(0) if self.push_plan else "ok"
        if plan == "crash_before":
            raise Crash()
        if plan == "reject":
            return "rejected", "non-fast-forward"
        if plan == "lost":
            return "ambiguous", "connection reset"
        # fast-forward only
        if self.remote != expected_old:
            return "rejected", "non-fast-forward"
        git_safe.run(["fetch", "-q", str(import_repo), f"{sha}:refs/heads/fix-landed-{sha[:8]}"],
                     cwd=self.origin, allow_file_protocol=True)
        self.set_remote(sha)
        if plan == "crash_after":
            raise Crash()
        if plan == "landed":
            return "ambiguous", "timeout"
        return "ok", ""


def row(item_id, verdict="accept", **kw):
    r = {"item_id": item_id, "verdict": verdict, "evidence": [], "reason": None, "plan": "quote the host argument",
         "test_name": "test_host_quoted", "question": None, "relates_to": None, "complexity": "simple",
         "basis": None}
    r.update(kw)
    return r


@pytest.fixture
def pub(tmp_path, fake_gh, allowlist, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q")
    base = commit(origin, {"app.py": "def ping(host):\n    return host\n", "lib.py": "X = 1\n"}, "base")
    head = commit(origin, {"app.py": "import subprocess\ndef ping(host):\n    return subprocess.run(host, shell=True)\n"},
                  "pr head")
    git(origin, "branch", "-f", "feat/x", head)
    fake_gh.pr["head"]["sha"] = head
    fake_gh.pr["base"]["sha"] = base
    fake_gh.merge_base = base
    fake_gh.add_review(1, CODEX_ID, "", user_type="Bot")
    fake_gh.add_comment(101, CODEX_ID, 1, "**<sub><sub>![P1 Badge](https://img.shields.io/badge/P1-orange?style=flat)</sub></sub>  Shell injection",
                        path="app.py", line=3, commit=head)
    fake_gh.add_comment(102, CODEX_ID, 1, "**<sub><sub>![P3 Badge](https://img.shields.io/badge/P3-yellow?style=flat)</sub></sub>  Rename X",
                        path="lib.py", line=1, commit=head)
    fake_gh.add_issue_comment(201, CODEX_ID, "Consider documenting ping()")
    ops = FakeGitOps(origin, fake_gh, tmp_path)

    def source(repo, run_id, shas, out):
        return git_safe.bundle_commits(ops.mirror(repo), run_id, shas, out)

    def make(rows=None, results_fn=None, approval=None, fix_files=None, collect=True):
        res = respond_ctl.collect(REPO, 7, runner=fake_gh, source=source)
        assert res["status"] == "ok", res
        snap_dir = res["dir"]
        work = tmp_path / f"zb-{res['snapshot']['run_id'][:6]}"
        out = work / "out"
        out.mkdir(parents=True)
        for n in ("snapshot.json", "history.json"):
            (work / n).write_text((snap_dir / n).read_text())
        fixes = tmp_path / f"fixes-{res['snapshot']['run_id'][:6]}"
        git(tmp_path, "clone", "-q", str(origin), str(fixes))
        git(fixes, "checkout", "-q", "--detach", head)
        results = {}
        if fix_files is not False:
            for k, v in (fix_files or {"app.py": "import subprocess\ndef ping(host):\n    return subprocess.run(['ping', '--', host])\n"}).items():
                (fixes / k).write_text(v)
            git(fixes, "add", "-A")
            git(fixes, "commit", "-q", "-m", "fix rc-101\n\nReview-Item: rc-101")
            c1 = git(fixes, "rev-parse", "HEAD")
            results = {"rc-101": {"result": "fixed", "commit": c1}}
        rws = rows or [row("rc-101"), row("rc-102", "push_back", basis="yagni", reason="X is used by callers.",
                                          evidence=["lib.py:1"]),
                       row("ic-201", "escalate", reason="documentation scope is the owner's call")]
        if fix_files is False:
            rws = [r if r["item_id"] != "rc-101" else row("rc-101", "push_back", basis="incorrect",
                                                           reason="host is validated upstream.",
                                                           evidence=["app.py:2"]) for r in rws]
        (out / "triage-checked.json").write_text(json.dumps(
            {"state": "normal", "rows": rws, "fix_order": [r["item_id"] for r in rws if r["verdict"] == "accept"],
             "errors": []}))
        (out / "approval.json").write_text(json.dumps(approval or {"accepted": [], "skipped": []}))
        (out / "results.json").write_text(json.dumps(results))
        per = [{"item_id": i, "commit": r["commit"], "addresses_item": True, "unrelated_paths": [],
                "weakens_security": False, "weakens_tests": False, "adds_dependency": False,
                "evidence": ["app.py:3"]} for i, r in results.items()]
        (out / "verify.json").write_text(json.dumps({"per_item": per, "tip": [
            {"item_id": i, "still_addressed": True, "evidence": ["app.py:3"]} for i in results]}))
        (out / "baseline.json").write_text(json.dumps({"exit": 0}))
        fin = finalize.finalize(work, fixes, run_tests=lambda r, s: {"sha": s, "exit": 0, "timed_out": False,
                                                                       "tree_clean_after": True})
        assert fin["status"] in ("ready", "replies_only", "nothing_to_publish"), fin
        return {"snap_dir": snap_dir, "response": out / "response.json", "work": work, "fixes": fixes,
                "snapshot": json.loads((snap_dir / "snapshot.json").read_text()),
                "resp": json.loads((out / "response.json").read_text())}

    def publish(case, confirm=True, allow=(), **kw):
        first = respond_publish.publish(case["response"], case["snap_dir"], list(allow), None,
                                        runner=fake_gh, git_ops=ops, **kw)
        if not confirm or first["status"] != "manifest_ready":
            return first
        return respond_publish.publish(case["response"], case["snap_dir"], list(allow), first["digest"],
                                       runner=fake_gh, git_ops=ops, **kw)

    fake_gh.allow_writes = True
    return {"gh": fake_gh, "ops": ops, "make": make, "publish": publish, "origin": origin, "base": base,
            "head": head, "tmp": tmp_path}


def writes(fake):
    return [p for p in fake.posts]


def age_lock(repo=REPO, pr=7, minutes=20):
    import journal
    p = journal.lock_path(repo, pr)
    d = json.loads(p.read_text())
    d["created_at"] = int(time.time()) - minutes * 60
    d["pid"] = 999999999
    os.chmod(p, 0o600)
    p.write_text(json.dumps(d))
