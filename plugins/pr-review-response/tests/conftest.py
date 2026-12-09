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


# ---------------------------------------------------------------- fake GitHub
import hashlib
import json
import re as _re
from urllib.parse import urlparse, parse_qs

import gh as _gh

REPO = "iam-dev/pilot"
OWNER_ID = 30754770          # PR author, publisher
CODEX_ID = 199175422
UNLISTED_ID = 555


def sha(n) -> str:
    return hashlib.sha1(str(n).encode()).hexdigest()


HEAD, BASE, MBASE = sha("head"), sha("base"), sha("mbase")


def respond_cfg(**over):
    r = {"authors": [OWNER_ID], "publisher_id": OWNER_ID,
         "reviewers": [{"id": CODEX_ID, "agent": "codex", "review_body": "ignore"}],
         "test_cmd": ["pytest", "-q"], "test_timeout_s": 600, "max_files": 20,
         "max_changed_lines": 400}
    r.update(over)
    return r


@pytest.fixture
def allowlist(tmp_path, monkeypatch):
    def write(entry=None, **respond_over):
        p = tmp_path / "allowlist.json"
        e = entry if entry is not None else {"forks": False, "respond": respond_cfg(**respond_over)}
        p.write_text(json.dumps({"repos": {REPO: e}}))
        monkeypatch.setenv("PR_SECURITY_REVIEW_ALLOWLIST", str(p))
        return p
    write()
    return write


