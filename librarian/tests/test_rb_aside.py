"""Writer edits 6 and 7 (rulings W13, W14.6, W14.7) and their inverses, on the
DDL-built test database, through the engine as the Duplicates page uses them.

A set-aside copy's rows follow it into the set-aside folder; then its playlist places
move to the copy that stays (in place, or removed where the playlist already holds the
copy that stays), and its plays and rating are merged into the row that stays. Cues,
My Tags and history rows never change. A "Rekordbox session" is simulated by writing
to the stand-in live file with plain SQL after the run.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    GENRES_FOLDER, HOUSE_GENRE, add_entry, add_side_rows, add_track, build_db, fake_probes, ins, make_file,
    sql, table_rows,
)

import sqlite3

from librarian import rb_db
from librarian.engine import EngineError, apply_plan, undo_run
from librarian.journal import APPLIED, UNDONE
from librarian.model import MOVE, QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MovePlaces, RbNotSwapped, edit_to_dict

P1, P2, P3 = "601", "602", "603"


def _playlist(db: Path, pid: str, name: str) -> None:
    c = sqlite3.connect(db)
    ins(c, "djmdPlaylist", ID=pid, Seq=int(pid) - 599, Name=name, Attribute=0, ParentID=GENRES_FOLDER,
        UUID=f"u-p{pid}", rb_local_usn=5)
    c.commit()
    c.close()


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    lib = tmp_path / "lib"
    for name in ("House/keep.mp3", "Downloads copy/copy.mp3", "House/other.mp3", "Amapiano/two.mp3",
                 "Old/two copy.mp3"):
        make_file(lib / name, name.encode() * 20)
    return lib


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    """K (10) stays; the set-aside copy has two rows, D (20) and D' (21, the same file
    with its folder spelled in another case); X (30) is another track.
    P1: X, D        -> D's place goes to K in place
    P2: D           -> in place
    P3: K, D', X    -> P3 already holds K: D' is removed, X moves up to 2."""
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "10", str(lib / "House/keep.mp3"), genre=HOUSE_GENRE, plays=3, rating=2)
    add_track(db, "20", str(lib / "Downloads copy/copy.mp3"), plays=4, rating=5)
    add_track(db, "21", str(lib / "DOWNLOADS COPY/copy.mp3"), plays=1, rating=0)
    add_track(db, "30", str(lib / "House/other.mp3"))
    for pid, name in ((P1, "Warm up"), (P2, "Peak"), (P3, "Closing")):
        _playlist(db, pid, name)
    add_entry(db, P1, "30", 1)
    add_entry(db, P1, "20", 2)
    add_entry(db, P2, "20", 1)
    add_entry(db, P3, "10", 1)
    add_entry(db, P3, "21", 2)
    add_entry(db, P3, "30", 3)
    add_side_rows(db, "10")
    add_side_rows(db, "20")
    add_side_rows(db, "21")
    return db


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


ASIDE = "_quarantine/copy.mp3"


def _plan(lib: Path, *, stats: bool = True) -> Plan:
    dest = lib / ASIDE
    edits = [MovePlaces(str(dest), str(lib / "House/keep.mp3"))]
    if stats:
        edits.append(MergeStats([str(dest)], str(lib / "House/keep.mp3")))
    return Plan(library_root=lib, actions=[Action(QUARANTINE, lib / "Downloads copy/copy.mp3", dest,
                                                  "a true copy of keep.mp3")],
                rekordbox_db=True, rb_edits=[edit_to_dict(e) for e in edits])


def _apply(plan, runs, live, **kw):
    return apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes(), **kw)


def _undo(j, runs, live, lib):
    return undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())


def _q(live: Path, statement: str, params=()):
    with rb_db.snapshot(live) as snap:
        return snap.query(statement, params)


def _entries(live: Path, pid: str) -> list:
    return [tuple(r) for r in _q(live, "SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = ? "
                                       "ORDER BY TrackNo", (pid,))]


def _stats(live: Path, cid: str) -> tuple:
    return tuple(_q(live, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = ?", (cid,))[0])


def _side(live: Path) -> dict:
    return {t: table_rows(live, t) for t in rb_db.NEVER_CHANGED}


def _all_entries(live: Path) -> list:
    """Every entry by what it is (bookkeeping columns change with every edit, as in Rekordbox)."""
    return sorted(tuple(r) for r in _q(live, "SELECT ID, PlaylistID, ContentID, TrackNo, UUID FROM djmdSongPlaylist"))


# --- applying ------------------------------------------------------------------------------------
def test_set_aside_moves_places_and_merges_plays_and_rating(lib, live, runs):
    side = _side(live)
    j = _apply(_plan(lib), runs, live)
    assert j.status == APPLIED and j.rekordbox_db["outcome"] == "swapped"
    aside = str(lib / ASIDE)
    # both rows of the set-aside file followed it (W15)
    assert {r[0] for r in _q(live, "SELECT FolderPath FROM djmdContent WHERE ID IN ('20', '21')")} == {aside}
    # in place, position kept; the playlist that held both lost the set-aside entry and renumbered
    assert _entries(live, P1) == [("30", 1), ("10", 2)]
    assert _entries(live, P2) == [("10", 1)]
    assert _entries(live, P3) == [("10", 1), ("30", 2)]
    # plays summed over both rows (3 + 4 + 1), the higher rating
    assert _stats(live, "10") == (8, 5)
    assert _stats(live, "20") == (4, 5) and _stats(live, "21") == (1, 0)  # the set-aside rows keep theirs
    assert _side(live) == side  # cues, My Tags and history rows identical
    recs = [r for r in j.rekordbox_db["edits"] if r["type"] == "repoint"]
    assert sorted(r["mode"] for r in recs) == ["in_place", "in_place", "removed"]
    removed = next(r for r in recs if r["mode"] == "removed")
    cols = {c[1] for c in sql(live, 'PRAGMA table_info("djmdSongPlaylist")')}
    assert set(removed["removed_row"]) == cols  # journaled in full (W12)
    assert removed["removed_row"]["TrackNo"] == 2 and removed["renumbered"] == 1
    merge = next(r for r in j.rekordbox_db["edits"] if r["type"] == "merge_stats")
    assert merge["dropped_ids"] == ["20", "21"] and merge["plays_added"] == 5
    assert (merge["old_plays"], merge["old_rating"], merge["merged_rating"]) == (3, 2, 5)


def test_undo_straight_after_puts_every_place_play_and_rating_back(lib, live, runs):
    entries, side = _all_entries(live), _side(live)
    removed_row = _q(live, f"SELECT * FROM djmdSongPlaylist WHERE ID = 'e-{P3}-21'")
    paths = _q(live, "SELECT ID, FolderPath FROM djmdContent ORDER BY ID")
    j = _apply(_plan(lib), runs, live)
    u = _undo(j, runs, live, lib)
    assert u.status == UNDONE
    assert (lib / "Downloads copy/copy.mp3").exists() and not (lib / ASIDE).exists()
    assert _q(live, "SELECT ID, FolderPath FROM djmdContent ORDER BY ID") == paths
    assert _all_entries(live) == entries  # every place back, the removed row at its number
    assert _q(live, f"SELECT * FROM djmdSongPlaylist WHERE ID = 'e-{P3}-21'") == removed_row  # exactly
    assert _stats(live, "10") == (3, 2)
    assert _side(live) == side


def test_undo_after_a_rekordbox_session_reverses_only_what_is_untouched(lib, live, runs):
    j = _apply(_plan(lib), runs, live)
    # his session: two more plays and a new rating on the copy that stays; one place
    # changed to another track; the playlist that lost the entry emptied
    sql(live, "UPDATE djmdContent SET DJPlayCount = 10, Rating = 4 WHERE ID = '10'")
    sql(live, f"UPDATE djmdSongPlaylist SET ContentID = '30' WHERE PlaylistID = '{P2}'")
    sql(live, f"DELETE FROM djmdSongPlaylist WHERE PlaylistID = '{P3}'")
    u = _undo(j, runs, live, lib)
    assert u.status == UNDONE
    assert _stats(live, "10") == (5, 4)  # the 5 added plays taken back, his rating kept
    assert _entries(live, P1) == [("30", 1), ("20", 2)]  # untouched: back to the set-aside copy
    assert _entries(live, P2) == [("30", 1)]  # he changed it: left alone
    assert _entries(live, P3) == [("21", 1)]  # put back, at the end: the playlist is shorter now
    notes = " ".join(u.undo_notes)
    assert "The rating of" in notes and "stays as it is: it was changed in Rekordbox since the run" in notes
    assert not re.search(r"track \d|playlist \d|entry \d", notes, re.I)  # named, never by a database ID (G10)
    assert 'went back at the end of the playlist "Closing" (place 1, not 2)' in notes


def test_plays_lower_than_what_was_added_are_left_alone(lib, live, runs):
    j = _apply(_plan(lib), runs, live)
    sql(live, "UPDATE djmdContent SET DJPlayCount = 2 WHERE ID = '10'")
    u = _undo(j, runs, live, lib)
    assert _stats(live, "10") == (2, 2)  # rating back (untouched), plays left alone
    assert any(n.startswith("The play count of") and "lower now than what the run added" in n for n in u.undo_notes)


def test_a_copy_in_several_playlists_and_one_holding_both_with_a_twin_entry(lib, live, runs):
    """D' (the case-spelled row) is also in P1, which then holds K: it is removed there."""
    add_entry(live, P1, "21", 3)
    j = _apply(_plan(lib), runs, live)
    assert _entries(live, P1) == [("30", 1), ("10", 2)]
    modes = [(r["playlist_id"], r["dropped_id"], r["mode"]) for r in j.rekordbox_db["edits"] if r["type"] == "repoint"]
    assert (P1, "21", "removed") in modes and (P1, "20", "in_place") in modes
    _undo(j, runs, live, lib)
    assert _entries(live, P1) == [("30", 1), ("20", 2), ("21", 3)]


