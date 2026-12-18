"""A drive that drops out during an undo (after the second safety gate; G10, G12): the Undo
route answers with a sentence of the same kind as an apply's (plug the drive back in, then
open Runs), never a raw error; an undo stopped at its swap is never said not to have run.
After the drive is back, Runs settles the run and the next Undo finishes it. The "drive" is
a made-up folder that holds the library and its runs folder, renamed away and back."""

from __future__ import annotations

from pathlib import Path

from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_filing import _file, _idle, _ready_to_file
from test_window_newmusic import home, lib, live  # noqa: F401  (fixtures)

from librarian import engine
from librarian.engine import DbSwapError
from librarian.rb_db import RbSwapError
from librarian.window import routes


def test_the_drive_dropping_out_during_an_undo_is_a_sentence_and_the_next_undo_finishes(
        tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = _file(client, p["id"])
    assert r["ok"] and r["filed"] == 2  # new.mp3 and Harbour
    _idle(client)
    new_src, filed = home / "Downloads" / "new.mp3", next(lib.rglob("Ana Sol - Brand New.mp3"))
    assert not new_src.exists() and filed.exists()
    drive, away = lib.parent, tmp_path / "drive-away"
    assert ctx.runs_dir().parent == drive  # the runs folder lives on the drive with the library
    real = engine._safe_move

    def pulled(src, dest):  # the drive goes just before the first file moves back
        drive.rename(away)
        tmp_path.chmod(0o555)  # as under /Volumes, nothing can make the drive's folders again
        raise PermissionError(13, "Permission denied", str(src))

    monkeypatch.setattr(engine, "_safe_move", pulled)
    try:
        u = client.post("/api/window/undo", json={"run_id": r["run_id"]})
    finally:
        tmp_path.chmod(0o755)
    assert u.status_code == 409, u.text
    said = u.json()["detail"]
    assert said == routes.UNDO_STOPPED.format(cause="The drive that holds your library was disconnected.",
                                              todo=routes.UNDO_TODO_DRIVE)
    assert "Errno" not in said and "did not run" not in said
    monkeypatch.setattr(engine, "_safe_move", real)
    away.rename(drive)  # the drive is back
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["run_id"] == r["run_id"] and runs[0]["undoable"] and runs[0]["undo_refusal"] is None, runs[0]
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]})
    assert u.status_code == 200 and u.json()["status"] == "undone", u.text
    assert new_src.exists() and not filed.exists()


def test_an_undo_stopped_at_its_swap_is_never_said_not_to_have_run(tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = _file(client, p["id"])
    _idle(client)
    cause = PermissionError(13, "Permission denied", str(ctx.rb_live))
    swap = RbSwapError("The swap of your Rekordbox library was interrupted ([Errno 13] Permission denied).")
    swap.__cause__ = cause

    def at_swap(run_id, *a, **k):
        raise DbSwapError(run_id, None, swap)

    monkeypatch.setattr(engine, "undo_run", at_swap)
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]})
    said = u.json()["detail"]
    assert u.status_code == 409 and "did not run" not in said and "Errno" not in said, said
    assert said == routes.UNDO_AT_SWAP.format(cause=f"The librarian was not allowed to write in {Path(ctx.rb_live).name}.",
                                              todo=routes.UNDO_TODO)
