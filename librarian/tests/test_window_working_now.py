"""A run that is still working is said to be working (rulings G5, G8, G10; the safety gate's
must-fix of 18 Dec): while a filing is being applied, or a run is being undone, Home and
Runs never call it "stopped partway" and never offer an Undo button for it; they say it is
working now and that Undo comes when it has finished. Made-up files and a test database."""

from __future__ import annotations

import threading

from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_filing import _ready_to_file
from test_window_newmusic import home, lib, live  # noqa: F401  (fixtures)
from test_window_routes import _wait

from librarian import engine
from librarian.window import routes


def _hold_moves(monkeypatch):
    """Every file move of an apply or an undo waits until the test lets it go."""
    started, go = threading.Event(), threading.Event()
    real = engine._safe_move

    def held(src, dest):
        started.set()
        assert go.wait(30), "the test never let the move go"
        return real(src, dest)

    monkeypatch.setattr(engine, "_safe_move", held)
    return started, go


def _said(rows: list[dict]) -> list[tuple]:
    return [(r["status_words"], r["undoable"], r["undo_refusal"]) for r in rows]


def test_a_filing_being_applied_is_working_not_stopped_partway(tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    started, go = _hold_moves(monkeypatch)
    job = client.post("/api/newmusic/apply", json={"preview_id": p["id"]}).json()
    assert started.wait(30)  # the run is on disk and moving its files now
    try:
        runs = client.get("/api/window/runs").json()
        home_runs = client.get("/api/home").json()["runs"]
    finally:
        go.set()
    for rows in (runs["runs"], home_runs):
        assert len(rows) == 1
        r = rows[0]
        assert r["status"] == "applying" and r["running"] and not r["unfinished"], r
        assert "stopped" not in r["status_words"] and "stopped" not in r["what"], r
        assert r["status_words"] == routes.WORKING_APPLY
        assert r["undoable"] and r["undo_refusal"] == routes.WAIT_FOR_IT  # shown in place of the Undo button
        assert r["rekordbox"] == routes.WORKING_REKORDBOX
    assert not any("running now" in m for m in runs["settled"])  # nothing to settle: it is working
    j = _wait(client, job["id"])
    assert j["state"] == "done" and j["result"]["ok"], j
    r = client.get("/api/window/runs").json()["runs"][0]
    assert r["status_words"] == "Done." and not r["running"] and r["undoable"] and r["undo_refusal"] is None


def test_a_run_being_undone_is_working_not_stopped_partway(tmp_path, home, lib, live, monkeypatch):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    j = _wait(client, client.post("/api/newmusic/apply", json={"preview_id": p["id"]}).json()["id"])
    run_id = j["result"]["run_id"]
    cur = client.get("/api/jobs/current").json()["job"]
    if cur:
        _wait(client, cur["id"])
    started, go = _hold_moves(monkeypatch)
    got = {}
    t = threading.Thread(target=lambda: got.update(r=client.post("/api/window/undo", json={"run_id": run_id})))
    t.start()
    assert started.wait(30)
    try:
        # let the first file go back, then hold the next: the undo has put something back
        started.clear()
        go.set()
        go.clear()
        assert started.wait(30)
        runs = client.get("/api/window/runs").json()["runs"]
        home_runs = client.get("/api/home").json()["runs"]
        again = client.post("/api/window/undo", json={"run_id": run_id})
    finally:
        go.set()
        t.join(60)
    for rows in (runs, home_runs):
        r = rows[0]
        assert r["running"] and not r["unfinished"] and "stopped" not in r["status_words"], r
        assert r["status_words"] == routes.WORKING_UNDO
        assert r["undoable"] and r["undo_refusal"] == routes.WAIT_FOR_IT
    assert again.status_code == 409 and "Wait for it to finish" in again.json()["detail"]
    assert got["r"].status_code == 200, got["r"].text
    r = client.get("/api/window/runs").json()["runs"][0]
    assert r["status"] == "undone" and not r["running"] and not r["undoable"]


def test_a_dead_run_is_still_called_stopped_partway():
    """Nothing is working (no lock held): the old words stand (see also
    test_runs_lists_newest_first_with_unfinished_and_broken_runs_shown_plainly)."""
    assert routes._STATUS_WORDS["applying"].startswith("Unfinished: it stopped partway.")
