"""The engine's database run and logical undo on a COPY of a real Rekordbox database
(W16): run only when LIBRARIAN_RB_FIXTURE names one, skipped otherwise.

The first run's shape, on a copy: one cued track's file moves (a small stand-in
file in a temp library; its row is pointed there on the copy first) and is
relinked; a new row is added, given a Genre, and both go into "Librarian test".
Then a simulated Rekordbox session, then undo. No value from the database appears
here or in assertion text: rows are picked by query and compared by hash or count.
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
from librarian.journal import REVERTED, UNDONE
from librarian.model import MOVE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import AddToPlaylist, AddTrack, CreatePlaylist, SetGenre, edit_to_dict, fold

FIXTURE = Path(os.environ.get("LIBRARIAN_RB_FIXTURE", "/nonexistent"))
pytestmark = pytest.mark.skipif(not FIXTURE.is_file(), reason="LIBRARIAN_RB_FIXTURE not set")


@pytest.fixture
def live(tmp_path: Path) -> Path:
    sig = (FIXTURE.stat().st_size, FIXTURE.stat().st_mtime_ns)
    folder = tmp_path / "rb"
    folder.mkdir()
    shutil.copyfile(FIXTURE, folder / "master.db")
    os.chmod(folder / "master.db", 0o644)
    xml = FIXTURE.with_name("masterPlaylists6.xml")
    if xml.exists():
        shutil.copyfile(xml, folder / xml.name)
    yield folder / "master.db"
    assert (FIXTURE.stat().st_size, FIXTURE.stat().st_mtime_ns) == sig, "the read-only master changed"


def _write(path: Path, statements) -> None:
    """Plain SQL writes to the COPY (standing in for Rekordbox itself). Not through rb_db's
    opener: that one opens only the tool's own snapshot, scratch and backup copies."""
    import sqlcipher3

    con = sqlcipher3.connect(str(path))
    con.execute(f"PRAGMA key = '{rb_db._key()}'")
    try:
        for sql, params in statements:
            con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def _hash(q, sql: str, params=()) -> str:
    return hashlib.sha256(repr(sorted(q(sql, params), key=repr)).encode()).hexdigest()


def test_real_first_run_shape_then_session_then_undo(live, tmp_path):
    lib = tmp_path / "lib"
    with rb_db.snapshot(live) as snap:
        q = snap.query
        paths = {}
        for cid, fp in q("SELECT ID, FolderPath FROM djmdContent WHERE FolderPath IS NOT NULL"):
            paths.setdefault(fold(fp), []).append(cid)
        cued = [cid for (cid,) in q("SELECT ContentID FROM djmdCue GROUP BY ContentID")]
        single = {str(ids[0]) for ids in paths.values() if len(ids) == 1}
        cid = next(str(c) for c in sorted(cued, key=str) if str(c) in single)
        size = q("SELECT FileSize FROM djmdContent WHERE ID = ?", (cid,))[0][0] or 1000
        side = {t: _hash(q, f'SELECT * FROM "{t}"') for t in ("djmdCue", "djmdSongMyTag", "djmdSongHistory")}
        n_tracks = q("SELECT count(*) FROM djmdContent")[0][0]
    stand_in = make_file(lib / "crate" / "cued.mp3", b"\x00" * int(size))
    _write(live, [("UPDATE djmdContent SET FolderPath = ?, FileNameL = ? WHERE ID = ?",
                   (str(stand_in), stand_in.name, cid))])
    assert sorted(os.listdir(live.parent)) == ["master.db", "masterPlaylists6.xml"]
    xml = live.with_name("masterPlaylists6.xml").read_bytes()
    with rb_db.snapshot(live) as snap:
        row_before = snap.query("SELECT * FROM djmdContent WHERE ID = ?", (cid,))

    new = make_file(lib / "Librarian test" / "new track.mp3", b"\x00" * 4000)
    dest = lib / "Librarian test" / "cued.mp3"
    plan = Plan(library_root=lib, actions=[Action(MOVE, stand_in, dest, "first run")], rekordbox_db=True,
                rb_edits=[edit_to_dict(e) for e in (
                    AddTrack(str(new)), SetGenre("Librarian test genre", track_path=str(new)),
                    CreatePlaylist("Librarian test"),
                    AddToPlaylist(track_id=cid, playlist_name="Librarian test"),
                    AddToPlaylist(track_path=str(new), playlist_name="Librarian test"))])
    runs = db_runs_dir(lib)
    journal = apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())
    section = journal.rekordbox_db
    assert section["outcome"] == "swapped" and [r["id"] for r in section["edits"][0]["rows"]] == [cid]
    added = section["edits"][1]["track_id"]
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert q("SELECT FolderPath FROM djmdContent WHERE ID = ?", (cid,))[0][0] == str(dest)
        assert q("SELECT count(*) FROM djmdContent")[0][0] == n_tracks + 1
        assert {t: _hash(q, f'SELECT * FROM "{t}"') for t in side} == side  # cues, My Tags, history
        assert len(q("SELECT e.ID FROM djmdSongPlaylist e JOIN djmdPlaylist p ON p.ID = e.PlaylistID "
                     "WHERE p.Name = 'Librarian test'")) == 2
    assert live.with_name("masterPlaylists6.xml").read_bytes() == xml

    # A Rekordbox session: the hourly write, a play of another track, a rating change.
    with rb_db.snapshot(live) as snap:
        other = snap.query("SELECT ID FROM djmdContent WHERE ID NOT IN (?, ?) LIMIT 1", (cid, added))[0][0]
    _write(live, [
        ("UPDATE agentRegistry SET int_1 = int_1 + 7 WHERE registry_id = 'localUpdateCount'", ()),
        ("UPDATE djmdContent SET DJPlayCount = coalesce(DJPlayCount, 0) + 1 WHERE ID = ?", (other,)),
        ("UPDATE djmdContent SET Rating = 3 WHERE ID = ?", (added,)),
    ])
    session_hash = rb_db.sha256_file(live)
    assert session_hash not in (section["before_hash"], section["after_hash"])

    undone = undo_run(journal.run_id, runs, rb_live=live, rb_probes=fake_probes())
    assert undone.status == UNDONE and [a.status for a in undone.actions] == [REVERTED]
    assert stand_in.exists() and not dest.exists() and new.exists()
    report = undone.rekordbox_db["undos"][-1]["undo_plan"]
    assert report["left_alone"] == [] and report["remove_in_rekordbox"][0]["track_id"] == added
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert q("SELECT * FROM djmdContent WHERE ID = ?", (cid,))[0][1:] != ()  # row still there
        cols = [r[1] for r in q("PRAGMA table_info(djmdContent)")]
        now = dict(zip(cols, q("SELECT * FROM djmdContent WHERE ID = ?", (cid,))[0]))
        was = dict(zip(cols, row_before[0]))
        changed = {c for c in cols if now[c] != was[c]}
        assert changed <= {"updated_at", "rb_local_usn", "usn"}, "only bookkeeping differs on the cued row"
        assert {t: _hash(q, f'SELECT * FROM "{t}"') for t in side} == side
        assert q("SELECT FolderPath, Rating FROM djmdContent WHERE ID = ?", (added,))[0] == (str(new), 3)
        assert q("SELECT count(*) FROM djmdSongPlaylist e JOIN djmdPlaylist p ON p.ID = e.PlaylistID "
                 "WHERE p.Name = 'Librarian test'")[0][0] == 0  # the playlist stays, empty
        assert q("SELECT DJPlayCount FROM djmdContent WHERE ID = ?", (other,))[0][0] >= 1  # his session kept