def test_the_copy_that_stays_with_two_rows_uses_the_one_with_cues_and_says_which(lib, live, runs):
    add_track(live, "11", str(lib / "HOUSE/keep.mp3"), plays=0, rating=0)  # the same file, another row
    add_side_rows(live, "11")
    sql(live, "DELETE FROM djmdCue WHERE ContentID = '10'")
    j = _apply(_plan(lib), runs, live)
    edits = [r for r in j.rekordbox_db["edits"] if r["type"] in ("repoint", "merge_stats")]
    assert {r["keeper_id"] for r in edits} == {"11"}
    assert "entry 11 was used: it has cues" in edits[0]["keeper_choice"]
    assert _stats(live, "11") == (5, 5) and _stats(live, "10") == (3, 2)
    assert _entries(live, P3) == [("10", 1), ("30", 2)]  # P3 holds the copy that stays (row 10): removed


@pytest.mark.parametrize("setup,chosen,why", [
    ("", "10", "it is in more playlists"),
    (f"DELETE FROM djmdSongPlaylist WHERE ContentID = '10'", "10", "it has the lower ID"),
])
def test_without_cues_more_playlists_then_the_lower_id(lib, live, runs, setup, chosen, why):
    add_track(live, "11", str(lib / "HOUSE/keep.mp3"))
    sql(live, "DELETE FROM djmdCue WHERE ContentID IN ('10', '11')")
    if setup:
        sql(live, setup)
    records = rb_db.rehearse(live, [MovePlaces(str(lib / "Downloads copy/copy.mp3"), str(lib / "House/keep.mp3"))])
    assert records and {r["keeper_id"] for r in records} == {chosen}
    assert why in records[0]["keeper_choice"]


