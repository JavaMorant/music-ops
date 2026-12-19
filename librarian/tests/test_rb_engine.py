"""The engine with Rekordbox's database (rulings W5, W9, W10, W12, W13), on a test
database built from the real schema's DDL standing in for the live master.db.

A "Rekordbox session" is simulated by writing to the stand-in live file with plain
SQL after a run, as Rekordbox does at launch, hourly and on stick plug-in.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

import pytest
from conftest import tree_digest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_track, build_db, fake_probes, make_file, sql,
)

from librarian import engine, rb_db, rb_run
from librarian.engine import DbSwapError, EngineError, PartialApplyError, UndoPartialError, apply_plan, undo_run
from librarian.journal import APPLIED, DONE, REVERTED, UNDONE, Journal, list_runs, load_journal, write_journal
from librarian.model import MOVE, QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import AddToPlaylist, AddTrack, CreatePlaylist, SetGenre, edit_to_dict


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    lib = tmp_path / "lib"
    for name in ("a.mp3", "b.mp3", "c.mp3"):
        make_file(lib / name, name.encode() * 10)
    make_file(lib / "in" / "new.mp3", b"new" * 10)
    return lib


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "a.mp3"), genre=HOUSE_GENRE)
    add_track(db, "2", str(lib / "b.mp3"), genre=HOUSE_GENRE)
    add_track(db, "4", str(lib / "B.mp3"), genre=HOUSE_GENRE)  # a doubled file, folder case only
    add_track(db, "3", str(lib / "c.mp3"), genre=HOUSE_GENRE)
    add_entry(db, HOUSE_PLAYLIST, "3", 1)
    return db


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


def _plan(lib: Path, *, edits=True) -> Plan:
    new = str(lib / "in" / "new.mp3")
    actions = [Action(MOVE, lib / "a.mp3", lib / "m" / "a.mp3", "file it"),
               Action(QUARANTINE, lib / "b.mp3", lib / "_quarantine" / "b.mp3", "duplicate")]
    rb_edits = [edit_to_dict(e) for e in (
        AddTrack(new), SetGenre("Gqom", track_path=new), SetGenre("Gqom", track_id="3"),
        CreatePlaylist("Librarian test"), AddToPlaylist(track_id="1", playlist_name="Librarian test"),
        AddToPlaylist(track_path=new, playlist_name="Librarian test"))] if edits else None
    return Plan(library_root=lib, actions=actions, rekordbox_db=True, rb_edits=rb_edits)


def _apply(plan, runs, live, **kw):
    return apply_plan(plan, runs, rb_live=live, rb_probes=kw.pop("probes", fake_probes()), **kw)


def _undo(journal, runs, live, probes=None):
    return undo_run(journal.run_id, runs, rb_live=live, rb_probes=probes or fake_probes())


def _rows(live: Path) -> dict:
    with rb_db.snapshot(live) as snap:
        return {cid: (fp, g) for cid, fp, g in snap.query("SELECT ID, FolderPath, GenreID FROM djmdContent")}


def _entries(live: Path, name: str) -> list:
    with rb_db.snapshot(live) as snap:
        return snap.query("SELECT e.ContentID, e.TrackNo FROM djmdSongPlaylist e JOIN djmdPlaylist p "
                          "ON p.ID = e.PlaylistID WHERE p.Name = ? ORDER BY e.TrackNo", (name,))


# --- apply ----------------------------------------------------------------------------------
def test_db_run_moves_files_relinks_every_row_and_swaps(lib, live, runs):
    xml = live.with_name("masterPlaylists6.xml").read_bytes()
    journal = _apply(_plan(lib), runs, live)
    assert journal.status == APPLIED and journal.run_dir.parent == runs
    section = journal.rekordbox_db
    assert section["outcome"] == "swapped" and rb_db.sha256_file(live) == section["after_hash"]
    rows = _rows(live)
    assert rows["1"][0] == str(lib / "m" / "a.mp3")
    # The quarantined file takes both of its rows with it (W14.1, W15).
    assert rows["2"][0] == rows["4"][0] == str(lib / "_quarantine" / "b.mp3")
    assert [r["type"] for r in section["edits"]][:2] == ["relink", "relink"]
    assert len(_entries(live, "Librarian test")) == 2
    assert live.with_name("masterPlaylists6.xml").read_bytes() == xml
    assert sorted(os.listdir(live.parent)) == ["master.db", "masterPlaylists6.xml"]
    assert (journal.run_dir / "rekordbox-db" / "master.db").is_file()  # the backup
    assert load_journal(journal.run_dir).rekordbox_db == section


def test_db_run_with_edits_only(lib, live, runs):
    plan = Plan(library_root=lib, actions=[], rekordbox_db=True,
                rb_edits=[edit_to_dict(SetGenre("Amapiano", track_id="3"))])
    journal = _apply(plan, runs, live)
    assert journal.rekordbox_db["outcome"] == "swapped"
    with rb_db.snapshot(live) as snap:
        assert snap.query("SELECT g.Name FROM djmdContent c JOIN djmdGenre g ON g.ID = c.GenreID "
                          "WHERE c.ID = '3'") == [("Amapiano",)]


def test_guard_refusal_changes_nothing_and_writes_no_run(lib, live, runs):
    before, live_hash = tree_digest(lib), rb_db.sha256_file(live)
    with pytest.raises(EngineError, match="Quit Rekordbox"):
        _apply(_plan(lib), runs, live, probes=fake_probes(processes=["rekordbox"]))
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash
    assert list_runs(runs) == []


def test_space_is_checked_before_the_run(lib, live, runs):
    with pytest.raises(EngineError, match="free"):
        _apply(_plan(lib), runs, live, probes=fake_probes(free=10))
    assert list_runs(runs) == []


def test_db_runs_live_in_the_librarys_runs_folder(lib, live, tmp_path):
    with pytest.raises(EngineError, match="runs folder"):
        _apply(_plan(lib), tmp_path / "elsewhere", live)


def test_db_run_refuses_when_the_librarys_drive_is_gone(tmp_path, live):
    gone = tmp_path / "Volumes" / "SSD" / "lib"
    plan = Plan(library_root=gone, actions=[], rekordbox_db=True,
                rb_edits=[edit_to_dict(CreatePlaylist("X"))])
    with pytest.raises(EngineError, match="not connected"):
        _apply(plan, db_runs_dir(gone), live)
    assert not (tmp_path / "Volumes").exists()


@pytest.mark.parametrize("edit,match", [
    ({"type": "relink", "old_path": "/x", "new_path": "/y"}, "relinks follow the file moves"),
    ({"type": "merge_stats"}, "malformed"),
    ({"type": "track_move"}, "may list only"),
    ({"type": "genre", "colour": "red"}, "malformed"),
])
def test_plan_edits_refuse_what_the_rulings_do_not_allow(lib, live, runs, edit, match):
    plan = Plan(library_root=lib, actions=[], rekordbox_db=True, rb_edits=[edit])
    with pytest.raises(EngineError, match=match):
        _apply(plan, runs, live)


def test_a_moved_file_gets_its_row_in_a_second_run(lib, live, runs):
    plan = Plan(library_root=lib, actions=[Action(MOVE, lib / "in" / "new.mp3", lib / "m" / "new.mp3", "x")],
                rekordbox_db=True, rb_edits=[edit_to_dict(AddTrack(str(lib / "m" / "new.mp3")))])
    with pytest.raises(EngineError, match="second run"):
        _apply(plan, runs, live)


def test_chained_moves_are_refused_in_a_db_run(lib, live, runs):
    plan = Plan(library_root=lib, rekordbox_db=True, actions=[
        Action(MOVE, lib / "c.mp3", lib / "d.mp3", "x"), Action(MOVE, lib / "a.mp3", lib / "c.mp3", "x")])
    with pytest.raises(EngineError, match="already exists"):  # the engine's preflight
        _apply(plan, runs, live)


def test_edits_without_the_db_flag_are_refused(lib, live, runs):
    plan = Plan(library_root=lib, actions=[], rb_edits=[edit_to_dict(CreatePlaylist("X"))])
    with pytest.raises(EngineError, match="does not ask"):
        apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())


def test_run_whose_database_step_fails_leaves_live_untouched_and_undoable(lib, live, runs, monkeypatch):
    before, live_hash = tree_digest(lib), rb_db.sha256_file(live)

    def bad_verify(self, moved=()):
        assert moved, "verify runs after the file moves"
        raise rb_db.RbNotSwapped("The library update failed its checks: simulated.")

    monkeypatch.setattr(rb_db.DbRun, "verify", bad_verify)
    with pytest.raises(PartialApplyError, match="Relocate") as exc:
        _apply(_plan(lib), runs, live)
    journal = exc.value.journal
    assert not isinstance(exc.value, DbSwapError)
    assert rb_db.sha256_file(live) == live_hash  # the live database never changed
    assert all(a.status == DONE for a in journal.actions)  # but the files had moved
    assert load_journal(journal.run_dir).rekordbox_db["outcome"] == "not swapped"
    monkeypatch.undo()
    undone = _undo(journal, runs, live)
    assert undone.status == UNDONE
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash


def test_guard_d_e_and_the_edits_come_before_the_journal(lib, live, runs, monkeypatch):
    """W9's order: guard -> backup -> d, e on the backup -> scratch -> the edits ->
    journal. A refusal there has changed nothing and leaves no run to undo."""
    before, live_hash = tree_digest(lib), rb_db.sha256_file(live)
    monkeypatch.setattr(rb_db, "KNOWN_FINGERPRINTS", {"0" * 16: "not this one"})
    with pytest.raises(EngineError, match="format") as exc:
        _apply(_plan(lib), runs, live)
    assert not isinstance(exc.value, PartialApplyError)
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash
    assert list_runs(runs) == []
    monkeypatch.undo()
    plan = _plan(lib, edits=False)
    plan.rb_edits = [edit_to_dict(SetGenre("Gqom", track_id="99"))]  # no such track
    with pytest.raises(EngineError, match="No Rekordbox track 99") as exc:
        _apply(plan, runs, live)
    assert not isinstance(exc.value, PartialApplyError)
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash
    assert list_runs(runs) == []


def test_failure_at_the_swap_is_a_distinct_error_settled_by_hashes(lib, live, runs, monkeypatch):
    real_replace = os.replace

    def replace_then_die(src, dst):
        real_replace(src, dst)
        if str(dst) == str(live):
            raise OSError("power cut")

    monkeypatch.setattr(rb_db.os, "replace", replace_then_die)
    with pytest.raises(DbSwapError, match="Do not press Undo") as exc:
        _apply(_plan(lib), runs, live)
    assert not isinstance(exc.value, PartialApplyError)
    monkeypatch.undo()
    run_dir = exc.value.journal.run_dir
    assert load_journal(run_dir).rekordbox_db["outcome"] is None
    # The next run or undo settles it first: the live hash is the after-hash.
    assert rb_run.settle_unfinished(runs, live=live)
    settled = load_journal(run_dir)
    assert settled.rekordbox_db["outcome"] == "swapped" and settled.status == APPLIED
    assert _undo(settled, runs, live).status == UNDONE
    assert _rows(live)["1"][0] == str(lib / "a.mp3") and (lib / "a.mp3").exists()


def test_unfinished_run_with_the_before_hash_settles_as_not_swapped(lib, live, runs):
    journal = _apply(_plan(lib, edits=False), runs, live)
    # Pretend the process died before its swap: put the old library back, clear the outcome.
    backup = journal.rekordbox_db["backup"]
    with open(backup, "rb") as f, open(live, "wb") as g:
        g.write(f.read())
    journal.rekordbox_db["outcome"] = None
    journal.status = "applying"
    write_journal(journal)
    undone = _undo(journal, runs, live)  # settles first, then a file-only undo
    assert undone.rekordbox_db["outcome"] == "not swapped" and undone.status == UNDONE
    assert (lib / "a.mp3").exists() and (lib / "b.mp3").exists()


# --- undo ------------------------------------------------------------------------------------
def test_undo_straight_after_a_run_reverses_everything(lib, live, runs):
    before = tree_digest(lib)
    rows_before = _rows(live)
    journal = _apply(_plan(lib), runs, live)
    undone = _undo(journal, runs, live)
    assert undone.status == UNDONE and all(a.status == REVERTED for a in undone.actions)
    assert tree_digest(lib) == before
    rows = _rows(live)
    assert {k: rows[k] for k in rows_before} == rows_before
    added = journal.rekordbox_db["edits"][2]["track_id"]
    assert rows[added][0] == str(lib / "in" / "new.mp3")  # created rows are kept
    assert _entries(live, "Librarian test") == []  # the playlist stays, empty
    report = undone.rekordbox_db["undos"][-1]["undo_plan"]
    assert report["left_alone"] == [] and report["remove_in_rekordbox"][0]["track_id"] == added


def test_undo_after_a_rekordbox_session_reverses_only_untouched_edits(lib, live, runs):
    journal = _apply(_plan(lib), runs, live)
    # A Rekordbox session: he relocates the quarantined dup's first row and regenres track 3.
    sql(live, "UPDATE djmdContent SET FolderPath = ? WHERE ID = '2'", (str(lib / "elsewhere.mp3"),))
    sql(live, "UPDATE djmdContent SET GenreID = '999' WHERE ID = '3'")
    sql(live, "UPDATE agentRegistry SET int_1 = int_1 + 5 WHERE registry_id = 'localUpdateCount'")
    undone = _undo(journal, runs, live)
    rows = _rows(live)
    assert rows["1"][0] == str(lib / "a.mp3") and (lib / "a.mp3").exists()
    # b.mp3's file and all of its rows are left alone (per file, not per row).
    assert (lib / "_quarantine" / "b.mp3").exists() and not (lib / "b.mp3").exists()
    assert rows["4"][0] == str(lib / "_quarantine" / "b.mp3") and rows["3"][1] == "999"
    status = {str(a.action.src.name): a.status for a in undone.actions}
    assert status == {"a.mp3": REVERTED, "b.mp3": DONE}
    report = undone.rekordbox_db["undos"][-1]["undo_plan"]
    assert any("stays where it is" in s for s in report["left_alone"])
    assert any(s.startswith("The genre of") and "stays as it is" in s for s in report["left_alone"])
    assert not any(re.search(r"track \d", s, re.I) for s in report["left_alone"])


def test_undo_partial_is_finished_by_a_second_undo(lib, live, runs, monkeypatch):
    before = tree_digest(lib)
    journal = _apply(_plan(lib), runs, live)
    after_run = rb_db.sha256_file(live)
    calls = {"n": 0}
    real_verify = rb_db.DbRun.verify

    def verify_fails_once(self, moved=()):
        calls["n"] += 1
        if calls["n"] == 1:
            raise rb_db.RbNotSwapped("simulated check failure")
        return real_verify(self, moved)

    monkeypatch.setattr(rb_db.DbRun, "verify", verify_fails_once)
    with pytest.raises(UndoPartialError, match="run the same undo again"):
        _undo(journal, runs, live)
    partial = load_journal(journal.run_dir)
    assert partial.rekordbox_db["undos"][-1]["outcome"] == "undo-partial" and partial.status != UNDONE
    assert rb_db.sha256_file(live) == after_run  # not swapped
    assert tree_digest(lib) == before  # the files were already put back
    undone = _undo(partial, runs, live)  # finishes without moving them again
    assert undone.status == UNDONE and len(undone.rekordbox_db["undos"]) == 2
    assert _rows(live)["1"][0] == str(lib / "a.mp3") and tree_digest(lib) == before


def test_interrupted_undo_is_settled_before_the_next_undo(lib, live, runs):
    journal = _apply(_plan(lib), runs, live)
    undone = _undo(journal, runs, live)
    # Pretend the undo died just after its swap: outcome missing, status not yet undone.
    undone.rekordbox_db["undos"][-1]["outcome"] = None
    undone.status = "applied"
    for a in undone.actions:
        a.status = DONE
    write_journal(undone)
    assert rb_run.settle_unfinished(runs, live=live)
    settled = load_journal(journal.run_dir)
    assert settled.status == UNDONE and all(a.status == REVERTED for a in settled.actions)


def test_undo_is_newest_first(lib, live, runs):
    first = _apply(_plan(lib, edits=False), runs, live)
    second = _apply(Plan(library_root=lib, actions=[Action(MOVE, lib / "c.mp3", lib / "m" / "c.mp3", "x")],
                         rekordbox_db=True), runs, live)
    with pytest.raises(EngineError, match=f"newer run {second.run_id}"):
        _undo(first, runs, live)
    _undo(second, runs, live)
    assert _undo(first, runs, live).status == UNDONE


def test_undo_guard_refuses_while_rekordbox_runs(lib, live, runs):
    journal = _apply(_plan(lib), runs, live)
    with pytest.raises(EngineError, match="Quit Rekordbox"):
        _undo(journal, runs, live, probes=fake_probes(processes=["rekordbox"]))
    assert (lib / "m" / "a.mp3").exists()
    assert not load_journal(journal.run_dir).rekordbox_db.get("undos")


# --- journal (W12) and the XML branch (W9) -----------------------------------------------------
def test_journal_round_trips_its_rekordbox_db_section(tmp_path):
    section = {"format": 1, "kind": "run", "edits": [{"type": "genre", "track_id": "1"}],
               "outcome": "swapped", "undos": [{"kind": "undo", "outcome": "undo-partial"}]}
    j = Journal(run_id="r", library_root=tmp_path, actions=[], rekordbox_db=section, run_dir=tmp_path)
    data = json.loads(json.dumps(j.to_dict()))
    assert data["rekordbox_db"] == section
    assert Journal.from_dict(data).rekordbox_db == section
    write_journal(j)
    assert load_journal(tmp_path).rekordbox_db == section
    old = {k: v for k, v in data.items() if k != "rekordbox_db"}  # journals from before
    assert Journal.from_dict(old).rekordbox_db is None


def test_xml_restore_branch_refuses_a_database(lib, runs, tmp_path):
    db = make_file(tmp_path / "rb" / "master.db", b"live bytes")
    backup = make_file(tmp_path / "bk" / "master.db", b"old bytes")
    run_dir = runs / "20261217-120000-abcdef"
    j = Journal(run_id=run_dir.name, library_root=lib, actions=[], status=APPLIED, run_dir=run_dir,
                rekordbox={"original": str(db), "backup": str(backup), "rewritten": True})
    write_journal(j)
    with pytest.raises(EngineError, match="never restored by copy"):
        undo_run(j.run_id, runs)
    assert db.read_bytes() == b"live bytes"


def test_unreadable_journal_is_listed_as_broken(runs):
    (runs / "20261217-000000-aaaaaa").mkdir(parents=True)
    (runs / "20261217-000000-aaaaaa" / "journal.json").write_text("{not json")
    broken: list = []
    assert list_runs(runs, broken=broken) == []
    assert len(broken) == 1 and "cannot be read" in broken[0].message


def test_plan_round_trips_its_database_fields(lib):
    plan = _plan(lib)
    again = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
    assert again.rekordbox_db is True and again.rb_edits == plan.rb_edits
    assert Plan.from_dict({**plan.to_dict(), "rekordbox_db": None, "rb_edits": None}).rekordbox_db is False


def test_file_only_runs_are_unchanged(library, runs_dir):
    from librarian.planner import build_plan

    journal = apply_plan(build_plan(library), runs_dir)
    assert journal.rekordbox_db is None and "rekordbox_db" in journal.to_dict()
    assert undo_run(journal.run_id, runs_dir).status == UNDONE


def test_preview_prints_edits_without_committing(lib, live):
    live_hash = rb_db.sha256_file(live)
    records = rb_run.preview(_plan(lib), live)
    assert [r["type"] for r in records] == ["relink", "relink", "track_add", "genre", "genre",
                                            "playlist_create", "playlist_add", "playlist_add"]
    assert len(records[1]["rows"]) == 2
    assert rb_db.sha256_file(live) == live_hash
    assert sorted(os.listdir(live.parent)) == ["master.db", "masterPlaylists6.xml"]


def test_guard_status_in_plain_words(lib, live):
    ok, lines = rb_run.guard_status(live, fake_probes(), library=lib)
    assert ok and lines[0].startswith("Ready")
    ok, lines = rb_run.guard_status(live, fake_probes(processes=["rekordboxAgent"]), library=lib)
    assert not ok and "Activity Monitor" in lines[0]


def test_engine_keeps_safe_move_for_db_undo(lib, live, runs, monkeypatch):
    """A db undo moves files back through the engine's never-clobber move. (A file that
    is already at the old place when the undo is planned is kept instead: see the gate's
    must-fix 1 tests below. This one appears after the plan, just before the move.)"""
    from librarian import rb_undo

    journal = _apply(_plan(lib, edits=False), runs, live)
    real_plan = rb_undo.plan_undo

    def plan_then_a_file_appears(section, q, **kw):
        plan = real_plan(section, q, **kw)
        make_file(lib / "a.mp3", b"someone put a file here")
        return plan

    monkeypatch.setattr(rb_undo, "plan_undo", plan_then_a_file_appears)
    with pytest.raises(UndoPartialError, match="refusing to overwrite"):
        _undo(journal, runs, live)
    assert (lib / "a.mp3").read_bytes() == b"someone put a file here"
    assert engine._safe_move is not None


def test_case_only_rename_relinks_and_undoes(lib, live, runs):
    plan = Plan(library_root=lib, actions=[Action(MOVE, lib / "c.mp3", lib / "C.mp3", "case")],
                rekordbox_db=True)
    journal = _apply(plan, runs, live)
    assert _rows(live)["3"][0] == str(lib / "C.mp3")
    _undo(journal, runs, live)
    assert _rows(live)["3"][0] == str(lib / "c.mp3")


def test_settling_without_a_library_reports_and_does_not_block(lib, live, runs, monkeypatch):
    journal = _apply(_plan(lib, edits=False), runs, live)
    journal.rekordbox_db["outcome"] = None
    write_journal(journal)
    monkeypatch.setattr(rb_db, "locate_db", lambda home: None)
    msgs = rb_run.settle_unfinished(runs)
    assert msgs and "could not be settled" in msgs[0]
    assert load_journal(journal.run_dir).rekordbox_db["outcome"] is None


def test_a_file_only_run_elsewhere_settles_the_librarys_database_runs_first(lib, live, runs, tmp_path):
    """W10 before ANY run or undo: a file-only run kept in another runs folder still
    settles an unfinished database run in the library's own folder (W5)."""
    journal = _apply(_plan(lib, edits=False), runs, live)
    journal.rekordbox_db["outcome"] = None  # the process died after its swap
    journal.status = "applying"
    write_journal(journal)
    other = tmp_path / "file-only-runs"
    plan = Plan(library_root=lib, actions=[Action(MOVE, lib / "c.mp3", lib / "m" / "c.mp3", "x")])
    file_run = apply_plan(plan, other, rb_live=live)
    settled = load_journal(journal.run_dir)
    assert settled.rekordbox_db["outcome"] == "swapped" and settled.status == APPLIED
    # And an undo from the other folder settles it too.
    settled.rekordbox_db["outcome"] = None
    write_journal(settled)
    undo_run(file_run.run_id, other, rb_live=live)
    assert load_journal(journal.run_dir).rekordbox_db["outcome"] == "swapped"


