"""The CLI for Rekordbox database runs (rulings W5, W17): two commands only (guard
status, print the edits), and apply/undo/runs keeping database runs in the
library's own runs folder. The library is located through a monkeypatched
``locate_db`` (W3: tests pass their own locations) and the probes are fakes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    HOUSE_GENRE, add_track, build_db, fake_probes, make_file,
)
from typer.testing import CliRunner

from librarian import rb_db, rb_run
from librarian.cli import app
from librarian.model import MOVE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import CreatePlaylist, SetGenre, edit_to_dict

runner = CliRunner()


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    make_file(tmp_path / "lib" / "a.mp3", b"a" * 50)
    return tmp_path / "lib"


@pytest.fixture
def live(tmp_path: Path, lib: Path, monkeypatch) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "a.mp3"), genre=HOUSE_GENRE)
    monkeypatch.setattr(rb_db, "locate_db", lambda home: db)
    monkeypatch.setattr(rb_run, "real_probes", lambda: fake_probes())
    return db


@pytest.fixture
def plan_file(tmp_path: Path, lib: Path) -> Path:
    plan = Plan(library_root=lib, actions=[Action(MOVE, lib / "a.mp3", lib / "m" / "a.mp3", "file it")],
                rekordbox_db=True, rb_edits=[edit_to_dict(e) for e in (
                    SetGenre("Gqom", track_id="1"), CreatePlaylist("Librarian test"))])
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan.to_dict()))
    return p


def test_status_ready_and_refused(live, lib, monkeypatch):
    r = runner.invoke(app, ["rekordbox-status", "--library", str(lib)])
    assert r.exit_code == 0 and "Ready" in r.output
    monkeypatch.setattr(rb_run, "real_probes", lambda: fake_probes(processes=["rekordbox"]))
    r = runner.invoke(app, ["rekordbox-status"])
    assert r.exit_code == 1 and "Quit Rekordbox" in r.output


def test_status_without_a_library(monkeypatch):
    monkeypatch.setattr(rb_db, "locate_db", lambda home: None)
    r = runner.invoke(app, ["rekordbox-status"])
    assert r.exit_code == 1 and "No Rekordbox library" in r.output


def test_print_the_edits_commits_nothing(live, lib, plan_file):
    before = (rb_db.sha256_file(live), sorted(os.listdir(live.parent)))
    r = runner.invoke(app, ["rekordbox-edits", str(plan_file)])
    assert r.exit_code == 0, r.output
    assert "relink 1 track row" in r.output and "'Gqom' (new genre)" in r.output
    assert "playlist 'Librarian test': create" in r.output
    assert (rb_db.sha256_file(live), sorted(os.listdir(live.parent))) == before
    assert (lib / "a.mp3").exists() and not db_runs_dir(lib).exists()


def test_apply_runs_and_undo_keep_db_runs_in_the_librarys_folder(live, lib, plan_file, tmp_path):
    r = runner.invoke(app, ["apply", str(plan_file), "--runs-dir", str(tmp_path / "elsewhere")])
    assert r.exit_code == 1 and "drop --runs-dir" in r.output
    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 0, r.output
    assert "Rekordbox library updated (3 edits)" in r.output and "--library" in r.output
    run_id = next(p.name for p in db_runs_dir(lib).iterdir())
    r = runner.invoke(app, ["runs", "--library", str(lib)])
    assert r.exit_code == 0 and run_id in r.output and "rekordbox: swapped" in r.output
    r = runner.invoke(app, ["undo", run_id, "--library", str(lib)])
    assert r.exit_code == 0, r.output
    assert (lib / "a.mp3").exists() and "stays in Rekordbox" in r.output
    r = runner.invoke(app, ["runs", "--library", str(lib)])
    assert "undo swapped" in r.output


def test_runs_shows_a_broken_journal(lib, tmp_path):
    bad = db_runs_dir(lib) / "20261217-000000-abcdef"
    bad.mkdir(parents=True)
    (bad / "journal.json").write_text("{")
    r = runner.invoke(app, ["runs", "--library", str(lib)])
    assert "broken run" in r.output and "cannot be read" in r.output


@pytest.mark.parametrize("cause,expect", [
    ("format", "Rekordbox has changed its database format"),
    ("cloud", "Cloud Library Sync looks switched on"),
    ("addexisting", "already exists"),
])
def test_a_refusal_after_the_backup_names_its_cause_and_changes_nothing(live, lib, tmp_path, monkeypatch,
                                                                         cause, expect):
    """W4, W9, W11: guard d/e and the edit rehearsal come before the journal, so their
    refusal is 'nothing changed' with its cause, never 'press Undo'."""
    from rb_testdb import sql

    edits = [CreatePlaylist("Librarian test")]
    if cause == "format":
        monkeypatch.setattr(rb_db, "KNOWN_FINGERPRINTS", {})
    elif cause == "cloud":
        sql(live, "UPDATE djmdContent SET usn = 5 WHERE ID = '1'")
    else:
        from librarian.rb_db import AddTrack

        make_file(lib / "b.mp3", b"b" * 50)
        add_track(live, "2", str(lib / "B.mp3"))
        edits = [AddTrack(str(lib / "b.mp3"))]
    plan = Plan(library_root=lib, actions=[Action(MOVE, lib / "a.mp3", lib / "m" / "a.mp3", "file it")],
                rekordbox_db=True, rb_edits=[edit_to_dict(e) for e in edits])
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan.to_dict()))
    live_hash = rb_db.sha256_file(live)
    r = runner.invoke(app, ["apply", str(p)])
    assert r.exit_code == 1
    assert expect in r.output and "nothing changed" in r.output
    assert "partially changed" not in r.output and "Press Undo" not in r.output
    assert (lib / "a.mp3").exists() and rb_db.sha256_file(live) == live_hash
    runs = db_runs_dir(lib)  # no journal: nothing to undo (its backup copy is kept, W5)
    assert not [d for d in runs.iterdir() if (d / "journal.json").exists()]


def test_a_failure_after_the_moves_names_its_cause(live, lib, plan_file, monkeypatch):
    """A 'not swapped' failure after files moved shows why, as well as how to undo."""
    def bad_verify(self, moved=()):
        raise rb_db.RbNotSwapped("The library update failed its checks: simulated cause.")

    monkeypatch.setattr(rb_db.DbRun, "verify", bad_verify)
    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 1
    assert "simulated cause" in r.output and "undo" in r.output


def _unfinish_last_run(lib: Path) -> str:
    """Make the latest database run look as if its process died after the swap."""
    from librarian.journal import list_runs, write_journal

    j = max(list_runs(db_runs_dir(lib)), key=lambda j: j.rekordbox_db["started_ns"])  # ids sort by second
    j.rekordbox_db["outcome"], j.status = None, "applying"
    write_journal(j)
    return j.run_id


def test_apply_and_undo_say_what_settling_found(live, lib, plan_file, tmp_path):
    """W10: what was found when an unfinished run is settled is said plainly on apply
    and on undo, not only by `runs --library`."""
    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 0, r.output
    first = _unfinish_last_run(lib)
    plan = Plan(library_root=lib, actions=[], rekordbox_db=True,
                rb_edits=[edit_to_dict(CreatePlaylist("Second"))])
    p2 = tmp_path / "plan2.json"
    p2.write_text(json.dumps(plan.to_dict()))
    r = runner.invoke(app, ["apply", str(p2)])
    assert r.exit_code == 0, r.output
    assert f"Run {first}: The swap happened; recorded as applied." in r.output
    second = _unfinish_last_run(lib)
    r = runner.invoke(app, ["undo", second, "--library", str(lib)])
    assert r.exit_code == 0, r.output
    assert f"Run {second}: The swap happened; recorded as applied." in r.output


def test_a_second_window_while_a_run_is_working(live, lib, plan_file):
    """Gate must-fix 2: while another process holds the live database's lock, `runs`
    shows that run as running now and does not settle it; apply and undo refuse."""
    import fcntl

    from librarian.journal import load_journal

    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 0, r.output
    run_id = _unfinish_last_run(lib)  # as it looks while its process still works
    fd = os.open(rb_run.lock_path(live), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    busy = "Another librarian run is updating Rekordbox right now. Wait for it to finish, then try again."
    try:
        r = runner.invoke(app, ["runs", "--library", str(lib)])
        assert r.exit_code == 0 and "rekordbox: running now" in r.output
        assert "press Undo" not in r.output and "Nothing was swapped" not in r.output
        assert load_journal(db_runs_dir(lib) / run_id).rekordbox_db["outcome"] is None
        r = runner.invoke(app, ["undo", run_id, "--library", str(lib)])
        assert r.exit_code == 1 and busy in r.output
        second = Plan(library_root=lib, actions=[], rekordbox_db=True,
                      rb_edits=[edit_to_dict(CreatePlaylist("Second"))])
        p2 = plan_file.with_name("plan2.json")
        p2.write_text(json.dumps(second.to_dict()))
        r = runner.invoke(app, ["apply", str(p2)])
        assert r.exit_code == 1 and busy in r.output
    finally:
        os.close(fd)
    assert load_journal(db_runs_dir(lib) / run_id).rekordbox_db["outcome"] is None
    r = runner.invoke(app, ["runs", "--library", str(lib)])
    assert "rekordbox: swapped" in r.output and "running now" not in r.output


def test_rekordbox_starting_at_the_swap_names_the_check_and_the_check_runs(live, lib, plan_file, monkeypatch):
    """Gate should-fix 1: 'then check again' named no check. Now the step is a named
    command, and that command reads the run's changes back from the library."""
    started = {"now": False}
    real_replace = rb_db.os.replace

    def replace(src, dst):
        real_replace(src, dst)
        if str(dst) == str(live):
            started["now"] = True

    monkeypatch.setattr(rb_db.os, "replace", replace)
    p = fake_probes()
    p.processes = lambda: ["rekordbox"] if started["now"] else []
    monkeypatch.setattr(rb_run, "real_probes", lambda: p)
    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 0, r.output
    assert "check again" not in r.output
    assert f"then run  librarian rekordbox-status --library {lib}  : it checks" in r.output
    started["now"] = False  # he quit Rekordbox
    r = runner.invoke(app, ["rekordbox-status", "--library", str(lib)])
    assert r.exit_code == 0 and "all of its changes are in the library" in r.output


