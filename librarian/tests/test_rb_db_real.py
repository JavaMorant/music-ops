"""The writer on a COPY of a real Rekordbox database (W16): run only when
LIBRARIAN_RB_FIXTURE names one, skipped otherwise.

The fixture is a read-only master: every test copies it into a temp folder first.
No value from it appears here or in assertion text: rows are picked by query
(doubled paths are found, not named) and compared by count or by hash.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders, JsonJournal, fake_probes, make_file

from librarian import rb_db, rb_undo
from librarian.rb_db import AddToPlaylist, AddTrack, CreatePlaylist, DbRun, Relink, SetGenre, fold, nfc

FIXTURE = Path(os.environ.get("LIBRARIAN_RB_FIXTURE", "/nonexistent"))
pytestmark = pytest.mark.skipif(not FIXTURE.is_file(), reason="LIBRARIAN_RB_FIXTURE not set")


@pytest.fixture(scope="module")
def master_sig():
    """The master is never opened in place: its size and time stay put."""
    def sig():
        st = FIXTURE.stat()
        return (st.st_size, st.st_mtime_ns)

    before = sig()
    yield before
    assert sig() == before, "the read-only master changed"


@pytest.fixture
def live(tmp_path: Path, master_sig) -> Path:
    """A copy of the master (and its playlist XML) standing in for Rekordbox's folder."""
    folder = tmp_path / "live"
    folder.mkdir()
    shutil.copyfile(FIXTURE, folder / "master.db")
    os.chmod(folder / "master.db", 0o644)
    xml = FIXTURE.with_name("masterPlaylists6.xml")
    if xml.exists():
        shutil.copyfile(xml, folder / xml.name)
    return folder / "master.db"


def _run(live: Path, tmp_path: Path, name: str, kind: str = "run") -> DbRun:
    d = tmp_path / "runs" / name
    d.mkdir(parents=True)
    return DbRun(live, d, record=JsonJournal(d / "journal.json"), probes=fake_probes(), kind=kind)


def _table_hash(q, table: str) -> str:
    h = hashlib.sha256()
    for row in sorted(q(f'SELECT * FROM "{table}"'), key=repr):
        h.update(repr(row).encode())
    return h.hexdigest()


def _doubled(q):
    """Groups of track rows whose paths are equal once folded: (NFC/NFD pair, case pair)."""
    groups: dict[str, list] = {}
    for cid, fp in q("SELECT ID, FolderPath FROM djmdContent WHERE FolderPath IS NOT NULL"):
        groups.setdefault(fold(fp), []).append((cid, fp))
    pairs = [g for g in groups.values() if len(g) == 2]
    unicode_pair = next((g for g in pairs if nfc(g[0][1]) == nfc(g[1][1]) and g[0][1] != g[1][1]), None)
    case_pair = next((g for g in pairs if nfc(g[0][1]) != nfc(g[1][1])), None)
    return unicode_pair, case_pair


def test_fingerprint_and_guard_rows_pass(live):
    with rb_db.snapshot(live) as snap:
        fp, tables, cols = rb_db.fingerprint(snap.query)
        assert (tables, cols) == (47, 752) and fp in rb_db.KNOWN_FINGERPRINTS
        assert rb_db.row_refusals(snap.query)[1] == []  # known format, cloud sync off
        assert snap.query("PRAGMA integrity_check")[0][0] == "ok"


def test_real_run_relinks_doubled_rows_adds_a_track_and_swaps(live, tmp_path):
    xml_before = live.with_name("masterPlaylists6.xml").read_bytes()
    with rb_db.snapshot(live) as snap:
        q = snap.query
        unicode_pair, case_pair = _doubled(q)
        assert unicode_pair and case_pair, "expected doubled rows in this database"
        side = {t: _table_hash(q, t) for t in ("djmdCue", "djmdSongMyTag", "djmdSongHistory")}
        usn_before = q("SELECT int_1 FROM agentRegistry WHERE registry_id = 'localUpdateCount'")[0][0]
    lib = tmp_path / "lib"
    moves = [(unicode_pair[1][1], str(make_file(lib / "m1" / "Café one.mp3"))),
             (case_pair[1][1], str(make_file(lib / "m2" / "two.mp3")))]
    new = make_file(lib / "in" / "Librarian Test Track.mp3", b"\x00" * 4000)
    run = _run(live, tmp_path, "r1")
    run.prepare()
    recs = run.apply([Relink(*moves[0]), Relink(*moves[1]), AddTrack(str(new)),
                      SetGenre("Librarian test genre", track_path=str(new)), CreatePlaylist("Librarian test"),
                      AddToPlaylist(track_id=unicode_pair[0][0], playlist_name="Librarian test"),
                      AddToPlaylist(track_path=str(new), playlist_name="Librarian test")])
    assert sorted(r["id"] for r in recs[0]["rows"]) == sorted(c for c, _ in unicode_pair)
    assert sorted(r["id"] for r in recs[1]["rows"]) == sorted(c for c, _ in case_pair)
    run.verify(moved=moves)
    assert listdir_names(run.scratch.parent) == ["master.db"]
    assert run.swap() == []
    assert live.with_name("masterPlaylists6.xml").read_bytes() == xml_before
    with rb_db.snapshot(live) as snap:
        q = snap.query
        for t, h in side.items():
            assert _table_hash(q, t) == h, f"{t} changed"
        usn = q("SELECT int_1 FROM agentRegistry WHERE registry_id = 'localUpdateCount'")[0][0]
        assert usn > usn_before
        for t in ("djmdContent", "djmdPlaylist", "djmdSongPlaylist", "djmdGenre"):
            assert q(f'SELECT max(rb_local_usn) FROM "{t}"')[0][0] <= usn
        cols = [r[1] for r in q("PRAGMA table_info(djmdContent)")]
        row = dict(zip(cols, q("SELECT * FROM djmdContent WHERE ID = ?", (recs[2]["track_id"],))[0]))
        never_null = [c for c in cols if q(f'SELECT count(*) FROM djmdContent WHERE "{c}" IS NULL')[0][0] == 0]
        assert [c for c in never_null if row[c] is None] == []  # Rekordbox's own defaults (W14.5)
    run.close()

    # Logical undo straight after: every relinked row and the genre come back.
    undo = _run(live, tmp_path, "u1", kind="undo")
    undo.prepare()
    with undo.read_backup() as q:
        plan = rb_undo.plan_undo(run.section, q)
    assert plan.left_alone == [] and len(plan.files_back) == 2
    reversals = undo.apply(plan.reversals)  # read back inside run_edits
    with rb_db.reader(undo.scratch) as q:
        for cid, fp in unicode_pair + case_pair:
            assert q("SELECT FolderPath FROM djmdContent WHERE ID = ?", (cid,))[0][0] == fp
    assert sorted(r["type"] for r in reversals) == ["entry_remove", "entry_remove", "genre_back",
                                                    "relink_rows", "relink_rows"]
    undo.close()


def test_real_snapshot_does_not_change_the_copy(live):
    before = rb_db.sha256_file(live)
    with rb_db.snapshot(live) as snap:
        assert snap.query("SELECT count(*) FROM djmdContent")[0][0] > 0
    assert rb_db.sha256_file(live) == before
    assert sorted(os.listdir(live.parent)) == ["master.db", "masterPlaylists6.xml"]


def listdir_names(p: Path) -> list[str]:
    return sorted(os.listdir(p))