def test_tag_repairs_are_refused_in_a_database_run(lib, live, runs):
    from librarian.model import TagEdit

    before, live_hash = tree_digest(lib), rb_db.sha256_file(live)
    plan = _plan(lib, edits=False)
    plan.tag_edits = [TagEdit(lib / "c.mp3", {"genre": "Gqom"})]
    with pytest.raises(EngineError, match="Tag repairs go in their own run"):
        rb_run.DbApply(plan, runs, live=live, probes=fake_probes())  # (preflight would need real audio)
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash
    assert list_runs(runs) == []


# --- review fixes, step 2 -----------------------------------------------------------------------
def _dead_rows(live: Path, lib: Path) -> list:
    return sorted(cid for cid, (fp, _g) in _rows(live).items()
                  if fp and fp.startswith(str(lib)) and not os.path.exists(fp))


@pytest.mark.parametrize("session", ["reimport", "delete-reimport", "relocate"])
def test_a_row_rekordbox_put_at_a_moved_files_new_place_keeps_that_file(lib, live, runs, session):
    """W13 with W15: a row the run did not journal (a re-import, or another row relocated
    onto the file) points at a moved file's new place. Moving the file back would leave
    that row dead and the undo could never pass its check, so the file and its rows stay,
    and the undo finishes."""
    from rb_testdb import nfd

    journal = _apply(_plan(lib, edits=False), runs, live)
    new_a = str(lib / "m" / "a.mp3")
    if session == "reimport":  # a second row, at the NFD spelling of the new place
        add_track(live, "77", nfd(new_a))
    elif session == "delete-reimport":  # the run's row deleted and the file imported again
        sql(live, "DELETE FROM djmdContent WHERE ID = '1'")
        add_track(live, "77", new_a)
    else:  # another row relocated onto the moved file
        sql(live, "UPDATE djmdContent SET FolderPath = ? WHERE ID = '3'", (new_a,))
    undone = _undo(journal, runs, live)
    assert undone.status == UNDONE
    assert (lib / "m" / "a.mp3").exists() and not (lib / "a.mp3").exists()
    assert (lib / "b.mp3").exists()  # the other file still went back
    assert _dead_rows(live, lib) == []
    report = undone.rekordbox_db["undos"][-1]["undo_plan"]
    assert any("stays where it is" in s and "a.mp3" in s for s in report["left_alone"])


