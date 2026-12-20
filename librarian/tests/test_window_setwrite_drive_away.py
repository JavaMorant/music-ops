"""Writing a set with the drive gone (after the recheck, FINAL): wherever the drive that holds the
library and its runs folder drops out during a set write, the result is a sentence of the kind
filing gives ("Writing the set", "Nothing was written"), never errno text and never a full path:
before the engine starts, before the run's folder can be made, at the first record, at every
record in between, at the swap, and at the last record after the playlist was written and swapped
in. At the last record the set IS in Rekordbox: the draft is recorded as written, as after a clean
write, and when the drive is back Undo is offered and takes the tracks back out of the playlist.
The "drive" is the made-up folder that holds the library and its runs folder, renamed away and
back, as tests/test_window_apply_drive_away.py does for filing."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_done_unrecorded import reads_done
from test_window_sets_routes import _client, _playlist, _proposed, lib, live  # noqa: F401  (fixtures)

from librarian import engine, rb_db, rb_run
from librarian.journal import APPLIED
from librarian.window import filing, routes

AWAY = "The drive that holds your library was disconnected."
NOT_BEGUN = f"Nothing was written and nothing was changed: {AWAY} {filing.NOT_BEGUN_TODO_DRIVE}"
IN_BETWEEN = (f"The set was not written: {AWAY} Rekordbox was not changed. The Runs page lists this try as "
              f"unfinished; nothing needs putting back. {filing.NOT_BEGUN_TODO_DRIVE}")
AT_SWAP = filing.APPLY_AT_SWAP.format(doing="Writing the set", cause=AWAY, todo=filing.APPLY_TODO_DRIVE)
AT_END = filing.APPLY_AT_END.format(doing="Writing the set", cause=AWAY, todo=filing.APPLY_TODO_DRIVE)
WRITTEN_KEYS = {"run_id", "playlist", "playlist_id", "where", "tracks", "at", "merged"}

# The points of one set write, in order (a dry run with no pull asserts them): E the engine starts
# (W10's settling), D the run's folder is made, J a record of the run's journal, S the swap of the
# Rekordbox library. What each pull before that point must say:
POINTS = "EDJJJJSJJ"
SAID = [NOT_BEGUN,  # E: before the engine starts
        NOT_BEGUN,  # D: before the run's folder can be made (the engine's raw disk error)
        NOT_BEGUN,  # J: the first record (nothing has changed)
        IN_BETWEEN,  # J: the record after the (empty) file backup
        IN_BETWEEN,  # J: the swap names its temporary file
        IN_BETWEEN,  # J: the temporary file is written, before the swap
        AT_SWAP,  # S: the swap itself (the library is not on the drive: the record after it fails)
        AT_SWAP,  # J: the swap's own record
        AT_END]  # J: the last record, after the playlist was written and swapped in


def _pull(tmp_path: Path, drive: Path) -> Path:
    away = tmp_path / "drive-away"
    drive.rename(away)
    tmp_path.chmod(0o555)  # as under /Volumes, nothing can make the drive's folders again
    return away


def _raw(said: str) -> bool:
    return "Errno" in said or "Permission denied" in said or "/" in said


def _hooks(monkeypatch, live: Path, point):
    """Every point of a set write calls ``point(kind)`` just before it happens."""
    rj, rs, rr, base = engine.write_journal, rb_run.settle_before, os.replace, rb_run.DbApply

    class DbApply(base):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            point("D")  # next: the run's folder is made

    def replace(src, dst, *a, **k):
        if Path(dst) == live:
            point("S")
        return rr(src, dst, *a, **k)

    monkeypatch.setattr(engine, "write_journal", lambda j: (point("J"), rj(j))[1])
    monkeypatch.setattr(rb_run, "write_journal", lambda j: (point("J"), rj(j))[1])
    monkeypatch.setattr(rb_run, "settle_before", lambda *a, **k: (point("E"), rs(*a, **k))[1])
    monkeypatch.setattr(rb_run, "DbApply", DbApply)
    monkeypatch.setattr(os, "replace", replace)


def _write(tmp_path, lib, live, monkeypatch, pull_at: int | None):
    """Propose a set, press Write, pull the drive just before point ``pull_at`` (1-based; None:
    no pull), put it back. The client, the draft, the job, what it said and the points seen."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    drive, seen, pulled, armed = lib.parent, [], {}, {"on": False}

    def point(kind):
        if armed["on"]:
            seen.append(kind)
            if len(seen) == pull_at:
                pulled["away"] = _pull(tmp_path, drive)

    with monkeypatch.context() as m:
        _hooks(m, live, point)
        armed["on"] = True
        try:
            r = client.post(f"/api/sets/{v['id']}/write")
            assert r.status_code == 200, r.text
            j = ctx.jobs.wait(r.json()["id"], timeout=60)
        finally:
            armed["on"] = False
            tmp_path.chmod(0o755)
            if pulled:
                pulled["away"].rename(drive)  # the drive is back
    assert (pull_at is None) == (not pulled), (pull_at, seen)
    said = (j.result or {}).get("message") or (j.result or {}).get("headline") or j.error or ""
    return client, ctx, v, j, said, "".join(seen)


