"""S8 (after the check of the four rulings, 20 Dec 2026, FINAL): the draft remembers the run that is
writing it. Before the engine is called, the draft records the run about to write it (the mark: the
run's id, the playlist's name, where it goes, when), saved after the job's point of no return. Once
the engine has answered, the same job records the draft as written and takes the mark off (a clean
write, the last-record error), takes it off (stopped before the swap, refused before the run was
recorded), or leaves it (the swap: not known yet). Whenever the Sets page reads a draft that carries
the mark, it reads that run's own record and nothing else: the drive away, or no outcome yet, or a
record that cannot be read: not known (one sentence, the write button off with it, never "give this
set another name"); no record of that run: the run never began (the mark comes off); swapped: the
draft is recorded as written from the record; not swapped: the mark comes off. The Sets page never
settles a run: Runs does.

Reached as in life on made-up data: the drive pulled at a point of the write (the made-up folder
that holds the library and its runs folder renamed away, as tests/test_window_setwrite_drive_away.py
does), or the job "dying" at a point. A test cannot SIGKILL itself; each dying test says how it
reaches the state on disk a kill leaves: an exception that no handler of the set write catches,
raised from the point's own hook (the job ends there, before any of its own words), or the run's
record and the draft's file written back to what they were just before that point. Then the app is
opened again over the same folders."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_setwrite_drive_away import AT_SWAP, POINTS, WRITTEN_KEYS, _alive, _hooks, _pull
from test_window_sets_routes import _client, _job, _playlist, _proposed, lib, live  # noqa: F401  (fixtures)

from librarian.journal import load_journal
from librarian.paths import db_runs_dir
from librarian.window import filing, routes
from librarian.window import sets as S
from librarian.window import settings as st
from librarian.window import setwrite as W
from librarian.window.jobs import Cancelled

AWAY_WORDS = "Writing this set was interrupted. " + filing.APPLY_TODO_DRIVE
RUNS_WORDS = "Writing this set was interrupted. " + filing.APPLY_TODO
ALREADY = 'This set is in Rekordbox already, as "Friday". To write it again, give it another name.'
WRITTEN_WORDS = 'Written into Rekordbox as "Friday" in your Sets folder, with 10 tracks. Open Rekordbox to play it.'
MARK_KEYS = {"run_id", "playlist", "where", "at"}
ENGINE, FIRST_RECORD, TEMP_NAMED, SWAP, SWAP_RECORD, LAST_RECORD = 1, 3, 5, 7, 8, 9  # places in POINTS
SETS_GETS = ("/api/sets", "/api/sets/{id}", "/api/sets/{id}/write")


class Died(Exception):
    """The job "dies" at a point: raised from that point's own hook, it is caught by no handler of
    the set write, so the job ends there before any of its own words, as a kill ends the process."""


class Handle:
    """A job handle for calling the job's body directly; it must never pass its checks."""

    def progress(self, *a):
        pass

    def point_of_no_return(self):
        raise AssertionError("the write went past its checks")


def _file(tmp_path: Path, name: str = "Friday") -> Path:
    return st.support_dir(tmp_path / "home") / "sets" / f"{name}.json"


def _mark_in(path: Path):
    return json.loads(path.read_text(encoding="utf-8")).get("writing")


def _write(tmp_path, lib, live, monkeypatch, at=None, do=None, *, app=None):
    """Propose "Friday" (or use ``app``: client, ctx and draft), press Write, and just before point
    ``at`` (1-based, of POINTS) call ``do(kind)``. The client, ctx, the draft, the job, what it
    said and the points seen."""
    if app is None:
        client, ctx = _client(tmp_path / "home", lib, live)
        v = _proposed(client, ctx)
    else:
        client, ctx, v = app
    seen, armed = [], {"on": False}

    def point(kind):
        if armed["on"]:
            seen.append(kind)
            if len(seen) == at:
                do(kind)

    with monkeypatch.context() as m:
        _hooks(m, live, point)
        armed["on"] = True
        try:
            r = client.post(f"/api/sets/{v['id']}/write")
            assert r.status_code == 200, r.text
            j = ctx.jobs.wait(r.json()["id"], timeout=60)
        finally:
            armed["on"] = False
    said = (j.result or {}).get("message") or (j.result or {}).get("headline") or j.error or ""
    return client, ctx, v, j, said, "".join(seen)