def test_verify_proves_cues_my_tags_and_history_unchanged(lib, live, runs, monkeypatch):
    real = rb_db.run_edits

    def sneaky(path, items, *, commit):
        out = real(path, items, commit=commit)
        if commit:  # something changed a cue on the updated copy: verify must refuse
            with rb_db._rb_open(path) as db:
                db.session.execute(rb_db._text("UPDATE djmdCue SET InMsec = 5 WHERE ContentID = '10'"))
                db.session.commit()
        return out

    monkeypatch.setattr(rb_db, "run_edits", sneaky)
    before = rb_db.sha256_file(live)
    with pytest.raises(EngineError) as exc:
        _apply(_plan(lib), runs, live)
    assert isinstance(exc.value.__cause__, RbNotSwapped) and "rows of djmdCue changed" in str(exc.value)
    assert rb_db.sha256_file(live) == before


def test_the_counts_check_covers_the_removed_entry(lib, live):
    before = {"tracks": 4, "cues": 3, "entries": 6, "mytags": 3, "history": 3}
    recs = [{"type": "repoint", "mode": "removed"}, {"type": "repoint", "mode": "in_place"},
            {"type": "entry_reinsert"}]
    assert rb_db.expected_counts(before, recs)["entries"] == 6


# --- what a plan may ask -----------------------------------------------------------------------------
def test_places_move_only_from_a_copy_this_run_sets_aside(lib, live, runs):
    keep = str(lib / "House/keep.mp3")
    bad = [
        ([], [MovePlaces(str(lib / "House/other.mp3"), keep)], "only from a copy this run sets aside"),
        ([Action(MOVE, lib / "Downloads copy/copy.mp3", lib / "x/copy.mp3", "move")],
         [MovePlaces(str(lib / "x/copy.mp3"), keep)], "only from a copy this run sets aside"),
        ([Action(QUARANTINE, lib / "Downloads copy/copy.mp3", lib / ASIDE, "dup"),
          Action(MOVE, lib / "House/keep.mp3", lib / "y/keep.mp3", "move")],
         [MergeStats([str(lib / ASIDE)], keep)], "moved by this run"),
        ([Action(QUARANTINE, lib / "Downloads copy/copy.mp3", lib / ASIDE, "dup")],
         [MergeStats([str(lib / ASIDE)], str(lib / "nothing.mp3"))], "must be a file in your library"),
    ]
    before = rb_db.sha256_file(live)
    for actions, edits, match in bad:
        plan = Plan(library_root=lib, actions=actions, rekordbox_db=True, rb_edits=[edit_to_dict(e) for e in edits])
        with pytest.raises(EngineError, match=match):
            _apply(plan, runs, live)
    assert rb_db.sha256_file(live) == before and (lib / "Downloads copy/copy.mp3").exists()