# --- gate step 2, should-fix 2: sentences, not tracebacks ----------------------------------------
def _no_traceback(r) -> None:
    assert r.exception is None or isinstance(r.exception, SystemExit), repr(r.exception)
    assert "Traceback" not in r.output


def test_a_drive_that_drops_out_during_apply_is_a_sentence(live, lib, plan_file, monkeypatch):
    from librarian import engine

    real_move, gone = engine._safe_move, {"now": False}

    def move_then_drive_gone(src, dest):
        real_move(src, dest)
        gone["now"] = True
        raise PermissionError(13, "Permission denied", str(lib))

    real_write = engine.write_journal

    def write(journal):
        if gone["now"]:
            raise PermissionError(13, "Permission denied", str(lib.parent))
        real_write(journal)

    monkeypatch.setattr(engine, "_safe_move", move_then_drive_gone)
    monkeypatch.setattr(engine, "write_journal", write)
    r = runner.invoke(app, ["apply", str(plan_file)])
    _no_traceback(r)
    assert r.exit_code == 1
    assert "dropped out" in r.output and f"librarian runs --library {lib}" in r.output


def test_a_drive_that_drops_out_during_undo_is_a_sentence(live, lib, plan_file, monkeypatch):
    from librarian import engine

    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 0, r.output
    run_id = next(p.name for p in db_runs_dir(lib).iterdir())

    def drive_gone(*a, **k):
        raise PermissionError(13, "Permission denied", str(lib))

    monkeypatch.setattr(engine, "_safe_move", drive_gone)
    monkeypatch.setattr(engine, "write_journal", drive_gone)
    monkeypatch.setattr(rb_run, "write_journal", drive_gone)
    r = runner.invoke(app, ["undo", run_id, "--library", str(lib)])
    _no_traceback(r)
    assert r.exit_code == 1
    assert "dropped out" in r.output and f"librarian runs --library {lib}" in r.output