def test_undo_partial_whose_file_is_already_back_is_finished_even_with_a_new_row(lib, live, runs,
                                                                                    monkeypatch):
    """A row that appears at the new place after an undo-partial already moved the file
    back is not a reason to refuse for good: the next undo finishes (W13)."""
    before = tree_digest(lib)
    journal = _apply(_plan(lib, edits=False), runs, live)
    real_verify = rb_db.DbRun.verify
    calls = {"n": 0}

    def verify_fails_once(self, moved=()):
        calls["n"] += 1
        if calls["n"] == 1:
            raise rb_db.RbNotSwapped("simulated check failure")
        return real_verify(self, moved)

    monkeypatch.setattr(rb_db.DbRun, "verify", verify_fails_once)
    with pytest.raises(UndoPartialError):
        _undo(journal, runs, live)
    add_track(live, "77", str(lib / "m" / "a.mp3"))  # Rekordbox wrote a row there meanwhile
    undone = _undo(load_journal(journal.run_dir), runs, live)
    assert undone.status == UNDONE and tree_digest(lib) == before
    assert _rows(live)["1"][0] == str(lib / "a.mp3")


def test_a_second_undo_of_a_not_swapped_run_counts_files_already_put_back(lib, live, runs, monkeypatch):
    """W13: an action recorded as done whose source exists and whose destination is gone
    counts as already put back, also in the undo of a run whose database was never
    swapped (the engine's file-only branch)."""
    before, live_hash = tree_digest(lib), rb_db.sha256_file(live)
    monkeypatch.setattr(rb_db.DbRun, "verify", lambda self, moved=(): (_ for _ in ()).throw(
        rb_db.RbNotSwapped("simulated")))
    with pytest.raises(PartialApplyError):
        _apply(_plan(lib, edits=False), runs, live)
    monkeypatch.undo()
    journal = list_runs(runs)[0]
    assert journal.rekordbox_db["outcome"] == "not swapped"

    class Killed(BaseException):
        pass

    real_move = engine._safe_move

    def move_then_die(src, dest):
        real_move(src, dest)
        raise Killed()  # the process died before the journal said so

    monkeypatch.setattr(engine, "_safe_move", move_then_die)
    with pytest.raises(Killed):
        _undo(journal, runs, live)
    monkeypatch.undo()
    assert all(a.status == DONE for a in load_journal(journal.run_dir).actions)
    undone = _undo(journal, runs, live)
    assert undone.status == UNDONE and all(a.status == REVERTED for a in undone.actions)
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash


