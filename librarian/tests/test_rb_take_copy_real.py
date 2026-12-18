"""Edits 6 to 10 for one cleared pair, and their undo, on a COPY of a real Rekordbox
database (W16 as added): run only when LIBRARIAN_RB_FIXTURE names one, skipped otherwise.

Two single rows are picked by query: the going entry (a cue, a playlist place, history)
and the library entry (a My Tag it lacks, a playlist place, history, a Genre of its own).
On the copy they are pointed at two made-up stand-in files with the same bytes, one in a
temp "Downloads" and one in a temp library. No value from the database appears here or in
assertion text: rows are compared by hash or count."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders, fake_probes, make_file  # noqa: F401
from test_rb_take_copy import proof_of

from librarian import rb_db
from librarian.engine import apply_plan, undo_run
from librarian.journal import UNDONE, new_run_id
from librarian.model import HOLD, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MoveHistory, MoveMyTags, MovePlaces, edit_to_dict, fold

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
    return hashlib.sha256(repr(sorted((tuple(r) for r in rows), key=repr)).encode()).hexdigest()


def _digests(q) -> dict:
    return {"rows": _h(q("SELECT ID, FolderPath, FileNameL, GenreID, DJPlayCount, Rating FROM djmdContent")),
            "entries": _h(q("SELECT ID, PlaylistID, ContentID, TrackNo FROM djmdSongPlaylist")),
            "tags": _h(q("SELECT ID, MyTagID, ContentID, TrackNo FROM djmdSongMyTag")),
            "history": _h(q("SELECT ID, HistoryID, ContentID, TrackNo FROM djmdSongHistory")),
            "cues": _h(q("SELECT * FROM djmdCue"))}


def _pick(q) -> tuple[str, str]:
    paths: dict[str, list] = {}
    for cid, fp in q("SELECT ID, FolderPath FROM djmdContent WHERE FolderPath IS NOT NULL"):
        paths.setdefault(fold(fp), []).append(str(cid))
    single = {ids[0] for ids in paths.values() if len(ids) == 1}
    of = lambda sql: {str(c) for (c,) in q(sql)}  # noqa: E731
    cues, hist = of("SELECT DISTINCT ContentID FROM djmdCue"), of("SELECT DISTINCT ContentID FROM djmdSongHistory")
    tags: dict[str, set] = {}
    for cid, tag in q("SELECT ContentID, MyTagID FROM djmdSongMyTag"):
        tags.setdefault(str(cid), set()).add(str(tag))
    lists: dict[str, set] = {}
    for cid, pid in q("SELECT ContentID, PlaylistID FROM djmdSongPlaylist"):
        lists.setdefault(str(cid), set()).add(str(pid))
    genre = {str(c): g for c, g in q("SELECT ID, GenreID FROM djmdContent")}
    goers = sorted((c for c in single & cues & hist if c in lists), key=lambda c: (len(c), c))
    stays = sorted((c for c in single & hist if c in tags and c in lists and genre.get(c)), key=lambda c: (len(c), c))
    for a in goers:
        for b in stays:
            if (b != a and genre[b] != genre.get(a) and tags[b] - tags.get(a, set())
                    and lists[b] - lists[a]):
                return a, b
    raise AssertionError("no pair found on the fixture")


def _setup(live: Path, tmp_path: Path) -> dict:
    """The pair on stand-in files, and the run's plan."""
    with rb_db.snapshot(live) as snap:
        a_id, b_id = _pick(snap.query)
    lib, dl = tmp_path / "SSD" / "Library", tmp_path / "home" / "Downloads"
    holding = tmp_path / "home" / "Music" / "Librarian holding"
    # stand-in audio the engine's own audio check reads as MPEG frames (72 bytes each)
    audio = b"".join(bytes([0xFF, 0xE3, 0x18, 0xC4]) + os.urandom(68) for _ in range(57))
    a, b = make_file(dl / "stand-in.mp3", audio), make_file(lib / "House" / "stand-in.mp3", audio)
    _write(live, [("UPDATE djmdContent SET FolderPath = ?, FileNameL = ? WHERE ID = ?", (str(a), a.name, a_id)),
                  ("UPDATE djmdContent SET FolderPath = ?, FileNameL = ? WHERE ID = ?", (str(b), b.name, b_id))])
    with rb_db.snapshot(live) as snap:
        q = snap.query
        before = _digests(q)
        n = {k: q(f"SELECT count(*) FROM {t}")[0][0] for k, t in rb_db.COUNT_TABLES.items()}
        b_tags = {str(r[0]) for r in q("SELECT ID FROM djmdSongMyTag WHERE ContentID = ?", (b_id,))}
        b_hist = {str(r[0]) for r in q("SELECT ID FROM djmdSongHistory WHERE ContentID = ?", (b_id,))}
        b_genre = q("SELECT GenreID FROM djmdContent WHERE ID = ?", (b_id,))[0][0]
    rid = new_run_id()
    h = holding / rid / a.name
    hold = Action(HOLD, a, h, "you already have it", holding=holding, library_copy=b, proof=proof_of(a, b))
    edits = [MovePlaces(str(h), str(b)), MergeStats([str(h)], str(b)), MoveMyTags(str(h), str(b)),
             MoveHistory(str(h), str(b))]
    plan = Plan(library_root=lib, actions=[hold], rekordbox_db=True, rb_edits=[edit_to_dict(e) for e in edits])
    runs = db_runs_dir(lib)
    return {"a_id": a_id, "b_id": b_id, "a": a, "b": b, "h": h, "lib": lib, "audio": audio,
            "before": before, "n": n, "b_tags": b_tags, "b_hist": b_hist, "b_genre": b_genre,
            "plan": plan, "runs": runs, "rid": rid}


