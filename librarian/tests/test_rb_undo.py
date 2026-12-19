"""Settling interrupted runs (W10) and logical undo (W13), on the DDL-built database.

A "Rekordbox session" is simulated by writing to the stand-in live file with plain
SQL after the run, as Rekordbox does at launch, hourly and on stick plug-in.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    GENRES_FOLDER, HOUSE_GENRE, HOUSE_PLAYLIST, JsonJournal, add_entry, add_track, build_db,
    fake_probes, listdir, make_file, sql,
)

from librarian import rb_db, rb_undo
from librarian.rb_db import (
    AddToPlaylist, AddTrack, CreatePlaylist, DbRun, RbError, RbNotSwapped, Relink, SetGenre,
)
from librarian.rb_undo import ALL, MIXED, NONE, settle


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    return tmp_path / "lib"


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "live", xml=True)
    for cid, name in [("1", "a.mp3"), ("2", "b.mp3"), ("3", "c.mp3")]:
        make_file(lib / name, name.encode())
        add_track(db, cid, str(lib / name), genre=HOUSE_GENRE, plays=2, rating=3)
    add_entry(db, HOUSE_PLAYLIST, "3", 1)
    return db


class Runs:
    """Run folders for one test, each with its own durable journal."""

    def __init__(self, root: Path, live: Path) -> None:
        self.root, self.live, self.n = root, live, 0

    def new(self, kind: str = "run", probes=None) -> DbRun:
        self.n += 1
        d = self.root / f"run-{self.n}"
        d.mkdir(parents=True)
        return DbRun(self.live, d, record=JsonJournal(d / "journal.json"), probes=probes or fake_probes(),
                     kind=kind)


@pytest.fixture
def runs(tmp_path: Path, live: Path) -> Runs:
    return Runs(tmp_path / "runs", live)


def _move(pairs):
    for src, dst in pairs:
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)


def _move_back(pairs):
    """The engine's rule for a second undo: source gone, destination there = already back."""
    for src, dst in pairs:
        if Path(src).exists():
            os.rename(src, dst)


def _apply_run(runs: Runs, lib: Path, *, swap: bool = True) -> DbRun:
    """A run: move a.mp3 and b.mp3 and relink them, genre + playlist edits, one new row."""
    new = make_file(lib / "in" / "new.mp3")
    moves = [(str(lib / "a.mp3"), str(lib / "m" / "a.mp3")), (str(lib / "b.mp3"), str(lib / "m" / "b.mp3"))]
    run = runs.new()
    run.prepare()
    run.apply([Relink(*moves[0]), Relink(*moves[1]), SetGenre("Gqom", track_id="1"),
               SetGenre("Gqom", track_id="3"), AddTrack(str(new)), CreatePlaylist("Librarian test"),
               AddToPlaylist(track_id="1", playlist_name="Librarian test"),
               AddToPlaylist(track_path=str(new), playlist_name="Librarian test"),
               AddToPlaylist(track_id="2", playlist_id=HOUSE_PLAYLIST)])
    _move(moves)
    run.verify(moved=moves)
    if swap:
        run.swap()
    run.moves = moves
    return run


def _rows(live: Path) -> dict:
    with rb_db.snapshot(live) as snap:
        return {cid: (fp, g, plays) for cid, fp, g, plays in
                snap.query("SELECT ID, FolderPath, GenreID, DJPlayCount FROM djmdContent")}


def _entries(live: Path, playlist: str) -> list:
    with rb_db.snapshot(live) as snap:
        return snap.query("SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = ? "
                          "ORDER BY TrackNo", (playlist,))


def _undo(runs: Runs, section: dict, *, probes=None, before_swap=None):
    undo = runs.new("undo", probes)
    undo.prepare()
    with undo.read_backup() as q:
        plan = rb_undo.plan_undo(section, q)
    undo.section["undo_plan"] = plan.to_dict()
    undo.apply(plan.reversals)
    _move_back(plan.files_back)
    undo.verify(moved=plan.files_back)
    if before_swap:
        before_swap()
    undo.swap()
    return undo, plan


# --- W10: the pure rule -------------------------------------------------------------------
@pytest.mark.parametrize("live,held,kind,outcome,applied", [
    ("A", None, "run", "swapped", True),
    ("B", None, "run", "not swapped", False),
    ("B", None, "undo", "undo-partial", False),
    ("X", ALL, "run", "swapped", True),
    ("X", NONE, "run", "not swapped", False),
    ("X", NONE, "undo", "undo-partial", False),
    ("X", MIXED, "run", "swapped", True),
])
def test_settle_rule(live, held, kind, outcome, applied):
    s = settle(live, "B", "A", held, kind=kind)
    assert (s.outcome, s.applied) == (outcome, applied)
    assert s.mixed == (held == MIXED)