def _reads(client, v) -> tuple:
    """What the Sets page shows of the draft: its line (written_state), its write view and its own
    view; the list of sets agrees with the draft's own view (S8.5)."""
    d = client.get(f"/api/sets/{v['id']}").json()
    w = client.get(f"/api/sets/{v['id']}/write").json()
    listed = next(x for x in client.get("/api/sets").json()["drafts"] if x["id"] == v["id"])
    assert listed["written"] == bool(d["written"]), (listed, d["written"])
    return d["written_state"], w, d


def _not_known(client, v, words: str, run_id: str) -> None:
    """Not known: the line says ``words`` with no Undo here; the write button is off with the same
    sentence, and no name check speaks about his own interrupted set."""
    ws, w, _d = _reads(client, v)
    assert ws["words"] == words and ws["run_id"] == run_id and ws["interrupted"], ws
    assert not ws["done"] and not ws["undo_here"] and ws["undo_question"] is None and ws["undo_words"] is None
    assert not w["enabled"] and w["message"] == words and w["name_refusal"] is None, w
    assert "another name" not in json.dumps(w)


def _reads_written(client, ctx, v, run_id: str, *, unrecorded: bool = False) -> None:
    """The draft reads as written by that run, with the same fields as after a clean write: Undo
    offered here with the run's own question; the write view says it is in Rekordbox already."""
    ws, w, d = _reads(client, v)
    wr = d["written"]
    assert set(wr) == WRITTEN_KEYS and wr["run_id"] == run_id, wr
    assert (wr["playlist"], wr["where"], wr["tracks"], wr["merged"]) == ("Friday", "in your Sets folder", 10, False)
    assert str(wr["playlist_id"]) == str(_playlist(ctx.rb_live, "Friday")[0])
    assert ws["words"] == (f"{routes.INTERRUPTED_DONE} {WRITTEN_WORDS}" if unrecorded else WRITTEN_WORDS), ws
    assert ws["done"] and ws["undo_here"] and not ws["interrupted"] and ws["undo_words"] is None
    question = W.set_undo_question(load_journal(ctx.runs_dir() / run_id))
    assert question and ws["undo_question"] == question
    assert not w["enabled"] and w["message"] == ALREADY, w


def _undo_clean(client, live: Path, run_id: str, before: set) -> None:
    """Undo, as the Sets page's button sends it, finishes clean: the set's tracks come back out of
    the playlist and every other playlist place is as before (the database, by content)."""
    u = client.post("/api/window/undo", json={"run_id": run_id})
    assert u.status_code == 200 and u.json()["status"] == "undone", u.text
    pid, _parent, entries = _playlist(live, "Friday")
    assert entries == [] and {x for x in _alive(live) if x[0] != pid} == before


def _keep(tmp_path, lib, kept: dict):
    """A point's hook that keeps the run's record and the draft's file as they are just before it."""
    def keep(kind):
        mark = _mark_in(_file(tmp_path))
        kept["mark"], kept["draft"] = mark, _file(tmp_path).read_bytes()
        rec = db_runs_dir(lib) / mark["run_id"] / "journal.json"
        kept["rec"] = rec.read_bytes() if rec.is_file() else None
    return keep


def _put_back(tmp_path, lib, kept: dict) -> Path:
    """The record and the draft's file written back to what they were at the kept point (a kill there)."""
    rec = db_runs_dir(lib) / kept["mark"]["run_id"] / "journal.json"
    rec.write_bytes(kept["rec"])
    _file(tmp_path).write_bytes(kept["draft"])
    return rec


# --- the job's own part (S8.1, S8.2) ----------------------------------------------------------------
def test_the_mark_is_saved_before_the_engine_and_a_clean_write_takes_it_off(tmp_path, lib, live, monkeypatch):
    kept = {}
    client, ctx, v, j, said, seen = _write(tmp_path, lib, live, monkeypatch, ENGINE, _keep(tmp_path, lib, kept))
    assert j.result["ok"] and seen == POINTS
    mark = kept["mark"]
    assert set(mark) == MARK_KEYS and mark["run_id"] == j.result["run_id"] and kept["rec"] is None
    assert (mark["playlist"], mark["where"]) == ("Friday", "in your Sets folder") and mark["at"] > 0
    assert _mark_in(_file(tmp_path)) is None and client.app.state.sets.get(v["id"]).writing is None
    assert json.loads(_file(tmp_path).read_text(encoding="utf-8"))["written"]["run_id"] == mark["run_id"]
    _reads_written(client, ctx, v, mark["run_id"])


