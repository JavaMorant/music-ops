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