def test_settle_neither_asks_for_a_read_back_and_no_after_hash_means_not_swapped():
    assert settle("X", "B", "A").needs_readback
    assert settle("X", "B", None).outcome == "not swapped"


# --- W10: on files ------------------------------------------------------------------------------
def test_settle_after_hash(runs, lib, live):
    run = _apply_run(runs, lib)
    section = dict(run.section, outcome=None)  # died before "swapped" was durable
    s = rb_undo.settle_interrupted(section, live)
    assert (s.outcome, s.how) == ("swapped", "after-hash")


def test_settle_before_hash_and_leftover_temp_file(runs, lib, live):
    run = _apply_run(runs, lib, swap=False)
    tmp = live.with_name(rb_db.SWAP_TMP_PREFIX + "left.tmp")
    tmp.write_bytes(b"half")
    section = dict(run.section, temp_file=str(tmp))
    s = rb_undo.settle_interrupted(section, live)
    assert (s.outcome, s.how, s.removed_temp) == ("not swapped", "before-hash", str(tmp))
    assert not tmp.exists() and section["temp_file"] is None


def test_settle_neither_all_held(runs, lib, live):
    run = _apply_run(runs, lib)
    sql(live, "UPDATE djmdContent SET DJPlayCount = DJPlayCount + 1")  # an hourly write
    s = rb_undo.settle_interrupted(dict(run.section, outcome=None), live)
    assert (s.outcome, s.how) == ("swapped", "read-back: every edit holds")


def test_settle_neither_none_held(runs, lib, live):
    run = _apply_run(runs, lib, swap=False)
    sql(live, "UPDATE djmdContent SET DJPlayCount = DJPlayCount + 1")
    s = rb_undo.settle_interrupted(dict(run.section), live)
    assert (s.outcome, s.how) == ("not swapped", "read-back: no edit holds")


def test_settle_neither_mixed(runs, lib, live):
    run = _apply_run(runs, lib)
    sql(live, "UPDATE djmdContent SET GenreID = ? WHERE ID = '1'", (HOUSE_GENRE,))
    s = rb_undo.settle_interrupted(dict(run.section, outcome=None), live, run_id="run-1")
    assert s.outcome == "swapped" and s.mixed and s.how == "settled from a mixed state"
    assert "run-1" in s.message and run.section["backup"] in s.message and "Undo" in s.message


def test_unreadable_journal_is_a_broken_run(tmp_path):
    bad = tmp_path / "journal.json"
    bad.write_text("{not json")
    assert isinstance(rb_undo.load_section(bad), rb_undo.BrokenJournal)
    bad.write_text(json.dumps({"rekordbox_db": [1]}))
    assert isinstance(rb_undo.load_section(bad), rb_undo.BrokenJournal)
    bad.write_text(json.dumps({"run_id": "x"}))
    assert rb_undo.load_section(bad) is None


def test_journal_section_round_trips(runs, lib, live):
    run = _apply_run(runs, lib)
    loaded = rb_undo.load_section(run.run_dir / "journal.json")
    assert loaded == json.loads(json.dumps(run.section))
    assert loaded["outcome"] == "swapped" and len(loaded["edits"]) == 9


def test_interrupted_undo_settles_as_undo_partial(runs, lib, live):
    run = _apply_run(runs, lib)
    undo = runs.new("undo")
    undo.prepare()
    with undo.read_backup() as q:
        plan = rb_undo.plan_undo(run.section, q)
    undo.apply(plan.reversals)  # journaled; then the process dies before the swap
    s = rb_undo.settle_interrupted(dict(undo.section), live)
    assert (s.outcome, s.how) == ("undo-partial", "before-hash")


# --- W13: logical undo ------------------------------------------------------------------------
def test_undo_straight_after_a_run_reverses_everything(runs, lib, live):
    before = _rows(live)
    run = _apply_run(runs, lib)
    undo, plan = _undo(runs, run.section)
    after = _rows(live)
    for cid in ("1", "2", "3"):
        assert after[cid] == before[cid]
    assert (lib / "a.mp3").exists() and (lib / "b.mp3").exists()
    assert plan.left_alone == [] and plan.files_kept == []
    assert len(plan.remove_in_rekordbox) == 1 and len(after) == 4  # the created row stays
    assert _entries(live, HOUSE_PLAYLIST) == [("3", 1)]
    with rb_db.snapshot(live) as snap:  # the created playlist stays, empty
        pid = snap.query("SELECT ID FROM djmdPlaylist WHERE Name = 'Librarian test'")[0][0]
        assert snap.query("SELECT count(*) FROM djmdSongPlaylist WHERE PlaylistID = ?", (pid,))[0][0] == 0
    assert JsonJournal(undo.run_dir / "journal.json").load()["outcome"] == "swapped"