def test_a_stop_before_the_point_of_no_return_leaves_no_mark(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)

    class Stopped(Handle):
        def point_of_no_return(self):
            raise Cancelled()

    store = client.app.state.sets
    with pytest.raises(Cancelled):
        W._write(ctx, store, S.PoolCache(), v["id"], Stopped())
    assert _mark_in(_file(tmp_path)) is None and store.get(v["id"]).writing is None
    assert not db_runs_dir(lib).exists() and _playlist(live, "Friday")[0] is None


def test_when_the_mark_cannot_be_saved_nothing_is_written(tmp_path, lib, live, monkeypatch):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    real = S.SetStore.save

    def save(self, d):
        if d.writing:
            raise OSError(28, "No space left on device", str(self.dir / ".Friday.json.tmp"))
        return real(self, d)

    with monkeypatch.context() as m:
        m.setattr(S.SetStore, "save", save)
        j = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write"))
    res = j.result
    assert not res["ok"] and res["message"].startswith("Nothing was written"), res
    assert "Errno" not in res["message"] and "/" not in res["message"] and "No space" not in res["message"]
    assert not db_runs_dir(lib).exists() and _playlist(live, "Friday")[0] is None  # the engine was not called
    assert client.app.state.sets.get(v["id"]).writing is None and _mark_in(_file(tmp_path)) is None
    ws, w, _d = _reads(client, v)
    assert ws is None and w["enabled"]
    assert _job(client, ctx, client.post(f"/api/sets/{v['id']}/write")).result["ok"]  # the next try writes it


def test_stopped_before_the_swap_the_job_takes_the_mark_off(tmp_path, lib, live, monkeypatch):
    def fail(kind):
        raise OSError(5, "Input/output error")

    client, ctx, v, j, said, seen = _write(tmp_path, lib, live, monkeypatch, TEMP_NAMED, fail)
    assert said.startswith("The set was not written:") and _playlist(live, "Friday")[2] == []
    assert _mark_in(_file(tmp_path)) is None and client.app.state.sets.get(v["id"]).writing is None
    ws, w, _d = _reads(client, v)
    assert ws is None and w["enabled"]


