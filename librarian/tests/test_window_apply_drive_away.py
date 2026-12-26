"""A drive that drops out during an apply (after the gate's fix round, FINAL): filing or setting
aside answers with a sentence of the same kind as an undo's (plug the drive back in, then open
Runs), never the raw error text, wherever it stops: before the run is recorded, at the swap of
the Rekordbox library, or at the last write of the run's record after every change was made.
When the drive is back, Runs settles the run as it does today and the next Undo finishes it.
The "drive" is a made-up folder that holds the library and its runs folder, renamed away and back."""

from __future__ import annotations

from pathlib import Path

from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_done_unrecorded import reads_done
from test_window_filing import _file, _idle, _ready_to_file
from test_window_newmusic import home, lib, live  # noqa: F401  (fixtures)

from librarian import engine
from librarian.engine import DbSwapError
from librarian.journal import APPLIED
from librarian.rb_db import RbSwapError
from librarian.window import filing

AWAY = "The drive that holds your library was disconnected."


def _pull(tmp_path: Path, drive: Path) -> Path:
    away = tmp_path / "drive-away"
    drive.rename(away)
    tmp_path.chmod(0o555)  # as under /Volumes, nothing can make the drive's folders again
    return away


def _raw(said: str) -> bool:
    return "Errno" in said or "Permission denied" in said or "/" in said


def test_the_drive_dropping_out_at_the_last_record_of_a_filing_is_a_sentence_and_undo_finishes(
        tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    drive = lib.parent
    assert ctx.runs_dir().parent == drive  # the runs folder lives on the drive with the library
    real, pulled = engine.write_journal, {}

    def last_write(journal):  # the drive goes just before the run's last record (every change made)
        if journal.status == APPLIED and not pulled:
            pulled["away"] = _pull(tmp_path, drive)
        return real(journal)

    monkeypatch.setattr(engine, "write_journal", last_write)
    try:
        r = _file(client, p["id"])
    finally:
        tmp_path.chmod(0o755)
    assert pulled, "the drive was never pulled"
    assert r["ok"] is False and r["undo"] is False and r["run_id"]
    assert r["message"] == filing.APPLY_AT_END.format(doing="Filing", cause=AWAY, todo=filing.APPLY_TODO_DRIVE)
    assert not _raw(r["message"]), r["message"]
    monkeypatch.setattr(engine, "write_journal", real)
    pulled["away"].rename(drive)  # the drive is back
    _idle(client)
    reads_done(client, ctx, r["run_id"])  # every change was made: Runs and Home say done (after the recheck)
    listing = client.get("/api/window/runs").json()
    row = listing["runs"][0]
    assert row["run_id"] == r["run_id"] and row["undoable"] and row["undo_refusal"] is None, row
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]})
    assert u.status_code == 200 and u.json()["status"] == "undone", u.text
    assert (home / "Downloads" / "new.mp3").exists() and not list(lib.rglob("Ana Sol - Brand New.mp3"))


def test_the_drive_dropping_out_at_the_swap_of_a_filing_says_so_and_never_did_not_run(
        tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    drive, pulled = lib.parent, {}

    def at_swap(plan, runs_dir, **kw):
        pulled["away"] = _pull(tmp_path, drive)
        swap = RbSwapError("The swap of your Rekordbox library was interrupted (Permission denied). Do not press "
                           "Undo: check the run, which settles it from the library's hashes.")
        swap.__cause__ = PermissionError(13, "Permission denied", str(ctx.rb_live))
        raise DbSwapError(kw["run_id"], None, swap)

    monkeypatch.setattr(filing, "apply_plan", at_swap)
    try:
        r = _file(client, p["id"])
    finally:
        tmp_path.chmod(0o755)
        pulled["away"].rename(drive)
    assert r["message"] == filing.APPLY_AT_SWAP.format(doing="Filing", cause=AWAY, todo=filing.APPLY_TODO_DRIVE)
    assert not _raw(r["message"]) and "did not run" not in r["message"] and r["undo"] is False


def test_the_drive_dropping_out_before_a_filing_is_recorded_says_nothing_changed_in_a_sentence(
        tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    drive, real, pulled = lib.parent, engine.write_journal, {}

    def first_write(journal):  # the drive goes just before the run's first record: nothing has moved
        if not pulled:
            pulled["away"] = _pull(tmp_path, drive)
        return real(journal)

    monkeypatch.setattr(engine, "write_journal", first_write)
    try:
        r = _file(client, p["id"])
    finally:
        tmp_path.chmod(0o755)
        pulled["away"].rename(drive)
    assert r["message"] == f"Nothing was filed and nothing was changed: {AWAY} {filing.NOT_BEGUN_TODO_DRIVE}"
    assert not _raw(r["message"]), r["message"]
    assert (home / "Downloads" / "new.mp3").exists()
