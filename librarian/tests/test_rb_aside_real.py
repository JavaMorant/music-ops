"""Setting a duplicate aside (edits 6 and 7) and undoing it on a COPY of a real Rekordbox
database (W16): run only when LIBRARIAN_RB_FIXTURE names one, skipped otherwise.

Two rows are picked by query: a track in two or more playlists (the copy set aside)
and another track sharing one of those playlists (the copy that stays), so one
place moves in place and one is removed. Their rows are pointed at small stand-in
files in a temp library on the copy first. No value from the database appears here or
in assertion text: rows are compared by hash or count.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders, fake_probes, make_file  # noqa: F401

from librarian import rb_db
from librarian.engine import apply_plan, undo_run
from librarian.journal import UNDONE
from librarian.model import QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MovePlaces, edit_to_dict, fold

FIXTURE = Path(os.environ.get("LIBRARIAN_RB_FIXTURE", "/nonexistent"))
pytestmark = pytest.mark.skipif(not FIXTURE.is_file(), reason="LIBRARIAN_RB_FIXTURE not set")


@pytest.fixture
def live(tmp_path: Path) -> Path:
    sig = (FIXTURE.stat().st_size, FIXTURE.stat().st_mtime_ns)
    folder = tmp_path / "rb"
    folder.mkdir()
    shutil.copyfile(FIXTURE, folder / "master.db")
    os.chmod(folder / "master.db", 0o644)
    yield folder / "master.db"
    assert (FIXTURE.stat().st_size, FIXTURE.stat().st_mtime_ns) == sig, "the read-only master changed"


def _write(path: Path, statements) -> None:
    """Plain SQL writes to the COPY (standing in for Rekordbox itself)."""
    import sqlcipher3

    con = sqlcipher3.connect(str(path))
    con.execute(f"PRAGMA key = '{rb_db._key()}'")
    try:
        for statement, params in statements:
            con.execute(statement, params)
        con.commit()
    finally:
        con.close()


def _h(rows) -> str:
    return hashlib.sha256(repr(sorted(rows, key=repr)).encode()).hexdigest()


def test_real_set_aside_then_undo(live, tmp_path):
    lib = tmp_path / "lib"
    with rb_db.snapshot(live) as snap:
        q = snap.query
        paths: dict[str, list] = {}
        for cid, fp in q("SELECT ID, FolderPath FROM djmdContent WHERE FolderPath IS NOT NULL"):
            paths.setdefault(fold(fp), []).append(str(cid))
        single = {ids[0] for ids in paths.values() if len(ids) == 1}
        lists: dict[str, set] = {}
        for pid, cid in q("SELECT PlaylistID, ContentID FROM djmdSongPlaylist"):
            lists.setdefault(str(cid), set()).add(str(pid))
        drop = next(c for c in sorted(lists, key=str) if c in single and len(lists[c]) >= 2)
        shared = sorted(lists[drop])[0]
        keep = next(c for c in sorted(lists, key=str) if c != drop and c in single and shared in lists[c]
                    and not lists[c] >= lists[drop])  # shares one playlist, not all: both modes happen
        side = {t: _h(q(f'SELECT * FROM "{t}"')) for t in rb_db.NEVER_CHANGED}
        entries = _h(q("SELECT ID, PlaylistID, ContentID, TrackNo FROM djmdSongPlaylist"))
        n_entries = q("SELECT count(*) FROM djmdSongPlaylist")[0][0]
        stats = q("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = ?", (keep,))[0]
    keep_file = make_file(lib / "House" / "keep.mp3", b"k" * 2000)
    drop_file = make_file(lib / "Old" / "copy.mp3", b"d" * 2000)
    _write(live, [("UPDATE djmdContent SET FolderPath = ?, FileNameL = ? WHERE ID = ?",
                   (str(keep_file), keep_file.name, keep)),
                  ("UPDATE djmdContent SET FolderPath = ?, FileNameL = ? WHERE ID = ?",
                   (str(drop_file), drop_file.name, drop))])
    with rb_db.snapshot(live) as snap:
        paths_before = _h(snap.query("SELECT ID, FolderPath FROM djmdContent"))
    dest = lib / "_quarantine" / "copy.mp3"
    plan = Plan(library_root=lib, actions=[Action(QUARANTINE, drop_file, dest, "a true copy")], rekordbox_db=True,
                rb_edits=[edit_to_dict(MovePlaces(str(dest), str(keep_file))),
                          edit_to_dict(MergeStats([str(dest)], str(keep_file)))])
    runs = db_runs_dir(lib)
    j = apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())
    modes = [r["mode"] for r in j.rekordbox_db["edits"] if r["type"] == "repoint"]
    assert "removed" in modes and "in_place" in modes
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert {t: _h(q(f'SELECT * FROM "{t}"')) for t in rb_db.NEVER_CHANGED} == side
        assert q("SELECT count(*) FROM djmdSongPlaylist WHERE ContentID = ?", (drop,))[0][0] == 0
        assert q("SELECT count(*) FROM djmdSongPlaylist")[0][0] == n_entries - modes.count("removed")
        assert {str(p) for (p,) in q("SELECT PlaylistID FROM djmdSongPlaylist WHERE ContentID = ?", (keep,))} \
            == lists[keep] | lists[drop]
        assert q("SELECT FolderPath FROM djmdContent WHERE ID = ?", (drop,))[0][0] == str(dest)
    u = undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert u.status == UNDONE and drop_file.exists() and not dest.exists()
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert _h(q("SELECT ID, PlaylistID, ContentID, TrackNo FROM djmdSongPlaylist")) == entries
        assert {t: _h(q(f'SELECT * FROM "{t}"')) for t in rb_db.NEVER_CHANGED} == side
        assert q("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = ?", (keep,))[0] == stats
        assert _h(q("SELECT ID, FolderPath FROM djmdContent")) == paths_before
