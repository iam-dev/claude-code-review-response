"""Safe git for zones A and C (and the zone B bundle export).

Every git call:
  - runs with a sanitised environment (`env()`): inherited GIT_*, SSH_* and
    *_proxy variables dropped, PATH reset, system config off, a publisher-owned
    global config holding only the gh credential helper, no terminal prompts;
  - adds `-c core.hooksPath=<empty dir> -c protocol.file.allow=never
    -c core.fsmonitor=false`, so repository hooks and fsmonitor never run;
  - has a timeout, capped output, and runs in its own process group, which is
    killed on timeout.

Bundles from zone B are untrusted. `import_bundle` checks size, hash and
header before anything is unpacked, reads the object count from the pack
header, unpacks into a disposable staging repo with a file-size rlimit and
transfer.fsckObjects, checks object sizes, linear ancestry and commit count,
and only then fetches the tip into the import repo. Any failure deletes the
staging repo and raises InvalidBundle.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import re
import resource
import shutil
import signal
import subprocess
import uuid
from pathlib import Path
from typing import List, Optional

DEFAULT_TIMEOUT = 300
MAX_OUTPUT = 64 * 1024 * 1024
MAX_BUNDLE_BYTES = 20 * 1024 * 1024
MAX_OBJECTS = 5000
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_BLOB_BYTES = 1024 * 1024
MAX_COMMITS = 30
SAFE_PATH = "/usr/bin:/bin"
IMPORT_REF = "refs/pr-review-response/import"
SHA_RE = re.compile(r"[0-9a-f]{40}")
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")


class GitError(Exception):
    pass


class UnsafeGit(Exception):
    pass


class InvalidBundle(Exception):
    pass


def state_dir() -> Path:
    env = os.environ.get("PRR_STATE_DIR")
    return Path(env) if env else Path.home() / ".local/state/pr-review-response"


def data_dir() -> Path:
    env = os.environ.get("PRR_DATA_DIR")
    return Path(env) if env else Path.home() / ".local/share/pr-review-response"


def private_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(p, 0o700)
    return p


def github_url(repo: str) -> str:
    if not REPO_RE.fullmatch(repo):
        raise UnsafeGit(f"bad repo name {repo!r}")
    return f"https://github.com/{repo}.git"


def _gh_path() -> str:
    return shutil.which("gh") or "gh"


def _publisher_config() -> Path:
    d = private_dir(state_dir() / "git")
    cfg = d / "gitconfig"
    text = f"[credential]\n\thelper = !{_gh_path()} auth git-credential\n"
    if not cfg.exists() or cfg.read_text() != text:
        tmp = d / f".gitconfig.{uuid.uuid4().hex}"
        tmp.write_text(text)
        os.replace(tmp, cfg)
    return cfg


def _empty_hooks() -> Path:
    d = private_dir(state_dir() / "git" / "empty-hooks")
    for child in d.iterdir():
        raise UnsafeGit(f"empty hooks dir is not empty: {child}")
    return d


def env(proxy: Optional[str] = None) -> dict:
    out = {}
    for k, v in os.environ.items():
        if k.startswith(("GIT_", "SSH_")) or k.lower().endswith("_proxy") or k == "PATH":
            continue
        out[k] = v
    out.update({"PATH": SAFE_PATH, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(_publisher_config()), "GIT_TERMINAL_PROMPT": "0"})
    if proxy:
        out["HTTPS_PROXY"] = proxy
    return out


def _limit_files(max_bytes: Optional[int]):
    def pre():
        if max_bytes:
            resource.setrlimit(resource.RLIMIT_FSIZE, (max_bytes, max_bytes))
    return pre


def run(args: List[str], cwd: Optional[Path] = None, timeout: int = DEFAULT_TIMEOUT,
        input: Optional[bytes] = None, proxy: Optional[str] = None, check: bool = True,
        allow_file_protocol: bool = False, max_file_bytes: Optional[int] = None,
        extra_config: Optional[List[str]] = None, text: bool = True):
    """Run git safely. Returns stdout (str, or bytes with text=False)."""
    cfg = ["-c", f"core.hooksPath={_empty_hooks()}",
           "-c", f"protocol.file.allow={'always' if allow_file_protocol else 'never'}",
           "-c", "core.fsmonitor=false"]
    for c in extra_config or []:
        cfg += ["-c", c]
    cmd = ["/usr/bin/git", *cfg, *args]
    proc = subprocess.Popen(cmd, cwd=cwd, env=env(proxy), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                            preexec_fn=_limit_files(max_file_bytes))
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise GitError(f"git {' '.join(args[:3])}: timeout after {timeout}s")
    if len(out) > MAX_OUTPUT:
        raise GitError(f"git {' '.join(args[:3])}: output over {MAX_OUTPUT} bytes")
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])}: exit {proc.returncode}: {err.decode('utf-8', 'replace')[:500]}")
    return out.decode("utf-8", "replace") if text else out


def check_repo(path: Path, repo: str) -> None:
    """Refuse URL rewriting, push URLs, and an origin other than the GitHub URL."""
    listing = run(["config", "--show-origin", "--list"], cwd=path)
    for line in listing.splitlines():
        key = line.split("\t", 1)[-1].split("=", 1)[0].lower()
        if key.endswith((".insteadof", ".pushinsteadof", ".pushurl")):
            raise UnsafeGit(f"refusing git config: {line}")
    origin = run(["config", "--get", "remote.origin.url"], cwd=path, check=False).strip()
    if origin and origin != github_url(repo):
        raise UnsafeGit(f"origin is {origin!r}, expected {github_url(repo)!r}")


@contextlib.contextmanager
def mirror_lock(mirror_path: Path):
    locks = private_dir(state_dir() / "locks")
    with open(locks / f"{mirror_path.name}.mirror.lock", "a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


def mirror(repo: str, *, url: Optional[str] = None, proxy: Optional[str] = None,
           allow_file_protocol: bool = False) -> Path:
    """Fetch the per-repo mirror under its own lock; returns its path."""
    github_url(repo)
    owner, name = repo.split("/", 1)
    root = private_dir(data_dir() / "mirrors")
    path = root / f"{owner}__{name}.git"
    with mirror_lock(path):
        src = url or github_url(repo)
        if not path.exists():
            run(["init", "-q", "--bare", str(path)])
            os.chmod(path, 0o700)
        check_repo(path, repo)
        run(["fetch", "-q", "--prune", src, "+refs/heads/*:refs/heads/*", "+refs/pull/*:refs/pull/*"],
            cwd=path, proxy=proxy, allow_file_protocol=allow_file_protocol)
    return path


def local_mirror_for_tests(src: Path, dst: Path) -> Path:
    """A mirror of a local repo (tests only; production mirrors use GitHub)."""
    run(["init", "-q", "--bare", str(dst)])
    run(["fetch", "-q", str(src), "+refs/heads/*:refs/heads/*"], cwd=dst, allow_file_protocol=True)
    return dst


def import_repo(run_id: str, mirror_path: Path) -> Path:
    """A fresh bare repo for this run, seeded from the mirror (trusted, local)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise UnsafeGit("bad run_id")
    root = private_dir(state_dir() / "imports")
    path = root / f"{run_id}.git"
    os.mkdir(path, 0o700)  # FileExistsError if reused
    run(["init", "-q", "--bare", str(path)])
    run(["fetch", "-q", str(mirror_path), "+refs/*:refs/mirror/*"], cwd=path, allow_file_protocol=True)
    return path


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_header(raw: bytes):
    """(prerequisites, refs, pack_offset) of a v2/v3 bundle."""
    end = raw.find(b"\n\n")
    if end < 0 or end > 64 * 1024:
        raise InvalidBundle("bundle header missing or too large")
    lines = raw[:end].decode("utf-8", "strict").split("\n")
    if lines[0] not in ("# v2 git bundle", "# v3 git bundle"):
        raise InvalidBundle("not a git bundle")
    prereqs, refs = [], []
    for line in lines[1:]:
        if line.startswith("@"):
            if line not in ("@object-format=sha1",):
                raise InvalidBundle(f"unsupported bundle capability {line!r}")
        elif line.startswith("-"):
            sha = line[1:].split(" ", 1)[0]
            if not SHA_RE.fullmatch(sha):
                raise InvalidBundle("bad prerequisite")
            prereqs.append(sha)
        else:
            sha, _, ref = line.partition(" ")
            if not SHA_RE.fullmatch(sha) or not ref:
                raise InvalidBundle("bad bundle ref line")
            refs.append((sha, ref))
    return prereqs, refs, end + 2