def test_undo_of_a_run_whose_journal_cannot_be_read_is_a_sentence(live, lib):
    bad = db_runs_dir(lib) / "20261217-000000-abcdef"
    bad.mkdir(parents=True)
    (bad / "journal.json").write_text("{")
    r = runner.invoke(app, ["undo", bad.name, "--library", str(lib)])
    _no_traceback(r)
    assert r.exit_code == 1 and f"journal of run {bad.name} cannot be read" in r.output
    assert "Nothing was changed" in r.output


def test_runs_and_undo_say_the_drive_is_not_connected(tmp_path):
    gone = tmp_path / "Volumes" / "SSD" / "Music" / "Library"
    r = runner.invoke(app, ["runs", "--library", str(gone)])
    _no_traceback(r)
    assert "is not connected" in r.output and "No runs recorded" not in r.output
    r = runner.invoke(app, ["undo", "20261217-000000-abcdef", "--library", str(gone)])
    _no_traceback(r)
    assert r.exit_code == 1 and "drive is not connected" in r.output and "no run found" not in r.output


def test_a_database_error_while_settling_is_a_sentence(live, lib, plan_file, monkeypatch):
    import sqlite3

    from librarian import rb_undo

    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 0, r.output
    run_id = _unfinish_last_run(lib)

    def unreadable(*a, **k):
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(rb_undo, "settle_interrupted", unreadable)
    second = plan_file.with_name("plan2.json")
    second.write_text(json.dumps(Plan(library_root=lib, actions=[], rekordbox_db=True, rb_edits=[
        edit_to_dict(CreatePlaylist("Second"))]).to_dict()))
    for args in (["runs", "--library", str(lib)], ["undo", run_id, "--library", str(lib)],
                 ["apply", str(second)]):
        r = runner.invoke(app, args)
        _no_traceback(r)
        assert "could not be read" in r.output, args


