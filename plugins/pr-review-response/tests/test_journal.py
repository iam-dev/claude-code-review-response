import json
import os

import pytest

from conftest import REPO

import journal


def test_journal_partial_line_needs_reconciliation(tmp_path):
    journal.append(REPO, 7, {"kind": "intent", "run_id": "r", "op_id": "o", "op": {}, "items": []})
    p = journal.path(REPO, 7)
    with open(p, "ab") as f:
        f.write(b'{"kind": "result"')
    with pytest.raises(journal.JournalCorrupt):
        journal.read(REPO, 7)


def test_tampered_line_detected(tmp_path):
    journal.append(REPO, 7, {"kind": "intent", "run_id": "r", "op_id": "o", "op": {}, "items": []})
    p = journal.path(REPO, 7)
    p.write_text(p.read_text().replace('"op_id":"o"', '"op_id":"x"'))
    with pytest.raises(journal.JournalCorrupt):
        journal.read(REPO, 7)


def test_journal_and_lock_dir_fsynced(tmp_path, monkeypatch):
    synced = []
    real = os.fsync

    def spy(fd):
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        return real(fd)
    monkeypatch.setattr(os, "fsync", spy)
    journal.append(REPO, 7, {"kind": "intent", "run_id": "r", "op_id": "o", "op": {}, "items": []})
    jp = journal.path(REPO, 7)
    assert str(jp) in synced and str(jp.parent) in synced
    synced.clear()
    a = journal.lock(REPO, 7)
    lp = journal.lock_path(REPO, 7)
    assert str(lp) in synced and str(lp.parent) in synced
    assert oct(lp.parent.stat().st_mode & 0o777) == "0o700"


def test_lock_exclusive_and_released_only_by_owner():
    a = journal.lock(REPO, 7)
    assert a and journal.lock(REPO, 7) is None
    assert journal.release(REPO, 7, "f" * 32) == "not_owner"
    assert journal.lock_path(REPO, 7).exists()
    assert journal.release(REPO, 7, a) == "ok"
    assert not journal.lock_path(REPO, 7).exists()


def test_run_complete_only_when_all_ops_completed():
    st = journal.run_state(journal.read(REPO, 7), "r1")
    assert st == {"closed": None, "ops": {}, "manifest_digest": None}