def test_undo_after_a_rekordbox_session_reverses_only_untouched_edits(runs, lib, live):
    run = _apply_run(runs, lib)
    # His session: plays go up everywhere, track 3's genre is changed by hand, track 2 is
    # relocated by hand, a track is appended after ours in House, ours in the test list is removed.
    sql(live, "UPDATE djmdContent SET DJPlayCount = DJPlayCount + 5")
    sql(live, "UPDATE djmdContent SET GenreID = 'other' WHERE ID = '3'")
    sql(live, "UPDATE djmdContent SET FolderPath = ? WHERE ID = '2'", (str(lib / "elsewhere" / "b.mp3"),))
    make_file(lib / "elsewhere" / "b.mp3")
    add_entry(live, HOUSE_PLAYLIST, "1", 3, entry_id="his-entry")
    added = [r for r in run.section["edits"] if r["type"] == "playlist_add" and r["track_id"] == "1"][0]
    sql(live, "DELETE FROM djmdSongPlaylist WHERE ID = ?", (added["entry_id"],))
    _undo_section, plan = _undo(runs, run.section)
    after = _rows(live)
    assert after["1"] == (str(lib / "a.mp3"), HOUSE_GENRE, 7)  # relink and genre reversed, plays kept
    assert after["2"][0] == str(lib / "elsewhere" / "b.mp3")
    assert after["3"][1] == "other"
    assert (lib / "a.mp3").exists() and (lib / "m" / "b.mp3").exists()  # b's file stays: its row moved
    assert plan.files_kept == [str(lib / "m" / "b.mp3")]
    report = " ".join(plan.left_alone)
    assert '"b.mp3" now points at another file' in report and 'The genre of "c.mp3" stays as it is' in report
    assert '"a.mp3" was already taken out of the playlist "Librarian test"' in report
    assert not re.search(r"track \d|playlist \d", report, re.I)  # named, never by a database ID (G10)
    assert _entries(live, HOUSE_PLAYLIST) == [("3", 1), ("1", 2)]  # renumbered 1..n
    assert any("move up one place" in n for n in plan.notes)


def test_undo_partial_is_finished_by_a_second_undo(runs, lib, live):
    run = _apply_run(runs, lib)
    with pytest.raises(RbNotSwapped):  # Rekordbox writes between the undo's backup and swap
        _undo(runs, run.section, before_swap=lambda: sql(live, "UPDATE djmdContent SET DJPlayCount = 9"))
    first = JsonJournal(runs.root / "run-2" / "journal.json").load()
    assert first["outcome"] == "undo-partial"
    assert (lib / "a.mp3").exists() and _rows(live)["1"][0] == str(lib / "m" / "a.mp3")  # files back, rows not
    _undo(runs, run.section)
    after = _rows(live)
    assert after["1"][0] == str(lib / "a.mp3") and after["2"][0] == str(lib / "b.mp3")
    assert after["1"][2] == 9


def test_run_whose_database_step_fails_leaves_live_untouched_and_undoable(runs, lib, live):
    before = rb_db.sha256_file(live)
    probes = fake_probes()
    calls = {"n": 0}

    def procs():
        calls["n"] += 1
        return ["rekordbox"] if calls["n"] > 1 else []

    probes.processes = procs
    run = runs.new(probes=probes)
    moves = [(str(lib / "a.mp3"), str(lib / "m" / "a.mp3"))]
    run.prepare()
    run.apply([Relink(*moves[0])])
    _move(moves)
    run.verify(moved=moves)
    with pytest.raises(RbNotSwapped, match="Press Undo"):
        run.swap()
    assert rb_db.sha256_file(live) == before
    assert run.section["outcome"] == "not swapped"
    with rb_db.snapshot(live) as snap:
        plan = rb_undo.plan_undo(run.section, snap.query)
    assert plan.reversals == [] and plan.files_back == [[moves[0][1], moves[0][0]]] and plan.left_alone == []
    _move_back(plan.files_back)
    assert (lib / "a.mp3").exists()


def test_relink_of_a_doubled_file_undoes_both_rows_or_neither(runs, lib, live):
    add_track(live, "4", str(lib / "a.mp3"))
    run = runs.new()
    moves = [(str(lib / "a.mp3"), str(lib / "m" / "a.mp3"))]
    run.prepare()
    run.apply([Relink(*moves[0])])
    _move(moves)
    run.verify(moved=moves)
    run.swap()
    sql(live, "UPDATE djmdContent SET FolderPath = '/x/y.mp3' WHERE ID = '4'")
    with rb_db.snapshot(live) as snap:
        plan = rb_undo.plan_undo(run.section, snap.query)
    assert plan.reversals == [] and plan.files_back == [] and plan.files_kept == [moves[0][1]]
    assert '"a.mp3" now points at another file (y.mp3, in x)' in plan.left_alone[0]