class FakeGitHub:
    """In-memory double for the GET calls zone A makes (writes are refused)."""

    def __init__(self):
        self.calls = []
        self.user_id = OWNER_ID
        self.pr = {"number": 7, "state": "open", "user": {"id": OWNER_ID, "login": "iam-dev"},
                   "head": {"sha": HEAD, "ref": "feat/x", "repo": {"full_name": REPO}},
                   "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}}
        self.merge_base = MBASE
        self.reviews = []
        self.comments = []
        self.issue_comments = []
        self.refs = {}       # ref name -> tag sha
        self.tags = {}       # tag sha -> message
        self.on_call = None  # hook(path) for mid-collect changes
        self.allow_writes = False
        self.posts = []          # (path, body) of every write attempt
        self.post_plan = []      # per write: "ok" | "reject" | "ratelimit" | "lost" | "landed"
        self._next_id = 10_000_000

    # helpers to build state -------------------------------------------------
    def add_review(self, rid, user_id, body="", state="COMMENTED", commit=HEAD, user_type="User"):
        rv = {"id": rid, "user": {"id": user_id, "login": f"u{user_id}", "type": user_type},
              "body": body, "state": state, "commit_id": commit, "submitted_at": "2026-12-09T00:00:00Z"}
        self.reviews.append(rv)
        return rv

    def add_comment(self, cid, user_id, review_id, body, path="app.py", line=10, in_reply_to=None,
                    original_line=None, commit=HEAD, updated="2026-12-09T00:00:00Z"):
        c = {"id": cid, "user": {"id": user_id, "login": f"u{user_id}"}, "pull_request_review_id": review_id,
             "in_reply_to_id": in_reply_to, "path": path, "line": line,
             "original_line": original_line if original_line is not None else line,
             "commit_id": commit, "original_commit_id": commit, "body": body, "updated_at": updated}
        self.comments.append(c)
        return c

    def add_issue_comment(self, cid, user_id, body, updated="2026-12-09T00:00:00Z"):
        c = {"id": cid, "user": {"id": user_id, "login": f"u{user_id}"}, "body": body, "updated_at": updated}
        self.issue_comments.append(c)
        return c

    def add_record(self, k, payload):
        tag = sha(f"tag{k}")
        self.refs[f"refs/pr-security-review/pr-7/record-{k}"] = tag
        self.tags[tag] = json.dumps(payload)

    # runner -----------------------------------------------------------------
    def _write(self, args, stdin):
        if not self.allow_writes:
            raise AssertionError(f"unexpected write: {args}")
        method = args[args.index("-X") + 1]
        path = next(a for a in args if a.startswith("repos/"))
        body = json.loads(stdin or b"{}")
        self.posts.append((method, path, body))
        plan = self.post_plan.pop(0) if self.post_plan else "ok"
        if plan == "reject":
            raise _gh.GhError(422, "Validation Failed")
        if plan == "ratelimit":
            raise _gh.GhError(403, "API rate limit exceeded")
        if plan == "lost":
            raise _gh.AmbiguousError("timeout")
        self._next_id += 1
        cid = self._next_id
        user = {"id": self.user_id, "login": "iam-dev"}
        m = _re.match(rf"repos/{_re.escape(REPO)}/pulls/7/comments/(\d+)/replies$", path)
        if method == "POST" and m:
            root = next(c for c in self.comments if c["id"] == int(m.group(1)))
            c = {**root, "id": cid, "user": user, "in_reply_to_id": root["id"], "body": body["body"],
                 "pull_request_review_id": cid + 1, "updated_at": "2026-12-09T01:00:00Z"}
            self.comments.append(c)
        elif method == "POST" and path == f"repos/{REPO}/issues/7/comments":
            c = {"id": cid, "user": user, "body": body["body"], "updated_at": "2026-12-09T01:00:00Z"}
            self.issue_comments.append(c)
        else:
            raise AssertionError(f"write not allowed by the publisher contract: {method} {path}")
        if plan == "landed":
            raise _gh.AmbiguousError("timeout after the write landed")
        return json.dumps(c).encode()

    def __call__(self, args, stdin=None) -> bytes:
        if "-X" in args:
            return self._write(args, stdin)
        path = args[-1]
        self.calls.append(path)
        if self.on_call:
            self.on_call(path)
        u = urlparse(path)
        q = parse_qs(u.query)
        p = u.path
        page = int(q.get("page", ["1"])[0])
        per = int(q.get("per_page", ["100"])[0])

        def paged(items):
            return json.dumps(items[(page - 1) * per: page * per]).encode()
        if p == "user":
            return json.dumps({"id": self.user_id, "login": "iam-dev"}).encode()
        if p == f"repos/{REPO}/pulls/7":
            return json.dumps(self.pr).encode()
        if p.startswith(f"repos/{REPO}/compare/"):
            return json.dumps({"merge_base_commit": {"sha": self.merge_base}}).encode()
        if p == f"repos/{REPO}/pulls/7/reviews":
            return paged(self.reviews)
        m = _re.match(rf"repos/{_re.escape(REPO)}/pulls/comments/(\d+)$", p)
        if m:
            c = next((c for c in self.comments if c["id"] == int(m.group(1))), None)
            if c is None:
                raise _gh.GhError(404, "Not Found")
            return json.dumps(c).encode()
        if p == f"repos/{REPO}/pulls/7/comments":
            return paged(self.comments)
        if p == f"repos/{REPO}/issues/7/comments":
            return paged(self.issue_comments)
        if p.startswith(f"repos/{REPO}/git/matching-refs/"):
            pre = "refs/" + p.split("/git/matching-refs/", 1)[1]
            return json.dumps([{"ref": r, "object": {"sha": s, "type": "tag"}}
                               for r, s in sorted(self.refs.items()) if r.startswith(pre)]).encode()
        m = _re.match(rf"repos/{_re.escape(REPO)}/git/tags/([0-9a-f]+)$", p)
        if m and m.group(1) in self.tags:
            return json.dumps({"message": self.tags[m.group(1)]}).encode()
        raise _gh.GhError(404, f"fake: no route {path}")


@pytest.fixture
def fake_gh():
    return FakeGitHub()


SEC_RUN = "7b9f2cc4458a4d3ba4080ba938b1c673"


def security_review(fake, rid=6256363573, k=1, body_extra="", commit=HEAD, record=True):
    """A pr-security-review review shaped like the Task 0 fixture."""
    fx = json.loads((FIXTURES / "security_review_pr3.json").read_text())
    body = fx["review"]["body"].replace("### Security review 1/5", f"### Security review {k}/5")
    body = body.replace(f"run={SEC_RUN} k=1", f"run={SEC_RUN[:-1]}{k} k={k}")
    if body_extra:
        body = body.replace("\n\n<!-- pr-security-review", body_extra + "\n\n<!-- pr-security-review")
    fake.add_review(rid, OWNER_ID, body, commit=commit)
    c = fx["comments"][0]
    fake.add_comment(4853423966 + k, OWNER_ID, rid, c["body"], path=c["path"], line=c["line"], commit=commit)
    if record:
        fake.add_record(k, {"run_id": SEC_RUN[:-1] + str(k), "digest": "d", "review_id": rid,
                            "head_sha": commit, "merge_base_sha": MBASE, "k": k})
    return rid


@pytest.fixture
def fx_security_review(fake_gh, allowlist):
    security_review(fake_gh)
    return fake_gh


@pytest.fixture
def fx_codex_thread(fake_gh, allowlist):
    fx = json.loads((FIXTURES / "codex_thread.json").read_text())
    rv = fx["review"]
    fake_gh.add_review(rv["id"], CODEX_ID, rv["body"], user_type="Bot")
    for c in fx["comments"]:
        fake_gh.add_comment(c["id"], c["user"]["id"], c["pull_request_review_id"], c["body"],
                            path=c["path"], line=c["line"], in_reply_to=c["in_reply_to_id"])
    return fake_gh


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setenv("PRR_STATE_DIR", str(tmp_path / "state"))
    import journal as j
    return j


@pytest.fixture(autouse=True)
def _private_state(tmp_path, monkeypatch):
    """Never touch the owner's real state, mirrors or allowlist."""
    monkeypatch.setenv("PRR_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PRR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PR_SECURITY_REVIEW_ALLOWLIST", str(tmp_path / "no-allowlist.json"))