def test_a_copy_that_stays_not_in_the_collection_refuses_and_changes_nothing(lib, live, runs):
    plan = Plan(library_root=lib, actions=[Action(QUARANTINE, lib / "Downloads copy/copy.mp3", lib / ASIDE, "dup")],
                rekordbox_db=True,
                rb_edits=[edit_to_dict(MovePlaces(str(lib / ASIDE), str(lib / "Amapiano/two.mp3")))])
    before = rb_db.sha256_file(live)
    with pytest.raises(EngineError, match="not in your Rekordbox Collection"):
        _apply(plan, runs, live)
    assert rb_db.sha256_file(live) == before and (lib / "Downloads copy/copy.mp3").exists()


def test_two_merges_into_one_copy_that_stays_are_refused(lib, live, runs):
    keep = str(lib / "House/keep.mp3")
    plan = _plan(lib)
    plan.rb_edits.append(edit_to_dict(MergeStats([str(lib / ASIDE)], keep)))
    with pytest.raises(EngineError, match="cannot change the same thing twice"):
        _apply(plan, runs, live)


def test_a_set_aside_copy_with_no_rows_only_moves(lib, live, runs):
    """Not in the Collection: the window adds no edits 6 and 7; the file is only moved."""
    plan = Plan(library_root=lib, actions=[Action(QUARANTINE, lib / "Old/two copy.mp3", lib / "_quarantine/two copy.mp3",
                                                  "dup")], rekordbox_db=True)
    entries = _all_entries(live)
    j = _apply(plan, runs, live)
    assert j.rekordbox_db["outcome"] == "swapped" and _all_entries(live) == entries
    _undo(j, runs, live, lib)
    assert (lib / "Old/two copy.mp3").exists()


@pytest.mark.parametrize("after", ["set-aside folder emptied", "old place taken"])
def test_places_plays_and_rating_stay_with_the_copy_that_stays_when_the_set_aside_copy_stays_aside(
        lib, live, runs, after):
    """W13 with W15: an undo never gives playlist places back to a copy it is not putting
    back (he emptied the set-aside folder, or another file now sits at its old place)."""
    j = _apply(_plan(lib), runs, live)
    if after == "set-aside folder emptied":
        (lib / ASIDE).unlink()
    else:
        make_file(lib / "Downloads copy/copy.mp3", b"another file now here")
    u = _undo(j, runs, live, lib)
    assert u.status == UNDONE
    assert _entries(live, P1) == [("30", 1), ("10", 2)]
    assert _entries(live, P2) == [("10", 1)]
    assert _entries(live, P3) == [("10", 1), ("30", 2)]
    assert _stats(live, "10") == (8, 5)
    left = u.rekordbox_db["undos"][-1]["undo_plan"]["left_alone"]
    assert sum("stay with your library copy" in line for line in left) == 1, left