def bundle_info(path: Path) -> dict:
    raw = path.read_bytes()
    prereqs, refs, off = _parse_header(raw)
    pack = raw[off:off + 12]
    if len(pack) < 12 or pack[:4] != b"PACK":
        raise InvalidBundle("bundle has no pack")
    return {"prerequisites": prereqs, "refs": refs, "objects": int.from_bytes(pack[8:12], "big")}


def export_bundle(repo: Path, base: str, tip: str, out: Path, run_id: Optional[str] = None) -> dict:
    """Bundle base..tip from a (possibly detached) worktree via a temporary ref."""
    run_id = run_id or uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise UnsafeGit("bad run_id")
    ref = f"refs/pr-review-response/export/{run_id}"
    base = run(["rev-parse", "--verify", f"{base}^{{commit}}"], cwd=repo).strip()
    tip = run(["rev-parse", "--verify", f"{tip}^{{commit}}"], cwd=repo).strip()
    run(["update-ref", ref, tip], cwd=repo)
    try:
        run(["bundle", "create", "-q", str(out), ref, f"^{base}"], cwd=repo)
    finally:
        run(["update-ref", "-d", ref], cwd=repo, check=False)
    commits = int(run(["rev-list", "--count", f"{base}..{tip}"], cwd=repo).strip())
    return {"sha256": sha256_file(out), "prerequisite": base, "tip": tip, "commits": commits}