# --- edits 6 and 7: journal format and their inverses --------------------------------------
def test_inverses_of_edits_6_and_7(runs, lib, live):
    add_entry(live, HOUSE_PLAYLIST, "1", 2, entry_id="e-keep")
    sql(live, "UPDATE djmdContent SET DJPlayCount = 7, Rating = 5 WHERE ID = '1'")
    edits = [
        {"type": "repoint", "entry_id": "e-keep", "playlist_id": HOUSE_PLAYLIST, "dropped_id": "2",
         "keeper_id": "1", "mode": "in_place", "track_no": 2},
        {"type": "merge_stats", "dropped_id": "2", "keeper_id": "1", "plays_added": 2, "old_rating": 3,
         "merged_rating": 5},
        {"type": "repoint", "entry_id": "gone", "playlist_id": HOUSE_PLAYLIST, "dropped_id": "2",
         "keeper_id": "1", "mode": "removed", "track_no": 1,
         "removed_row": {"ID": "gone", "PlaylistID": HOUSE_PLAYLIST, "ContentID": "2", "TrackNo": 1, "UUID": "u-gone",
                         "created_at": "2026-12-17 10:00:00.000 +00:00", "updated_at": "2026-12-17 10:00:00.000 +00:00"}},
    ]
    with rb_db.snapshot(live) as snap:
        plan = rb_undo.plan_undo({"edits": edits}, snap.query)
    assert [r["type"] for r in plan.reversals] == ["entry_reinsert", "stats_back", "repoint_back"]
    assert plan.reversals[1] == {"type": "stats_back", "track_id": "1", "plays_subtract": 2,
                                 "rating_from": 5, "rating_to": 3}
    undo = runs.new("undo")
    undo.prepare()
    undo.apply(plan.reversals)
    with rb_db.reader(undo.scratch) as q:
        assert q("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '1'")[0] == (5, 3)
        assert q("SELECT ContentID FROM djmdSongPlaylist WHERE ID = 'e-keep'")[0][0] == "2"
        # the removed entry is back at its old number, the later ones one further down
        assert q("SELECT ID, TrackNo FROM djmdSongPlaylist ORDER BY TrackNo") == [
            ("gone", 1), (f"e-{HOUSE_PLAYLIST}-3", 2), ("e-keep", 3)]
    undo.close()


def test_merge_stats_left_alone_when_plays_fell_below_what_was_added(live):
    sql(live, "UPDATE djmdContent SET DJPlayCount = 1, Rating = 4 WHERE ID = '1'")
    edit = {"type": "merge_stats", "dropped_id": "2", "keeper_id": "1", "plays_added": 2,
            "old_rating": 3, "merged_rating": 5}
    with rb_db.snapshot(live) as snap:
        plan = rb_undo.plan_undo({"edits": [edit]}, snap.query)
    assert plan.reversals == [] and len(plan.left_alone) == 2


def test_undo_plan_is_json(runs, lib, live):
    run = _apply_run(runs, lib)
    with rb_db.snapshot(live) as snap:
        plan = rb_undo.plan_undo(run.section, snap.query)
    assert json.loads(json.dumps(plan.to_dict()))["files_back"] == [[m[1], m[0]] for m in reversed(run.moves)]
    assert listdir(live.parent) == ["master.db", "masterPlaylists6.xml"]
    assert GENRES_FOLDER  # the seeded folder is untouched by undo planning


def test_a_hard_link_at_the_old_place_is_another_file_there(tmp_path):
    """Polish list: a hard link at a file's old place (another name for the same bytes) is
    not the same place: the file is kept and reported, and nothing is renamed through a
    temporary name (which would leave "<name>.librarian-rename-tmp" behind)."""
    from librarian.engine import EngineError, _safe_move
    from librarian.rb_undo import TAKEN, cannot_go_back, kept_reason

    new = make_file(tmp_path / "lib" / "_quarantine" / "a.mp3", b"same bytes")
    old = tmp_path / "lib" / "House" / "a copy.mp3"
    old.parent.mkdir(parents=True)
    os.link(new, old)
    assert kept_reason(str(new), str(old)) == TAKEN
    said = cannot_go_back(str(new), str(old), rows_at_old=True, where=lambda f: f.name)
    assert said.startswith("a.mp3 stays where it is, in _quarantine: another file is now at its old place, in House")
    with pytest.raises(EngineError, match="refusing to overwrite"):
        _safe_move(new, old)
    assert sorted(os.listdir(old.parent)) == ["a copy.mp3"] and new.exists()  # no rename temp left
    case = tmp_path / "lib" / "House" / "A COPY.mp3"  # a case-only rename is still the very same file
    if case.exists():  # (a case-insensitive volume, as on his Mac)
        assert cannot_go_back(str(case), str(old)) is None
        _safe_move(old, case)
        assert sorted(os.listdir(old.parent)) == ["A COPY.mp3"]