def _alive(live: Path) -> set:
    """Every playlist place in Rekordbox, by content (playlist, entry, place), read from a
    snapshot (never the live file itself: that would leave working files beside it)."""
    with rb_db.snapshot(live) as snap:
        return set(snap.query("SELECT PlaylistID, ContentID, TrackNo FROM djmdSongPlaylist "
                              "WHERE coalesce(rb_local_deleted, 0) = 0"))


def _undo_all(client) -> list[str]:
    """Undo as he would, newest first, until no Undo is offered."""
    said = []
    for _ in range(5):
        runs = client.get("/api/window/runs").json()["runs"]
        newest = next((r for r in runs if r["undoable"] and not r["undo_refusal"]), None)
        if newest is None:
            return said
        u = client.post("/api/window/undo", json={"run_id": newest["run_id"]})
        assert u.status_code == 200 and u.json()["status"] == "undone", u.text
        said.append(u.json()["message"])
    raise AssertionError("Undo was offered again and again")


def test_the_engine_tells_its_last_record_exactly_and_it_is_still_the_disks_own_error(tmp_path, monkeypatch):
    """A raw disk error leaves the engine at its last record as LastRecordError: still an OSError
    of the same kind, errno, strerror and filename, plus the run id and the journal; anywhere
    before the run is recorded it stays what it was."""
    from librarian.model import Plan

    lib = tmp_path / "Library"
    lib.mkdir()
    real = engine.write_journal
    denied = PermissionError(13, "Permission denied", str(tmp_path / "runs"))

    def last_fails(journal):
        if journal.status == APPLIED:
            raise denied
        return real(journal)

    monkeypatch.setattr(engine, "write_journal", last_fails)
    with pytest.raises(engine.LastRecordError) as got:
        engine.apply_plan(Plan(library_root=lib, actions=[]), tmp_path / "runs", run_id="20261220-100000-aaaaaa")
    e = got.value
    assert isinstance(e, PermissionError) and not isinstance(e, engine.EngineError)
    assert (e.errno, e.strerror, e.filename, str(e)) == (13, "Permission denied", denied.filename, str(denied))
    assert e.run_id == "20261220-100000-aaaaaa" and e.journal.status == APPLIED and e.__cause__ is denied

    def mkdir_fails(self, *a, **k):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(engine, "write_journal", real)
    monkeypatch.setattr(Path, "mkdir", mkdir_fails)
    with pytest.raises(PermissionError) as got:
        engine.apply_plan(Plan(library_root=lib, actions=[]), tmp_path / "runs")
    assert not isinstance(got.value, engine.LastRecordError)


def test_the_points_of_a_set_write_are_the_ones_pulled_below(tmp_path, lib, live, monkeypatch):
    _client_, _ctx, _v, j, said, seen = _write(tmp_path, lib, live, monkeypatch, None)
    assert j.state == "done" and j.result["ok"], said
    assert seen == POINTS and len(SAID) == len(POINTS)