def test_while_its_job_writes_the_set_the_mark_is_the_jobs_own(tmp_path, lib, live, monkeypatch):
    """A Sets page read while the job is writing (here when the run's folder is made and its first
    record is not) never takes the job's mark off: the job does, when the engine has answered."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    looked = {}

    def look(kind):
        for path in SETS_GETS:
            assert client.get(path.format(id=v["id"])).status_code == 200
        looked["ws"] = client.get(f"/api/sets/{v['id']}").json()["written_state"]
        looked["mark"] = _mark_in(_file(tmp_path))

    _c, _x, _v, j, said, seen = _write(tmp_path, lib, live, monkeypatch, FIRST_RECORD, look, app=(client, ctx, v))
    assert j.result["ok"] and seen == POINTS
    assert looked["ws"] is None and looked["mark"]["run_id"] == j.result["run_id"]
    assert _mark_in(_file(tmp_path)) is None
    _reads_written(client, ctx, v, j.result["run_id"])


# --- the drive pulled at the swap and at the swap's own record (S8.2, S8.3) -----------------------------
@pytest.mark.parametrize("at", [SWAP, SWAP_RECORD], ids=["7-S-the-swap", "8-J-the-swaps-own-record"])
def test_the_drive_pulled_at_the_swap_then_runs_settles_and_the_draft_reads_as_written(
        tmp_path, lib, live, monkeypatch, at):
    before = _alive(live)
    drive, gone, mark = lib.parent, {}, None
    try:
        client, ctx, v, j, said, _seen = _write(tmp_path, lib, live, monkeypatch, at,
                                                lambda k: gone.update(away=_pull(tmp_path, drive)))
        assert gone and said == AT_SWAP, said  # the result's sentence is as today
        assert len(_playlist(live, "Friday")[2]) == 10  # the set is in Rekordbox
        mark = _mark_in(_file(tmp_path))
        assert set(mark) == MARK_KEYS and mark["run_id"] == j.result["run_id"]  # the swap leaves the mark
        _not_known(client, v, AWAY_WORDS, mark["run_id"])  # the drive is away
        assert _mark_in(_file(tmp_path)) == mark
    finally:
        tmp_path.chmod(0o755)
        if gone:
            gone["away"].rename(drive)  # the drive is back
    rec = ctx.runs_dir() / mark["run_id"] / "journal.json"
    raw = rec.read_bytes()
    assert load_journal(rec.parent).rekordbox_db["outcome"] is None  # not settled yet
    _not_known(client, v, RUNS_WORDS, mark["run_id"])  # before Runs is opened
    assert rec.read_bytes() == raw and _mark_in(_file(tmp_path)) == mark  # the Sets page never settles
    client.get("/api/window/runs")  # Runs settles it: the swap happened
    assert load_journal(rec.parent).rekordbox_db["outcome"] == "swapped"
    _reads_written(client, ctx, v, mark["run_id"])
    assert _mark_in(_file(tmp_path)) is None
    _undo_clean(client, live, mark["run_id"], before)
    assert _reads(client, v)[0]["status"] == "undone"


# --- the job dying between the swap and its last record (S8.3) ------------------------------------------
def test_the_job_dying_between_the_swap_and_the_last_record(tmp_path, lib, live, monkeypatch):
    """Reached by an exception no handler of the set write catches, raised from the last record's
    own hook: the record stays as the swap's record left it (applying, swapped), the draft's file
    as the mark left it. The app opened again reads the set as written at once, before Runs."""
    before = _alive(live)

    def die(kind):
        raise Died("the app was killed here")

    _client_, _ctx, v, j, _said, seen = _write(tmp_path, lib, live, monkeypatch, LAST_RECORD, die)
    assert j.state == "failed" and seen == POINTS and len(_playlist(live, "Friday")[2]) == 10
    mark = _mark_in(_file(tmp_path))
    rec = load_journal(db_runs_dir(lib) / mark["run_id"])
    assert rec.status == "applying" and rec.rekordbox_db["outcome"] == "swapped"
    client, ctx = _client(tmp_path / "home", lib, live)  # the app opened again over the same folders
    _reads_written(client, ctx, v, mark["run_id"], unrecorded=True)
    assert _mark_in(_file(tmp_path)) is None
    assert load_journal(db_runs_dir(lib) / mark["run_id"]).to_dict() == rec.to_dict()  # the record is not changed
    _undo_clean(client, live, mark["run_id"], before)


def test_the_job_dying_between_the_swap_and_the_swaps_own_record(tmp_path, lib, live, monkeypatch):
    """Reached by writing the run's record and the draft's file back to what they were just before
    the swap's own record (the swap had happened): no outcome yet. Not known until Runs settles it;
    the Sets page never settles it, and the write job asked again says the same sentence."""
    before, kept = _alive(live), {}
    _client_, _ctx, v, j, _said, seen = _write(tmp_path, lib, live, monkeypatch, SWAP_RECORD,
                                               _keep(tmp_path, lib, kept))
    assert j.result["ok"] and seen == POINTS
    rec = _put_back(tmp_path, lib, kept)
    assert load_journal(rec.parent).rekordbox_db["outcome"] is None and len(_playlist(live, "Friday")[2]) == 10
    client, ctx = _client(tmp_path / "home", lib, live)  # the app opened again over the same folders
    rid = kept["mark"]["run_id"]
    _not_known(client, v, RUNS_WORDS, rid)
    for path in SETS_GETS:  # the Sets page never settles: its record and the draft's file stay byte-equal
        client.get(path.format(id=v["id"]))
    assert rec.read_bytes() == kept["rec"] and _file(tmp_path).read_bytes() == kept["draft"]
    r = client.post(f"/api/sets/{v['id']}/write")
    assert r.status_code == 409 and r.json()["detail"] == RUNS_WORDS
    res = W._write(ctx, client.app.state.sets, S.PoolCache(), v["id"], Handle())  # the job asks again
    assert not res["ok"] and res["message"] == "Nothing was written. " + RUNS_WORDS
    assert rec.read_bytes() == kept["rec"] and _mark_in(_file(tmp_path)) == kept["mark"]
    client.get("/api/window/runs")  # Runs settles it
    _reads_written(client, ctx, v, rid)
    assert _mark_in(_file(tmp_path)) is None
    _undo_clean(client, live, rid, before)


# --- the mark's cases one by one (S8.3) ---------------------------------------------------------------
def test_no_runs_folder_yet_the_run_never_began(tmp_path, lib, live, monkeypatch):
    """Reached by an exception raised from the engine's first point (before its settling), caught by
    no handler of the set write: the mark is saved, no runs folder was made."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    was = _reads(client, v)

    def die(kind):
        raise Died("the app was killed here")

    _write(tmp_path, lib, live, monkeypatch, ENGINE, die, app=(client, ctx, v))
    assert _mark_in(_file(tmp_path)) and not db_runs_dir(lib).exists()
    client, ctx = _client(tmp_path / "home", lib, live)
    assert _reads(client, v)[:2] == was[:2]  # the draft reads as it did before that try
    assert _mark_in(_file(tmp_path)) is None and client.app.state.sets.get(v["id"]).writing is None