@pytest.mark.parametrize("spelling", ["symlink", "dotdot"])
def test_a_plan_that_spells_the_library_another_way_still_relinks_its_rows(tmp_path, lib, live, spelling):
    """W8, W14.1, W15: the rows store the library's real path; the plan reaches the same
    files through a symlinked folder or a '..'. Every row still follows its file, and
    the row is written at the file's real place."""
    if spelling == "symlink":
        root = tmp_path / "DJ"
        os.symlink(lib, root)
    else:
        root = Path(str(tmp_path / "rb" / ".." / "lib"))
    plan = Plan(library_root=root, actions=[Action(MOVE, root / "a.mp3", root / "m" / "a.mp3", "file it")],
                rekordbox_db=True)
    runs = db_runs_dir(root)
    journal = _apply(plan, runs, live)
    assert journal.rekordbox_db["outcome"] == "swapped"
    assert [r["id"] for r in journal.rekordbox_db["edits"][0]["rows"]] == ["1"]
    assert _rows(live)["1"][0] == str(lib / "m" / "a.mp3")
    assert _dead_rows(live, lib) == []
    _undo(journal, runs, live)
    assert _rows(live)["1"][0] == str(lib / "a.mp3") and (lib / "a.mp3").exists()


def test_an_unreadable_newer_journal_stops_an_undo_of_an_older_database_run(lib, live, runs):
    """Newest first (W13) cannot be checked against a journal that cannot be read
    (W10: never skipped silently): the older run's undo is refused and says why."""
    journal = _apply(_plan(lib, edits=False), runs, live)
    newer = runs / "29991231-000000-abcdef"  # sorts after every real run id
    newer.mkdir()
    (newer / "journal.json").write_text("{not json")
    with pytest.raises(EngineError, match="cannot be read"):
        _undo(journal, runs, live)
    assert (lib / "m" / "a.mp3").exists()
    (newer / "journal.json").unlink()
    older = runs / "20000101-000000-abcdef"  # an older broken journal does not stop it
    older.mkdir()
    (older / "journal.json").write_text("{not json")
    assert _undo(journal, runs, live).status == UNDONE