def test_runs_with_only_a_broken_journal_says_what_to_do_and_not_no_runs(lib, live):
    """Polish list: never "ask for help" and then "No runs recorded"."""
    bad = db_runs_dir(lib) / "20261217-000000-abcdef"
    bad.mkdir(parents=True)
    (bad / "journal.json").write_text("{")
    r = runner.invoke(app, ["runs", "--library", str(lib)])
    assert "broken run" in r.output and "move its folder out of the runs folder" in r.output
    assert "No runs recorded" not in r.output and "ask for help" not in r.output


def test_a_failed_apply_says_its_rekordbox_sentence_once(live, lib, plan_file, monkeypatch):
    monkeypatch.setattr(rb_db.DbRun, "verify", lambda self, moved=(): (_ for _ in ()).throw(
        rb_db.RbNotSwapped("simulated")))
    r = runner.invoke(app, ["apply", str(plan_file)])
    assert r.exit_code == 1
    assert r.output.count("Rekordbox library was not changed") == 1, r.output
    assert "do not use Relocate in Rekordbox meanwhile" in r.output


def test_undo_says_each_thing_left_as_it_is_once(live, lib, plan_file):
    """Polish list: never "left alone: Genre of track N left alone: ..."; tracks named."""
    from rb_testdb import sql

    assert runner.invoke(app, ["apply", str(plan_file)]).exit_code == 0
    run_id = next(p.name for p in db_runs_dir(lib).iterdir())
    sql(live, "UPDATE djmdContent SET GenreID = '999' WHERE ID = '1'")  # his Rekordbox session
    r = runner.invoke(app, ["undo", run_id, "--library", str(lib)])
    assert r.exit_code == 0, r.output
    assert "Left as it is:" in r.output and 'The genre of "a.mp3" stays as it is' in r.output
    assert r.output.lower().count("left alone") == 0 and "track 1" not in r.output