def test_real_clear_a_downloads_copy_whose_entry_takes_the_library_copy_then_undo(live, tmp_path):
    s = _setup(live, tmp_path)
    a_id, b_id, a, b, h, lib, audio = (s[k] for k in ("a_id", "b_id", "a", "b", "h", "lib", "audio"))
    before, n, b_tags, b_hist, b_genre = (s[k] for k in ("before", "n", "b_tags", "b_hist", "b_genre"))
    plan, runs, rid = s["plan"], s["runs"], s["rid"]
    j = apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes(), run_id=rid)
    recs = j.rekordbox_db["edits"]
    assert recs[0]["type"] == "take_library_copy" and recs[0]["moved_id"] == a_id and recs[0]["spare_ids"] == [b_id]
    moved_tags = {r["row_id"] for r in recs if r["type"] == "mytag_move"}
    assert moved_tags and moved_tags <= b_tags
    assert {r["row_id"] for r in recs if r["type"] == "history_move"} == b_hist
    removed = sum(1 for r in recs if r["type"] == "repoint" and r["mode"] == "removed")
    assert any(r["type"] == "repoint" and r["mode"] == "in_place" for r in recs)
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert q("SELECT FolderPath, GenreID FROM djmdContent WHERE ID = ?", (a_id,))[0] == (str(b), b_genre)
        assert q("SELECT FolderPath FROM djmdContent WHERE ID = ?", (b_id,))[0][0] == str(h)
        assert _digests(q)["cues"] == before["cues"]  # no cue row written: the cue stayed with its entry
        assert q("SELECT count(*) FROM djmdSongPlaylist WHERE ContentID = ?", (b_id,))[0][0] == 0
        assert q("SELECT count(*) FROM djmdSongHistory WHERE ContentID = ?", (b_id,))[0][0] == 0
        assert {str(r[0]) for r in q("SELECT ID FROM djmdSongMyTag WHERE ContentID = ?", (a_id,))} >= moved_tags
        assert q("SELECT count(*) FROM (SELECT ContentID, MyTagID, count(*) c FROM djmdSongMyTag "
                 "GROUP BY 1, 2 HAVING c > 1)")[0][0] == 0  # no tag twice on an entry
        after = {k: q(f"SELECT count(*) FROM {t}")[0][0] for k, t in rb_db.COUNT_TABLES.items()}
        assert after == {**n, "entries": n["entries"] - removed}
    assert not a.exists() and h.read_bytes() == audio == b.read_bytes()
    u = undo_run(rid, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert u.status == UNDONE and a.read_bytes() == audio and not h.exists()
    with rb_db.snapshot(live) as snap:
        assert _digests(snap.query) == before


def test_real_holding_emptied_leaves_the_entry_he_uses_on_the_library_copy(live, tmp_path):
    """The inverse, partial: he emptied the holding folder before the undo. None of the
    file's edits 6 to 10 is reversed; no row the run left points at a missing file except
    the spare entry he is told to remove (File > Display All Missing Files)."""
    s = _setup(live, tmp_path)
    apply_plan(s["plan"], s["runs"], rb_live=live, rb_probes=fake_probes(), run_id=s["rid"])
    with rb_db.snapshot(live) as snap:
        applied = _digests(snap.query)
    s["h"].unlink()
    u = undo_run(s["rid"], s["runs"], library_root=s["lib"], rb_live=live, rb_probes=fake_probes())
    assert u.status == UNDONE and not s["a"].exists()
    assert u.undo_report["files"][0]["entry_on_library_copy"] is True
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert _digests(q) == applied
        assert q("SELECT FolderPath FROM djmdContent WHERE ID = ?", (s["a_id"],))[0][0] == str(s["b"])