# --- gate step 2: undo decides from the disk before anything moves (M1; W13, W15) ------------
def _three(lib: Path) -> Plan:
    return Plan(library_root=lib, rekordbox_db=True,
                actions=[Action(MOVE, lib / n, lib / "m" / n, "file it") for n in ("a.mp3", "b.mp3", "c.mp3")])


def _disturb(lib: Path, case: str, name: str) -> None:
    if case == "old-place-taken":  # the same name downloaded again where it was filed from
        make_file(lib / name, b"a different download of the same name")
    elif case == "renamed":  # renamed by hand: at neither journaled place
        os.rename(lib / "m" / name, lib / "m" / f"renamed by him {name}")
    else:  # "moved-elsewhere" (the earlier recheck's b_file_gone.py)
        (lib / "elsewhere").mkdir(exist_ok=True)
        os.rename(lib / "m" / name, lib / "elsewhere" / name)


@pytest.mark.parametrize("which", ["a.mp3", "c.mp3"])
@pytest.mark.parametrize("case", ["old-place-taken", "renamed", "moved-elsewhere"])
def test_undo_keeps_a_file_that_cannot_go_back_and_finishes_the_rest(lib, live, runs, case, which):
    """Gate must-fix 1: one file that cannot go back no longer stops the undo for good
    with the files already moved back left with dead rows. It is decided from the disk
    before anything moves: that file is kept and reported, its rows are not relinked,
    everything else completes, and a second undo finds nothing left to do."""
    journal = _apply(_three(lib), runs, live)
    rows_run = _rows(live)
    _disturb(lib, case, which)
    dead_before = _dead_rows(live, lib)
    undone = _undo(journal, runs, live)
    assert undone.status == UNDONE
    rows = _rows(live)
    others = [n for n in ("a.mp3", "b.mp3", "c.mp3") if n != which]
    ids = {"a.mp3": "1", "b.mp3": "2", "c.mp3": "3"}
    for n in others:  # everything else went back, rows and files
        assert (lib / n).exists() and not (lib / "m" / n).exists()
        assert rows[ids[n]][0] == str(lib / n)
    assert rows[ids[which]][0] == rows_run[ids[which]][0] == str(lib / "m" / which)  # not relinked
    assert _dead_rows(live, lib) == dead_before  # the undo made no row dead
    if case == "old-place-taken":
        assert (lib / which).read_bytes() == b"a different download of the same name"
        assert (lib / "m" / which).exists()
    status = {a.action.src.name: a.status for a in undone.actions}
    assert status[which] == DONE and all(status[n] == REVERTED for n in others)
    report = undone.rekordbox_db["undos"][-1]["undo_plan"]
    assert report["files_kept"] == [str(lib / "m" / which)]
    said = [s for s in report["left_alone"] if which in s]
    assert said and ("another file" in said[0] if case == "old-place-taken" else "not at its old place" in said[0])
    assert str(lib) not in said[0] and "in your library" in said[0]  # places in short form (G10)
    assert len(undone.rekordbox_db["undos"]) == 1  # one undo, no undo-partial
    after = (tree_digest(lib), rb_db.sha256_file(live))
    with pytest.raises(EngineError, match="already been undone"):
        _undo(undone, runs, live)
    assert (tree_digest(lib), rb_db.sha256_file(live)) == after


