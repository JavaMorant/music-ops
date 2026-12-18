"""HOLD (window ruling N8): a copy he already has, outside the library, moves into the
holding folder through the engine (never deleted); its Rekordbox entry follows it there
and gives its playlist places, plays and rating to the entry of his library copy
(writer edits 6 and 7). Undo puts all of it back. Made-up files and a test database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    GENRES_FOLDER, HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_side_rows, add_track, build_db, fake_probes, ins,
    make_file, table_rows,
)

from librarian import engine, rb_db
from librarian.engine import EngineError, apply_plan, undo_run
from librarian.journal import APPLIED, DONE, REVERTED, UNDONE, new_run_id
from librarian.model import HOLD, QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MovePlaces, edit_to_dict


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "SSD" / "Library"
    make_file(root / "House" / "Ana Sol - Glow.mp3", b"glow" * 100)
    return root


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    d = tmp_path / "home" / "Downloads"
    make_file(d / "Ana Sol - Glow.mp3", b"glow" * 100)
    make_file(d / "Rio - Harbour.mp3", b"harbour" * 50)
    return d


@pytest.fixture
def holding(tmp_path: Path) -> Path:
    return tmp_path / "home" / "Music" / "Librarian holding"


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


@pytest.fixture
def live(tmp_path: Path, lib: Path, dl: Path) -> Path:
    """Row 1: his library copy (in House at 1). Row 2: the same song at its Downloads
    path, in a second playlist and in House after him."""
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "House" / "Ana Sol - Glow.mp3"), genre=HOUSE_GENRE, plays=2, rating=1)
    add_track(db, "2", str(dl / "Ana Sol - Glow.mp3"), plays=3, rating=4)
    c = sqlite3.connect(db)
    ins(c, "djmdPlaylist", ID="610", Seq=2, Name="Fresh", Attribute=0, ParentID=GENRES_FOLDER, UUID="u-610",
        rb_local_usn=6)
    c.commit()
    c.close()
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    add_entry(db, HOUSE_PLAYLIST, "2", 2)
    add_entry(db, "610", "2", 1)
    add_side_rows(db, "2")
    return db


def _hold(src: Path, holding: Path, run_id: str) -> Action:
    return Action(HOLD, src, holding / run_id / src.name, "you already have it", holding=holding)


def test_a_hold_names_its_holding_folder():
    with pytest.raises(ValueError, match="names a holding folder"):
        Action(HOLD, Path("/a.mp3"), Path("/h/a.mp3"), "x")
    with pytest.raises(ValueError, match="names a holding folder"):
        Action(QUARANTINE, Path("/a.mp3"), Path("/b.mp3"), "x", holding=Path("/h"))


def test_a_hold_moves_the_file_into_holding_and_undo_puts_it_back(lib, dl, holding, runs):
    rid = new_run_id()
    src = dl / "Rio - Harbour.mp3"
    data = src.read_bytes()
    j = apply_plan(Plan(library_root=lib, actions=[_hold(src, holding, rid)]), runs, run_id=rid)
    assert j.run_id == rid and j.status == APPLIED and j.actions[0].status == DONE
    assert not src.exists() and (holding / rid / src.name).read_bytes() == data
    u = undo_run(rid, runs, library_root=lib)
    assert u.status == UNDONE and u.actions[0].status == REVERTED
    assert src.read_bytes() == data and not (holding / rid / src.name).exists()


@pytest.mark.parametrize("case,match", [
    ("inside", "inside your library"),
    ("outside_holding", "outside the holding folder"),
    ("taken", "A file is already at"),
    ("gone", "no longer at"),
    ("holding_in_library", "inside your library; choose one outside it"),
    ("other_drive", "on another drive"),
])
def test_hold_preflight_refuses_and_changes_nothing(lib, dl, holding, runs, monkeypatch, case, match):
    rid = new_run_id()
    src = dl / "Rio - Harbour.mp3"
    a = _hold(src, holding, rid)
    if case == "inside":
        a = Action(HOLD, lib / "House" / "Ana Sol - Glow.mp3", holding / rid / "x.mp3", "x", holding=holding)
    elif case == "outside_holding":
        a = Action(HOLD, src, dl / "elsewhere" / src.name, "x", holding=holding)
    elif case == "taken":
        make_file(holding / rid / src.name, b"other")
    elif case == "gone":
        src.unlink()
    elif case == "holding_in_library":
        a = Action(HOLD, src, lib / "hold" / rid / src.name, "x", holding=lib / "hold")
    elif case == "other_drive":
        monkeypatch.setattr(engine, "_same_device", lambda x, y: False)
    with pytest.raises(EngineError, match=match):
        apply_plan(Plan(library_root=lib, actions=[a]), runs, run_id=rid)
    assert not (runs / rid).exists()


def test_a_used_run_id_is_refused(lib, dl, holding, runs):
    (runs / "20261218-000000-abcdef").mkdir(parents=True)
    with pytest.raises(EngineError, match="used run id"):
        apply_plan(Plan(library_root=lib, actions=[]), runs, run_id="20261218-000000-abcdef")
    with pytest.raises(EngineError, match="invalid"):
        apply_plan(Plan(library_root=lib, actions=[]), runs, run_id="../x")


def test_a_hold_with_rekordbox_moves_places_plays_and_rating_to_the_library_copy(lib, dl, holding, runs, live):
    rid = new_run_id()
    src, keep = dl / "Ana Sol - Glow.mp3", lib / "House" / "Ana Sol - Glow.mp3"
    a = _hold(src, holding, rid)
    side = {t: table_rows(live, t) for t in rb_db.NEVER_CHANGED}
    plan = Plan(library_root=lib, actions=[a], rekordbox_db=True,
                rb_edits=[edit_to_dict(MovePlaces(str(a.dest), str(keep))),
                          edit_to_dict(MergeStats([str(a.dest)], str(keep)))])
    j = apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes(), run_id=rid)
    assert j.rekordbox_db["outcome"] == "swapped" and not src.exists() and a.dest.exists()
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert q("SELECT FolderPath FROM djmdContent WHERE ID = '2'") == [(str(a.dest),)]  # followed into holding
        assert q(f"SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = '{HOUSE_PLAYLIST}'") == [("1", 1)]
        assert q("SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = '610'") == [("1", 1)]
        assert q("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '1'") == [(5, 4)]
    assert {t: table_rows(live, t) for t in rb_db.NEVER_CHANGED} == side
    u = undo_run(rid, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert u.status == UNDONE and src.exists() and not a.dest.exists()
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert q("SELECT FolderPath FROM djmdContent WHERE ID = '2'") == [(str(src),)]
        assert q(f"SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = '{HOUSE_PLAYLIST}' "
                 "ORDER BY TrackNo") == [("1", 1), ("2", 2)]
        assert q("SELECT ContentID FROM djmdSongPlaylist WHERE PlaylistID = '610'") == [("2",)]
        assert q("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '1'") == [(2, 1)]


def test_a_forged_hold_outside_its_holding_folder_is_not_undone(lib, dl, holding, runs):
    rid = new_run_id()
    src = dl / "Rio - Harbour.mp3"
    j = apply_plan(Plan(library_root=lib, actions=[_hold(src, holding, rid)]), runs, run_id=rid)
    import json

    path = j.run_dir / "journal.json"
    data = json.loads(path.read_text())
    data["actions"][0]["holding"] = str(dl / "nowhere")
    path.write_text(json.dumps(data))
    with pytest.raises(EngineError, match="not in its holding folder"):
        undo_run(rid, runs, library_root=lib)
    assert (holding / rid / src.name).exists()


@pytest.mark.parametrize("after", ["holding emptied", "old place taken"])
def test_places_plays_and_rating_stay_with_the_library_copy_when_the_cleared_copy_is_not_coming_back(
        lib, dl, holding, runs, live, after):
    """W13 with W15: edits 6 and 7 are reversed only onto a copy that the undo puts back.
    A cleared copy he has emptied from the holding folder, or one whose old place is taken,
    stays where it is, so its playlist places, plays and rating stay with his library copy."""
    rid = new_run_id()
    src, keep = dl / "Ana Sol - Glow.mp3", lib / "House" / "Ana Sol - Glow.mp3"
    a = _hold(src, holding, rid)
    plan = Plan(library_root=lib, actions=[a], rekordbox_db=True,
                rb_edits=[edit_to_dict(MovePlaces(str(a.dest), str(keep))),
                          edit_to_dict(MergeStats([str(a.dest)], str(keep)))])
    apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes(), run_id=rid)
    if after == "holding emptied":
        a.dest.unlink()  # what the result tells him he may do
    else:
        make_file(src, b"downloaded again")
    u = undo_run(rid, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert u.status == UNDONE
    with rb_db.snapshot(live) as snap:
        q = snap.query
        assert q(f"SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = '{HOUSE_PLAYLIST}'") == [("1", 1)]
        assert q("SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = '610'") == [("1", 1)]
        assert q("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '1'") == [(5, 4)]
    left = u.rekordbox_db["undos"][-1]["undo_plan"]["left_alone"]
    assert any("stay with your library copy" in line for line in left), left


@pytest.mark.parametrize("kind", [HOLD, QUARANTINE])
def test_without_rekordbox_an_undo_whose_old_place_is_taken_keeps_that_file_and_completes(lib, dl, holding, runs,
                                                                                         kind):
    """N8 and D4 with no Rekordbox library: like a copy-in, a cleared or set-aside file whose
    old place is taken stays where it is and is reported; the rest goes back; once."""
    rid = new_run_id()
    if kind == HOLD:
        a1, a2 = _hold(dl / "Ana Sol - Glow.mp3", holding, rid), _hold(dl / "Rio - Harbour.mp3", holding, rid)
    else:
        make_file(lib / "Hip Hop" / "Rio - Harbour.mp3", b"harbour" * 50)
        a1 = Action(QUARANTINE, lib / "House" / "Ana Sol - Glow.mp3", lib / "_quarantine" / "Ana Sol - Glow.mp3", "x")
        a2 = Action(QUARANTINE, lib / "Hip Hop" / "Rio - Harbour.mp3", lib / "_quarantine" / "Rio - Harbour.mp3", "x")
    apply_plan(Plan(library_root=lib, actions=[a1, a2]), runs, run_id=rid)
    make_file(a1.src, b"a new file at the old place")
    u = undo_run(rid, runs, library_root=lib)
    assert u.status == UNDONE
    assert a1.dest.exists() and a1.src.read_bytes() == b"a new file at the old place"  # nothing overwritten
    assert a2.src.exists() and not a2.dest.exists()
    assert any("another file is now at its old place" in n for n in u.undo_notes), u.undo_notes
    with pytest.raises(EngineError, match="already been undone"):
        undo_run(rid, runs, library_root=lib)


def test_two_cleared_copies_with_one_name_are_both_in_the_runs_backup(lib, dl, holding, runs):
    """Pool downloads often share names: the run's backup keeps each one, never one over the other."""
    rid = new_run_id()
    a = dl / "Track.mp3"
    b = dl / "DJcity" / "Track.mp3"
    make_file(a, b"first track bytes")
    make_file(b, b"second track bytes")
    acts = [_hold(a, holding, rid), Action(HOLD, b, holding / rid / "Track (2).mp3", "x", holding=holding)]
    j = apply_plan(Plan(library_root=lib, actions=acts), runs, run_id=rid)
    backed = sorted(p.read_bytes() for p in Path(j.backup["dir"]).rglob("*") if p.is_file())
    assert backed == [b"first track bytes", b"second track bytes"] and j.backup["files"] == 2
