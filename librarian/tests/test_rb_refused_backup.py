"""W5a (rb-writer rulings, version 5): a run or an undo refused before it changed anything
leaves nothing behind.

Its backup guards a change that never happened, and the live file is its equal: the backup
files go by their exact names, each only after its SHA-256 proves it still equals the live
file it was copied from, then the folders with rmdir. When a proof fails or a folder holds
anything else, everything is kept and the refusal names the folder. A run that changed
anything keeps its backup as before. Made-up files and a test database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, HOUSE_GENRE, add_track, build_db, fake_probes, ins, make_file, sql,
)

from librarian import rb_db, rb_run
from librarian.engine import EngineError, PartialApplyError, apply_plan, undo_run
from librarian.journal import DONE, PENDING, Journal, JournalAction, load_journal
from librarian.model import MOVE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import SetGenre, edit_to_dict


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    lib = tmp_path / "SSD" / "Music"
    make_file(lib / "in" / "Ana Sol - Glow.mp3", b"glow" * 40)
    return lib


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "in" / "Ana Sol - Glow.mp3"), genre=HOUSE_GENRE)
    return db


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


def _plan(lib: Path) -> Plan:
    src, dest = lib / "in" / "Ana Sol - Glow.mp3", lib / "House" / "Ana Sol - Glow.mp3"
    return Plan(library_root=lib, actions=[Action(MOVE, src, dest, "file it")], rekordbox_db=True,
                rb_edits=[edit_to_dict(SetGenre("House", track_id="1"))])


def _second_house(live: Path) -> None:
    c = sqlite3.connect(live)
    ins(c, "djmdGenre", ID="99", Name="House", UUID="u-g99", rb_local_usn=9)  # two genres named exactly House
    c.commit()
    c.close()


def _apply(lib, runs, live):
    return apply_plan(_plan(lib), runs, rb_live=live, rb_probes=fake_probes())


def _folders(runs: Path) -> list[str]:
    return sorted(p.name for p in runs.iterdir()) if runs.is_dir() else []


def test_a_writer_refusal_after_the_backup_leaves_no_run_folder(lib, live, runs):
    _second_house(live)
    before = rb_db.sha256_file(live)
    with pytest.raises(EngineError, match="2 genres named exactly 'House'") as exc:
        _apply(lib, runs, live)
    assert "kept in" not in str(exc.value)
    assert _folders(runs) == []  # no run folder, no backup copy of the library
    assert rb_db.sha256_file(live) == before and (lib / "in" / "Ana Sol - Glow.mp3").exists()


def test_a_refusal_after_the_backup_on_the_backups_own_checks_leaves_no_run_folder(lib, live, runs):
    sql(live, "UPDATE djmdContent SET usn = 5 WHERE ID = '1'")  # looks synced: refused on the backup (probe e)
    with pytest.raises(EngineError, match="Cloud Library Sync"):
        _apply(lib, runs, live)
    assert _folders(runs) == []


def test_a_live_file_that_changed_meanwhile_keeps_the_backup_and_says_where(lib, live, runs, monkeypatch):
    real = rb_db.run_edits

    def rekordbox_wrote_then_refused(path, items, *, commit):
        sql(live, "UPDATE djmdContent SET DJPlayCount = 9 WHERE ID = '1'")  # Rekordbox wrote meanwhile
        raise rb_db.RbError("Simulated refusal.")

    monkeypatch.setattr(rb_db, "run_edits", rekordbox_wrote_then_refused)
    with pytest.raises(EngineError, match="Simulated refusal") as exc:
        _apply(lib, runs, live)
    monkeypatch.setattr(rb_db, "run_edits", real)
    [rid] = _folders(runs)
    folder = runs / rid
    assert f"kept in {folder}" in str(exc.value)
    assert (folder / "rekordbox-db" / "master.db").is_file()  # nothing of it removed
    assert not (folder / "journal.json").exists()


def test_a_folder_holding_anything_else_is_kept_whole(lib, live, runs, monkeypatch):
    def something_else_then_refused(path, items, *, commit):
        [d] = [p for p in runs.iterdir()]
        make_file(d / "rekordbox-db" / "notes.txt", b"not the tool's")
        raise rb_db.RbError("Simulated refusal.")

    monkeypatch.setattr(rb_db, "run_edits", something_else_then_refused)
    with pytest.raises(EngineError, match="kept in"):
        _apply(lib, runs, live)
    [rid] = _folders(runs)
    assert sorted(p.name for p in (runs / rid / "rekordbox-db").iterdir()) == [
        "master.db", "masterPlaylists6.xml", "notes.txt"]


def test_a_run_that_changed_something_keeps_its_backup(lib, live, runs, monkeypatch):
    j = _apply(lib, runs, live)
    assert (j.run_dir / "rekordbox-db" / "master.db").is_file()


def test_a_run_that_moved_a_file_then_stopped_keeps_its_backup(lib, live, runs, monkeypatch):
    monkeypatch.setattr(rb_db.DbRun, "verify", lambda self, moved=(): (_ for _ in ()).throw(
        rb_db.RbNotSwapped("simulated")))
    with pytest.raises(PartialApplyError):
        _apply(lib, runs, live)
    [rid] = _folders(runs)
    assert (runs / rid / "rekordbox-db" / "master.db").is_file()
    assert load_journal(runs / rid).actions[0].status == DONE


def test_each_refused_undo_attempt_leaves_no_backup(lib, live, runs):
    """Polish list, last point (already settled by W5a): every refused undo attempt
    removes the backup it made; three refusals leave no undo-N folder at all."""
    j = _apply(lib, runs, live)
    sql(live, "UPDATE djmdContent SET usn = 5 WHERE ID = '1'")
    for _ in range(3):
        with pytest.raises(EngineError, match="did not start"):
            undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert not [p for p in j.run_dir.iterdir() if p.name.startswith("undo-")]


def test_a_refused_undo_attempt_leaves_no_undo_folder(lib, live, runs):
    j = _apply(lib, runs, live)
    sql(live, "UPDATE djmdContent SET usn = 5 WHERE ID = '1'")  # the undo is refused on its backup
    with pytest.raises(EngineError, match="did not start") as exc:
        undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert "kept in" not in str(exc.value)
    assert sorted(p.name for p in j.run_dir.iterdir()) == ["backup", "journal.json", "rekordbox-db"]  # no undo-1
    assert load_journal(j.run_dir).rekordbox_db.get("undos") == []
    assert (lib / "House" / "Ana Sol - Glow.mp3").exists()  # nothing moved back
    sql(live, "UPDATE djmdContent SET usn = NULL WHERE ID = '1'")
    u = undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert u.status == "undone" and (j.run_dir / "undo-1" / "rekordbox-db" / "master.db").is_file()


def test_a_refused_undo_whose_live_file_changed_keeps_its_folder_and_says_where(lib, live, runs, monkeypatch):
    j = _apply(lib, runs, live)
    real = rb_db.run_edits

    def rekordbox_wrote_then_refused(path, items, *, commit):
        sql(live, "UPDATE djmdContent SET DJPlayCount = 9 WHERE ID = '1'")
        raise rb_db.RbError("Simulated refusal.")

    monkeypatch.setattr(rb_db, "run_edits", rekordbox_wrote_then_refused)
    with pytest.raises(EngineError, match="did not start") as exc:
        undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    monkeypatch.setattr(rb_db, "run_edits", real)
    assert f"kept in {j.run_dir / 'undo-1'}" in str(exc.value)
    assert (j.run_dir / "undo-1" / "rekordbox-db" / "master.db").is_file()


def test_it_never_runs_after_an_action_was_recorded_as_done(tmp_path, lib, live, runs):
    """The removal reads the disk itself: a run whose journal exists, or one with an action
    recorded as done, keeps everything; so does an undo whose run changed since it began."""
    folder = runs / "20261218-090000-abcdef"
    folder.mkdir(parents=True)
    rb_db.backup(live, folder / "rekordbox-db")
    act = Action(MOVE, lib / "in" / "Ana Sol - Glow.mp3", lib / "House" / "Ana Sol - Glow.mp3", "file it")
    done = Journal(run_id=folder.name, library_root=lib, actions=[JournalAction(act, DONE)], run_dir=folder)
    assert "kept in" in rb_run.forget_unused_backup(done, folder, live)
    pending = Journal(run_id=folder.name, library_root=lib, actions=[JournalAction(act, PENDING)], run_dir=folder)
    (folder / "journal.json").write_text("{}")
    assert "kept in" in rb_run.forget_unused_backup(pending, folder, live)
    assert (folder / "rekordbox-db" / "master.db").is_file()
    (folder / "journal.json").unlink()
    assert rb_run.forget_unused_backup(pending, folder, live) is None and not folder.exists()