@pytest.mark.parametrize("case", ["old-place-taken", "renamed", "moved-elsewhere"])
def test_undo_of_a_run_that_never_swapped_keeps_a_file_that_cannot_go_back(lib, live, runs, monkeypatch,
                                                                           case):
    """The same rule in the engine's file-only branch (a database run that was never
    swapped): decided from the disk before anything moves."""
    live_hash = rb_db.sha256_file(live)
    monkeypatch.setattr(rb_db.DbRun, "verify", lambda self, moved=(): (_ for _ in ()).throw(
        rb_db.RbNotSwapped("simulated")))
    with pytest.raises(PartialApplyError):
        _apply(_three(lib), runs, live)
    monkeypatch.undo()
    journal = list_runs(runs)[0]
    assert journal.rekordbox_db["outcome"] == "not swapped"
    _disturb(lib, case, "a.mp3")
    undone = _undo(journal, runs, live)
    assert undone.status == UNDONE
    for n in ("b.mp3", "c.mp3"):
        assert (lib / n).exists() and not (lib / "m" / n).exists()
    status = {a.action.src.name: a.status for a in undone.actions}
    assert status == {"a.mp3": DONE, "b.mp3": REVERTED, "c.mp3": REVERTED}
    if case == "old-place-taken":
        assert (lib / "a.mp3").read_bytes() == b"a different download of the same name"
        assert (lib / "m" / "a.mp3").exists()
    kept = undone.rekordbox_db["files_left_alone"]
    assert len(kept) == 1 and "a.mp3" in kept[0]
    # Never swapped: its tracks point at the OLD place, and the sentence says so and what to do
    # (polish list: never "where the librarian last put it" here); places in short form (G10).
    if case == "old-place-taken":
        assert "now point at that other file" in kept[0] and "use Relocate on them and point them at a.mp3" in kept[0]
    else:
        assert "still point at its old place, in the top of your library" in kept[0] and "Relocate" in kept[0]
    assert "where the librarian last put it" not in kept[0] and str(lib) not in kept[0]
    assert rb_db.sha256_file(live) == live_hash
    after = tree_digest(lib)
    with pytest.raises(EngineError, match="already been undone"):
        _undo(undone, runs, live)
    assert tree_digest(lib) == after