@pytest.mark.parametrize("n", range(1, len(POINTS) + 1), ids=[f"{i + 1}-{k}" for i, k in enumerate(POINTS)])
def test_the_drive_dropping_out_at_any_point_of_a_set_write_is_a_sentence(tmp_path, lib, live, monkeypatch, n):
    before = _alive(live)
    client, ctx, v, j, said, seen = _write(tmp_path, lib, live, monkeypatch, n)
    assert j.state == "done", (j.state, j.error)
    assert said == SAID[n - 1], (seen, said)
    assert not _raw(said), said
    in_rekordbox = said in (AT_SWAP, AT_END)
    pid, _parent, entries = _playlist(live, "Friday")
    assert (len(entries) == 10) == in_rekordbox, (said, entries)
    # with the drive back, Runs says what it found: no run, a run stopped before the swap (as today),
    # a swap settled as done, or a run done whose last record is missing (after the recheck)
    rows = client.get("/api/window/runs").json()["runs"]
    words = {NOT_BEGUN: None, IN_BETWEEN: routes._STATUS_WORDS["applying"], AT_SWAP: "Done.",
             AT_END: routes.INTERRUPTED_DONE}[said]
    assert (rows[0]["status_words"] if rows else None) == words, rows[:1]
    assert not rows or rows[0]["unfinished"] == (said == IN_BETWEEN)
    # when the drive is back, Undo (if offered) finishes clean: no track of the set is left in a playlist
    _undo_all(client)
    pid, _parent, entries = _playlist(live, "Friday")
    assert entries == []
    assert {x for x in _alive(live) if x[0] != pid} == {x for x in before if x[0] != pid}


def test_at_the_last_record_the_draft_knows_it_was_written_and_undo_finishes(tmp_path, lib, live, monkeypatch):
    """Every change was made: the set is in Rekordbox, the draft is recorded as written exactly as
    after a clean write, the Sets page never offers to write it again, and once the drive is back
    Undo is offered and takes the tracks back out of the playlist (the database, by content)."""
    before = _alive(live)
    client, ctx, v, j, said, seen = _write(tmp_path, lib, live, monkeypatch, len(POINTS))
    res = j.result
    assert seen == POINTS and said == AT_END and res["ok"] is False and res["undo"] is False
    pid, parent, entries = _playlist(live, "Friday")
    assert parent == "600" and entries == [r["id"] for r in v["rows"]]
    d = client.get(f"/api/sets/{v['id']}").json()
    w = d["written"]
    assert set(w) == WRITTEN_KEYS and res["written"] == w and res["run_id"] == w["run_id"]
    assert (w["playlist"], str(w["playlist_id"]), w["where"], w["tracks"], w["merged"]) == (
        "Friday", str(pid), "in your Sets folder", 10, False)
    view = client.get(f"/api/sets/{v['id']}/write").json()
    assert not view["enabled"] and view["message"] == ('This set is in Rekordbox already, as "Friday". To write it '
                                                       "again, give it another name.")
    # the run's record was left unfinished by the pull (the record on disk is not changed)
    from librarian.journal import load_journal

    rec = load_journal(ctx.runs_dir() / w["run_id"])
    assert rec.status != APPLIED and rec.rekordbox_db["outcome"] == "swapped"
    # it reads as done (after the recheck, FINAL): Runs, Home and the Sets page, with Undo and its question
    row = reads_done(client, ctx, w["run_id"])
    assert row["what"] == 'Wrote the set "Friday" into Rekordbox: a playlist in your Sets folder with 10 tracks.'
    assert row["rekordbox"] == ('Rekordbox was updated: the playlist "Friday" was made in your Sets folder, with '
                                "its tracks in order.")
    assert row["undo_question"] == ('Undo the set "Friday"? Its 10 tracks are taken back out of the playlist "Friday" '
                                    "in Rekordbox; a track you added there yourself stays. No file moves, and the "
                                    "playlist itself stays: delete it in Rekordbox if you want.")
    ws = client.get(f"/api/sets/{v['id']}").json()["written_state"]
    assert ws["words"] == (f"{routes.INTERRUPTED_DONE} " 'Written into Rekordbox as "Friday" in your Sets folder, '
                           "with 10 tracks. Open Rekordbox to play it.")
    assert ws["done"] and ws["undo_here"] and ws["undo_words"] is None and ws["undo_question"] == row["undo_question"]
    row = client.get("/api/window/runs").json()["runs"][0]
    assert row["run_id"] == w["run_id"] and row["undoable"] and row["undo_refusal"] is None, row
    u = client.post("/api/window/undo", json={"run_id": w["run_id"]})
    assert u.status_code == 200 and u.json()["status"] == "undone", u.text
    assert u.json()["message"].startswith('Undone: 10 tracks taken back out of the playlist "Friday" in Rekordbox.')
    assert _playlist(live, "Friday")[2] == []
    assert {x for x in _alive(live) if x[0] != pid} == before
    assert client.get(f"/api/sets/{v['id']}").json()["written_state"]["status"] == "undone"