def bundle_commits(mirror_path: Path, run_id: str, shas: dict, out: Path) -> dict:
    """Self-contained bundle (zone A source.bundle) of the given commits, as
    refs/snapshot/<name>. Temporary refs live only under the mirror lock."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise UnsafeGit("bad run_id")
    with mirror_lock(mirror_path):
        tmp = {}
        try:
            for name, sha in shas.items():
                if not re.fullmatch(r"[a-z-]{1,32}", name) or not SHA_RE.fullmatch(sha):
                    raise UnsafeGit(f"bad snapshot ref {name}={sha}")
                tmp[name] = f"refs/snapshot/{name}"
                run(["update-ref", tmp[name], sha], cwd=mirror_path)
            run(["bundle", "create", "-q", str(out), *tmp.values()], cwd=mirror_path)
        finally:
            for ref in tmp.values():
                run(["update-ref", "-d", ref], cwd=mirror_path, check=False)
    return {"sha256": sha256_file(out)}


def import_bundle(repo: Path, bundle: Path, expected: dict) -> None:
    """Verify an untrusted bundle against `expected` and fetch its tip into
    `repo` at IMPORT_REF. Raises InvalidBundle; leaves nothing behind on failure."""
    size = bundle.stat().st_size
    if size > MAX_BUNDLE_BYTES:
        raise InvalidBundle(f"bundle size {size} over {MAX_BUNDLE_BYTES}")
    staging = repo / f"staging-{uuid.uuid4().hex}"
    os.mkdir(staging, 0o700)
    try:
        copy = staging / "in.bundle"
        shutil.copyfile(bundle, copy, follow_symlinks=False)
        if copy.stat().st_size != size or sha256_file(copy) != expected.get("sha256"):
            raise InvalidBundle("bundle sha256 mismatch")
        info = bundle_info(copy)
        base, tip = expected.get("prerequisite"), expected.get("tip")
        if info["prerequisites"] != [base]:
            raise InvalidBundle("bundle must have exactly one prerequisite, the base")
        if len(info["refs"]) != 1 or info["refs"][0][0] != tip:
            raise InvalidBundle("bundle must carry exactly one ref, the expected tip")
        if info["objects"] > MAX_OBJECTS:
            raise InvalidBundle(f"bundle has {info['objects']} objects, over {MAX_OBJECTS}")
        st = staging / "repo.git"
        run(["init", "-q", "--bare", str(st)])
        (st / "objects/info/alternates").write_text(str((repo / "objects").resolve()) + "\n")
        run(["bundle", "verify", "-q", str(copy)], cwd=st)
        run(["fetch", "-q", str(copy), f"{info['refs'][0][1]}:refs/staged"], cwd=st,
            max_file_bytes=MAX_BUNDLE_BYTES + (1 << 20), allow_file_protocol=True,
            extra_config=["transfer.fsckObjects=true", "fetch.unpackLimit=1"])
        if run(["rev-parse", "refs/staged"], cwd=st).strip() != tip:
            raise InvalidBundle("bundle tip mismatch")
        _check_history(st, base, tip, expected)
        _check_objects(st, base, tip)
        run(["fetch", "-q", str(copy), f"{info['refs'][0][1]}:{IMPORT_REF}"], cwd=repo,
            max_file_bytes=MAX_BUNDLE_BYTES + (1 << 20), allow_file_protocol=True,
            extra_config=["transfer.fsckObjects=true", "fetch.unpackLimit=1"])
    except GitError as exc:
        raise InvalidBundle(str(exc)) from exc
    except UnicodeDecodeError as exc:
        raise InvalidBundle("bundle header is not UTF-8") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _check_history(st: Path, base: str, tip: str, expected: dict) -> None:
    lines = run(["rev-list", "--parents", f"{base}..{tip}"], cwd=st).split("\n")
    lines = [ln for ln in lines if ln]
    if len(lines) > MAX_COMMITS:
        raise InvalidBundle(f"{len(lines)} commits, over {MAX_COMMITS}")
    if len(lines) != expected.get("commits"):
        raise InvalidBundle("commit count mismatch")
    want = tip
    for ln in lines:  # newest first; must be a single first-parent chain to base
        parts = ln.split()
        if parts[0] != want or len(parts) != 2:
            raise InvalidBundle("history is not linear")
        want = parts[1]
    if want != base:
        raise InvalidBundle("history does not start at the base")


def _check_objects(st: Path, base: str, tip: str) -> None:
    objs = run(["rev-list", "--objects", f"{base}..{tip}"], cwd=st)
    ids = "\n".join(ln.split(" ", 1)[0] for ln in objs.splitlines() if ln) + "\n"
    if len(ids.split()) > MAX_OBJECTS:
        raise InvalidBundle(f"over {MAX_OBJECTS} objects")
    sizes = run(["cat-file", "--batch-check=%(objecttype) %(objectsize)"], cwd=st, input=ids.encode())
    total = 0
    for ln in sizes.splitlines():
        kind, _, n = ln.partition(" ")
        if kind == "missing" or not n.isdigit():
            raise InvalidBundle("object missing after fetch")
        total += int(n)
        if kind == "blob" and int(n) > MAX_BLOB_BYTES:
            raise InvalidBundle(f"blob of {n} bytes over {MAX_BLOB_BYTES}")
    if total > MAX_UNPACKED_BYTES:
        raise InvalidBundle(f"unpacked size {total} over {MAX_UNPACKED_BYTES}")


def remote_head(repo: str, branch: str, proxy: Optional[str] = None) -> Optional[str]:
    """Branch head on GitHub via `git ls-remote` on the literal URL."""
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,255}", branch) or ".." in branch:
        raise UnsafeGit(f"bad branch {branch!r}")
    out = run(["ls-remote", github_url(repo), f"refs/heads/{branch}"], timeout=60, proxy=proxy)
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}":
            return sha
    return None
