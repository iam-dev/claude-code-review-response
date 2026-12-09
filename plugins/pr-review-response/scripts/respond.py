"""Zone B CLI (isolated environment, no GitHub credentials).

  python3 respond.py import SNAPSHOT_DIR WORK_DIR
  python3 respond.py check-triage WORK_DIR

Later tasks add: baseline, start-fixes, test, finalize.

WORK_DIR layout:
  snapshot.json, history.json, items/   copies of the zone A snapshot
  repo.git/                             bare repo from source.bundle
  src/                                  head tree, read-only; symlinks and
                                        submodules listed in src_manifest.json,
                                        not materialised
  out/                                  agent outputs (triage.json, ...)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import git_safe  # noqa: E402
import snapshot as snap_mod  # noqa: E402
import triage  # noqa: E402


def load_snapshot(d: Path) -> dict:
    s = json.loads((d / "snapshot.json").read_text())
    want = s.get("digest")
    body = {k: v for k, v in s.items() if k != "digest"}
    if want != snap_mod.sha256(snap_mod.canon(body)):
        raise ValueError("snapshot digest mismatch")
    return s


def _readonly(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for f in filenames:
            p = Path(dirpath) / f
            os.chmod(p, p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        os.chmod(dirpath, 0o555)


def import_snapshot(snapshot_dir: Path, work: Path) -> dict:
    try:
        s = load_snapshot(snapshot_dir)
    except (ValueError, OSError) as exc:
        return {"status": "invalid_snapshot", "error": str(exc)}
    bundle = snapshot_dir / "source.bundle"
    if git_safe.sha256_file(bundle) != s.get("source_bundle_sha256"):
        return {"status": "invalid_snapshot", "error": "source.bundle sha256 mismatch"}
    work.mkdir(parents=True, exist_ok=False, mode=0o700)
    for name in ("snapshot.json", "history.json"):
        shutil.copyfile(snapshot_dir / name, work / name)
    shutil.copytree(snapshot_dir / "items", work / "items")
    (work / "out").mkdir(mode=0o700)
    repo = work / "repo.git"
    copy = work / "source.bundle"
    shutil.copyfile(bundle, copy)
    git_safe.run(["init", "-q", "--bare", str(repo)])
    git_safe.run(["fetch", "-q", str(copy), "refs/snapshot/*:refs/snapshot/*"], cwd=repo,
                 allow_file_protocol=True, extra_config=["transfer.fsckObjects=true"])
    for ref, want in (("head", s["head_sha"]), ("merge-base", s["merge_base_sha"])):
        got = git_safe.run(["rev-parse", f"refs/snapshot/{ref}"], cwd=repo).strip()
        if got != want:
            return {"status": "invalid_snapshot", "error": f"bundle {ref} is {got}, expected {want}"}
    src = work / "src"
    src.mkdir()
    listing = git_safe.run(["ls-tree", "-r", "-z", "--full-tree", s["head_sha"]], cwd=repo)
    manifest = {"head_sha": s["head_sha"], "symlinks": [], "submodules": [], "files": 0}
    for entry in filter(None, listing.split("\0")):
        meta, _, path = entry.partition("\t")
        mode, kind, obj = meta.split()
        if path.startswith("/") or ".." in path.split("/"):
            return {"status": "invalid_snapshot", "error": f"bad path in tree: {path!r}"}
        if mode == "120000":
            manifest["symlinks"].append(path)
            continue
        if mode == "160000":
            manifest["submodules"].append(path)
            continue
        dst = src / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(git_safe.run(["cat-file", "blob", obj], cwd=repo, text=False))
        os.chmod(dst, 0o555 if mode == "100755" else 0o444)
        manifest["files"] += 1
    _readonly(src)
    (work / "src_manifest.json").write_text(json.dumps(manifest, indent=2))
    return {"status": "ok", "work": str(work), "items": len(s["items"]), **manifest}


def check_triage_cmd(work: Path) -> dict:
    s = json.loads((work / "snapshot.json").read_text())
    hist = json.loads((work / "history.json").read_text() or "{}")
    rows = json.loads((work / "out/triage.json").read_text())
    if isinstance(rows, dict):
        rows = rows.get("items", [])
    res = triage.check(rows, s, hist, repo=work / "repo.git", head_sha=s["head_sha"])
    (work / "out/triage-checked.json").write_text(json.dumps(res, indent=2))
    return res


def _table(res: dict, s: dict) -> str:
    items = {it["item_id"]: it for it in s["items"]}
    lines = ["| item | agent | label | verdict | note |", "|---|---|---|---|---|"]
    for r in res["rows"]:
        it = items[r["item_id"]]
        note = (r.get("reason") or r.get("plan") or r.get("question") or "").replace("|", "\\|")[:120]
        lines.append(f"| {r['item_id']} | {it['agent']} | {it['label']} | {r['verdict']}"
                     f"{' (forced)' if r.get('forced') else ''} | {note} |")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="respond.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("import")
    i.add_argument("snapshot_dir", type=Path)
    i.add_argument("work", type=Path)
    c = sub.add_parser("check-triage")
    c.add_argument("work", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "import":
        res = import_snapshot(a.snapshot_dir, a.work)
        print(json.dumps(res, indent=2))
        return 0 if res["status"] == "ok" else 3
    res = check_triage_cmd(a.work)
    s = json.loads((a.work / "snapshot.json").read_text())
    print(_table(res, s))
    print(json.dumps({"state": res["state"], "fix_order": res["fix_order"], "errors": res["errors"]}, indent=2))
    return 0 if not res["errors"] else 3


if __name__ == "__main__":
    sys.exit(main())