def test_a_runs_folder_with_no_record_of_that_run_never_began(tmp_path, lib, live, monkeypatch):
    """A set written and undone, renamed, then written again: the job dies at the first record of
    that run (an exception from that point's own hook, caught by no handler of the set write), so
    its folder is made but holds no record. The mark comes off and the draft reads as before."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    first = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write")).result["run_id"]
    assert client.post("/api/window/undo", json={"run_id": first}).json()["status"] == "undone"
    assert client.put(f"/api/sets/{v['id']}", json={"name": "Friday 2"}).status_code == 200
    was = _reads(client, v)
    assert was[0]["status"] == "undone" and was[1]["enabled"]

    def die(kind):
        raise Died("the app was killed here")

    _write(tmp_path, lib, live, monkeypatch, FIRST_RECORD, die, app=(client, ctx, v))
    mark = _mark_in(_file(tmp_path, "Friday 2"))
    assert mark["playlist"] == "Friday 2" and (db_runs_dir(lib) / mark["run_id"]).is_dir()
    assert not (db_runs_dir(lib) / mark["run_id"] / "journal.json").exists()
    client, ctx = _client(tmp_path / "home", lib, live)
    assert _reads(client, v)[:2] == was[:2]
    assert _mark_in(_file(tmp_path, "Friday 2")) is None


def test_no_outcome_yet_or_a_record_that_cannot_be_read_then_not_swapped(tmp_path, lib, live, monkeypatch):
    """Reached by a write stopped before the swap (a disk error at the record that names the swap's
    temporary file), with its record and the draft's file written back to what they were just
    before that point: a kill there. Not known; a record that cannot be read: not known; once Runs
    settles it as not swapped, the mark comes off and the draft reads as it did before that try."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    was, kept = _reads(client, v), {}

    def keep_and_fail(kind):
        _keep(tmp_path, lib, kept)(kind)
        raise OSError(5, "Input/output error")

    _write(tmp_path, lib, live, monkeypatch, TEMP_NAMED, keep_and_fail, app=(client, ctx, v))
    rec = _put_back(tmp_path, lib, kept)
    rid = kept["mark"]["run_id"]
    assert load_journal(rec.parent).rekordbox_db["outcome"] is None and _playlist(live, "Friday")[2] == []
    client, ctx = _client(tmp_path / "home", lib, live)
    _not_known(client, v, RUNS_WORDS, rid)
    assert rec.read_bytes() == kept["rec"] and _file(tmp_path).read_bytes() == kept["draft"]
    rec.write_bytes(b"{ not a record")  # a record that cannot be read
    _not_known(client, v, RUNS_WORDS, rid)
    assert _file(tmp_path).read_bytes() == kept["draft"]
    rec.write_bytes(kept["rec"])
    client.get("/api/window/runs")  # Runs settles it: nothing was swapped
    assert load_journal(rec.parent).rekordbox_db["outcome"] == "not swapped"
    assert _reads(client, v)[:2] == was[:2]
    assert _mark_in(_file(tmp_path)) is None


# --- old files and the page (S8) ---------------------------------------------------------------------
def test_a_set_saved_before_this_change_reads_as_today(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    rid = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write")).result["run_id"]
    data = json.loads(_file(tmp_path).read_text(encoding="utf-8"))
    assert data["writing"] is None
    del data["writing"]  # a set saved by the code before this change has no such field
    _file(tmp_path).write_text(json.dumps(data), encoding="utf-8")
    assert S.Draft.from_dict(data).writing is None
    client, ctx = _client(tmp_path / "home", lib, live)
    _reads_written(client, ctx, v, rid)


def test_the_page_shows_the_line_with_its_link_to_runs(tmp_path, lib, live):
    client, _ctx = _client(tmp_path / "home", lib, live)
    page = client.get("/sets.html").text
    part = page[page.index("function written()"):page.index("async function write(w)")]
    assert "ws.interrupted" in part and 'href="/runs.html"' in part