# --- gate step 2: one lock between processes (M2; W10) -------------------------------------------
BUSY = "Another librarian run is updating Rekordbox right now. Wait for it to finish, then try again."


@pytest.fixture
def held(live):
    """The live database's lock, held as another process holds it: on an open file
    description of its own (flock locks conflict between descriptions)."""
    import fcntl

    path = rb_run.lock_path(live)
    assert path.parent != live.parent and "Librarian" in path.parts  # never beside master.db
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    yield fd
    with contextlib.suppress(OSError):
        os.close(fd)


def _lock_is_free(live) -> bool:
    import fcntl

    fd = os.open(rb_run.lock_path(live), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def test_apply_refuses_while_another_process_holds_the_lock(lib, live, runs, held):
    before, live_hash = tree_digest(lib), rb_db.sha256_file(live)
    with pytest.raises(EngineError) as exc:
        _apply(_plan(lib), runs, live)
    assert str(exc.value) == BUSY and not isinstance(exc.value, PartialApplyError)
    assert tree_digest(lib) == before and rb_db.sha256_file(live) == live_hash
    assert list_runs(runs) == []
    os.close(held)
    assert _apply(_plan(lib), runs, live).status == APPLIED
    assert _lock_is_free(live)  # held only until apply returns


def test_undo_refuses_while_another_process_holds_the_lock(lib, live, runs):
    import fcntl

    journal = _apply(_plan(lib), runs, live)
    after_run, files = rb_db.sha256_file(live), tree_digest(lib)
    fd = os.open(rb_run.lock_path(live), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(EngineError) as exc:
            _undo(journal, runs, live)
        assert str(exc.value) == BUSY and not isinstance(exc.value, UndoPartialError)
    finally:
        os.close(fd)
    assert rb_db.sha256_file(live) == after_run and tree_digest(lib) == files
    assert not load_journal(journal.run_dir).rekordbox_db.get("undos")
    assert _undo(journal, runs, live).status == UNDONE
    assert _lock_is_free(live)


def test_settling_leaves_a_run_that_is_still_working_alone(lib, live, runs):
    """A second command must not settle a run in flight ("not swapped: press Undo")."""
    import fcntl

    journal = _apply(_plan(lib, edits=False), runs, live)
    journal.rekordbox_db["outcome"], journal.status = None, "applying"  # as while it works
    write_journal(journal)
    fd = os.open(rb_run.lock_path(live), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        msgs = rb_run.settle_unfinished(runs, live=live)
        assert msgs and "running now" in msgs[0] and "Undo" not in msgs[0]
        assert load_journal(journal.run_dir).rekordbox_db["outcome"] is None
        assert rb_run.running_now(live) is True
        # A file-only run elsewhere still goes ahead, and leaves that run alone too.
        plan = Plan(library_root=lib, actions=[Action(MOVE, lib / "c.mp3", lib / "m" / "c.mp3", "x")])
        notices: list = []
        apply_plan(plan, lib.parent / "file-only-runs", rb_live=live, notices=notices)
        assert any("running now" in n for n in notices)
        assert load_journal(journal.run_dir).rekordbox_db["outcome"] is None
    finally:
        os.close(fd)
    assert rb_run.running_now(live) is False
    assert rb_run.settle_unfinished(runs, live=live)  # settled once it has finished
    assert load_journal(journal.run_dir).rekordbox_db["outcome"] == "swapped"


def test_the_lock_is_released_when_a_run_fails(lib, live, runs, monkeypatch):
    monkeypatch.setattr(rb_db.DbRun, "verify", lambda self, moved=(): (_ for _ in ()).throw(
        rb_db.RbNotSwapped("simulated")))
    with pytest.raises(PartialApplyError):
        _apply(_plan(lib), runs, live)
    assert _lock_is_free(live)


# --- gate step 2, should-fix 1: words on failure ---------------------------------------------------
def test_an_undo_refused_before_anything_changed_says_so_and_records_no_undo_partial(lib, live, runs,
                                                                                     monkeypatch):
    journal = _apply(_plan(lib), runs, live)
    files, after_run = tree_digest(lib), rb_db.sha256_file(live)
    monkeypatch.setattr(rb_db, "KNOWN_FINGERPRINTS", {"0" * 16: "not this one"})
    for _ in (1, 2):  # a second try says the same and still records nothing
        with pytest.raises(EngineError) as exc:
            _undo(journal, runs, live)
        msg = str(exc.value)
        assert not isinstance(exc.value, UndoPartialError)
        assert msg.startswith(f"The undo of run {journal.run_id} did not start: Rekordbox has changed "
                              "its database format")
        assert "Nothing was changed" in msg and "partway" not in msg and "Press Undo" not in msg
        assert load_journal(journal.run_dir).rekordbox_db.get("undos") == []
        assert tree_digest(lib) == files and rb_db.sha256_file(live) == after_run
    monkeypatch.undo()
    assert _undo(journal, runs, live).status == UNDONE


def test_the_partway_sentence_names_the_bare_cause_and_what_to_do(lib, live, runs, monkeypatch):
    journal = _apply(_plan(lib), runs, live)

    def final_guard_sees_rekordbox(self, moved=()):
        raise rb_db.RbNotSwapped("Rekordbox is still running (rekordbox). Quit Rekordbox and try again.")

    monkeypatch.setattr(rb_db.DbRun, "verify", final_guard_sees_rekordbox)
    with pytest.raises(UndoPartialError) as exc:
        _undo(journal, runs, live)
    assert str(exc.value) == (
        f"Undo of run {journal.run_id} stopped partway: Rekordbox is still running (rekordbox). Quit "
        "Rekordbox and try again. Your Rekordbox library was not changed. Make sure Rekordbox is closed, "
        "do not use Relocate in Rekordbox meanwhile, then run the same undo again to finish it.")
    assert "Press Undo to put any moved files back" not in str(exc.value)


def test_pyrekordbox_log_lines_do_not_reach_him(lib, live, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    rb_run.preview(_plan(lib), live)
    assert [r for r in caplog.records if r.name.startswith("pyrekordbox")] == []


def _rekordbox_starts_at_the_swap(monkeypatch):
    """Probes that see Rekordbox only once the rename has happened."""
    started = {"now": False}
    real_replace = rb_db.os.replace

    def replace(src, dst):
        real_replace(src, dst)
        if str(dst).endswith("master.db"):
            started["now"] = True

    monkeypatch.setattr(rb_db.os, "replace", replace)
    p = fake_probes()
    p.processes = lambda: ["rekordbox"] if started["now"] else []
    return p, started


def test_rekordbox_starting_at_the_swap_names_a_check_that_reads_the_run_back(lib, live, runs, monkeypatch):
    probes, started = _rekordbox_starts_at_the_swap(monkeypatch)
    journal = _apply(_plan(lib), runs, live, probes=probes)
    monkeypatch.undo()
    assert journal.rekordbox_db["post_swap"]
    warning = rb_db.POST_SWAP_WARNING
    assert "check again" not in warning and "librarian rekordbox-status --library" in warning
    ok, lines = rb_run.guard_status(live, fake_probes(), library=lib)
    assert ok and lines[-1] == (f"Checked run {journal.run_id} (Rekordbox started while it was being "
                                "written): all of its changes are in the library.")
    # Rekordbox wrote its old view of one row back: the check says so and what to do.
    sql(live, "UPDATE djmdContent SET FolderPath = ? WHERE ID = '1'", (str(lib / "a.mp3"),))
    ok, lines = rb_run.guard_status(live, fake_probes(), library=lib)
    assert lines[-1].startswith(f"Not all of the changes of run {journal.run_id} are in the library")
    assert f"librarian undo {journal.run_id} --library {lib}" in lines[-1]


def test_the_unreadable_later_run_refusal_names_its_folder_and_what_to_do(lib, live, runs):
    """Gate should-fix 6: name the run's folder and what he can do, not 'ask for help'."""
    journal = _apply(_plan(lib, edits=False), runs, live)
    newer = runs / "29991231-000000-abcdef"
    newer.mkdir()
    (newer / "journal.json").write_text("{not json")
    with pytest.raises(EngineError) as exc:
        _undo(journal, runs, live)
    msg = str(exc.value)
    assert str(newer) in msg and "ask for help" not in msg and "Nothing was changed" in msg
    assert f"move that folder out of the runs folder ({runs})" in msg and msg.endswith("then try again.")
    newer.rename(lib.parent / "moved-out")  # what the sentence says to do
    assert _undo(journal, runs, live).status == UNDONE
