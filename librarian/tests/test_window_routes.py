"""The window's routes: the guard on every route (G3), Home, Runs (G8), jobs (G5), the
Rekordbox facts and guard (G4, G7), the old doors (G7), the library being away (G12),
the pages and their words (G10)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_track, build_db, fake_probes, make_file,
)

from librarian.journal import APPLYING, Journal, JournalAction, write_journal
from librarian.model import Action, Plan
from librarian.paths import db_runs_dir
from librarian.webapp.app import create_app
from librarian.webapp.state import AppConfig
from librarian.window import routes
from librarian.window import settings as st
from librarian.window.routes import PLUG_IN, WindowContext, old_door_refusal

LOCAL = "http://127.0.0.1"


def _client(tmp_path: Path, *, library: Path | None, live: Path | None = None, probes=None,
            home: Path | None = None, persist: bool = False, first_run: bool = True):
    """A test app. ``first_run``: the test home's settings say the supervised first run has
    been done (the latch is on, G14), as the lead writes it by hand; pass False to see the
    app with changes switched off."""
    home = home or tmp_path / "home"
    s = st.defaults(home, library)
    s.first_run_passed = first_run
    ctx = WindowContext.create(home, settings=s, rb_live=live, probes=probes or fake_probes(), persist=persist)
    lib = library or tmp_path / "unset"
    cfg = AppConfig(library_root=lib, runs_dir=db_runs_dir(lib), allowed_root_bases=[home, tmp_path])
    return TestClient(create_app(cfg, window=ctx), base_url=LOCAL), ctx


def _old_client(tmp_path: Path, *, library: Path | None, live: Path | None = None, ctx=None,
                home: Path | None = None):
    """The old app (``create_app`` with no window, as the old pages' tests build it; no command
    starts it any more: G15, G15a). Its old doors (G7) ask ``app.state.window``: here a context
    made like ``_client``'s, so they see the test's Rekordbox and the latch is on."""
    if ctx is None:
        _, ctx = _client(tmp_path, library=library, live=live, home=home)
    lib = library or tmp_path / "unset"
    cfg = AppConfig(library_root=lib, runs_dir=db_runs_dir(lib), allowed_root_bases=[ctx.home, tmp_path])
    app = create_app(cfg)
    app.state.window = ctx
    return TestClient(app, base_url=LOCAL), ctx


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "Music" / "Library"
    make_file(root / "House" / "Artist - Known.mp3", b"known")
    make_file(root / "House" / "Chammak Challo_spotdown.org.mp3", b"junk-name")
    return root


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "House" / "Artist - Known.mp3"), genre=HOUSE_GENRE)
    add_track(db, "2", str(lib / "House" / "Chammak Challo_spotdown.org.mp3"), genre=HOUSE_GENRE)
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    return db


# --- G3: Host and Origin on every route, GET included ---------------------------------------
@pytest.mark.parametrize("method,path", [
    ("get", "/api/home"), ("get", "/api/config"), ("get", "/api/runs"), ("get", "/api/window/runs"),
    ("get", "/api/jobs"), ("get", "/home.html"), ("get", "/"), ("get", "/api/rekordbox/guard"),
    ("post", "/api/quit"), ("post", "/api/plan"), ("post", "/api/rekordbox/refresh"),
])
def test_host_and_origin_refused_on_every_route(tmp_path, lib, method, path):
    client, _ = _client(tmp_path, library=lib)
    r = getattr(client, method)(path, headers={"Host": "evil.example"})
    assert r.status_code == 403 and "only answers its own window" in r.json()["detail"]
    for header in ("Origin", "Referer"):
        r = getattr(client, method)(path, headers={header: "https://evil.example/page"})
        assert r.status_code == 403 and "Another website" in r.json()["detail"]
    r = getattr(client, method)(path, headers={"Origin": "http://127.0.0.1:8791"})
    assert r.status_code != 403


def test_landing_is_home_and_the_pages_share_one_navigation(tmp_path, lib):
    client, _ = _client(tmp_path, library=lib)
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/home.html"
    nav = client.get("/nav.js").text
    for href in ("/home.html", "/sets.html", "/history.html", "/runs.html"):
        assert f'"{href}"' in nav
    assert '["new", "/newmusic.html"' in nav and '["dupes", "/duplicates.html"' in nav
    assert "/index.html" not in nav and '"/"' not in nav and "dedupe.html" not in nav
    assert "Quit Librarian" in nav
    for page in ("/home.html", "/runs.html", "/pulse.html", "/sets.html", "/history.html", "/newmusic.html",
                 "/duplicates.html"):
        text = client.get(page).text
        assert '<nav class="tabs" id="nav"' in text and '<script src="/nav.js"></script>' in text
        assert "cdn" not in text.lower() and "https://" not in text  # nothing from the internet
    # Home names every button that changes something: File, Set aside and the Sets page's write (G10)
    assert "(File, or Set aside) or write a set into Rekordbox" in client.get("/home.html").text
    pulse = client.get("/pulse.html").text
    for dead in ("Add music", "Organise (plan)", "Fold in", "ingFolder", "orgRun", "/api/organise\""):
        assert dead not in pulse
    assert "Organise with AI" not in client.get("/index.html").text
    assert client.get("/docs").status_code == 404  # Swagger would load from a CDN


# --- Home ----------------------------------------------------------------------------------
def test_home_with_library_and_rekordbox(tmp_path, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live)
    h = client.get("/api/home").json()
    assert h["library"] == {"state": "ready", "message": f"Your library is {lib}.", "path": str(lib),
                            "check": None}
    rb = h["rekordbox"]
    assert rb["found"] and rb["state"] == "ready" and rb["tracks"] == 2 and rb["playlists"] == 1
    assert rb["open"] is False and rb["read_at"]
    assert h["new_music"]["ready"] is True and "Press Scan" in h["new_music"]["message"]
    assert h["runs"] == [] and "No runs yet" in h["runs_message"]


def test_home_with_no_rekordbox_library_still_works(tmp_path, lib):
    client, _ = _client(tmp_path, library=lib)
    h = client.get("/api/home").json()
    assert not h["rekordbox"]["found"] and "No Rekordbox library" in h["rekordbox"]["message"]
    g = client.get("/api/rekordbox/guard").json()
    assert g == {"ok": False, "reasons": [routes.settings_mod_no_rb()], "found": False}
    assert client.get("/api/window/runs").json()["state"] == "ready"


def test_library_not_plugged_in(tmp_path):
    away = tmp_path / "Volumes-SSD" / "Library"  # never created
    client, _ = _client(tmp_path, library=away)
    h = client.get("/api/home").json()
    assert h["library"]["state"] == "away" and h["library"]["message"] == PLUG_IN
    assert h["runs_message"] == routes.RUNS_AWAY  # the plug-in sentence is said once, on the library card
    r = client.post("/api/library/check")
    assert r.status_code == 409 and r.json()["detail"] == PLUG_IN
    runs = client.get("/api/window/runs").json()
    assert runs["state"] == "away" and runs["message"] == PLUG_IN
    assert client.get("/api/rekordbox/guard").status_code == 200  # nothing errors
    assert not away.exists()  # nothing made a folder where the drive should be


def test_library_unset_asks_and_choosing_saves_settings(tmp_path, lib):
    home = tmp_path  # the library folder is inside the home folder
    client, ctx = _client(tmp_path, library=None, home=home, persist=True)
    h = client.get("/api/home").json()
    assert h["library"]["state"] == "unset" and "Choose the folder" in h["library"]["message"]
    r = client.post("/api/root", json={"path": str(lib)})  # Home's folder picker (workspace.js)
    assert r.status_code == 200 and r.json()["library_root"] == str(lib)
    assert json.loads(st.settings_path(home).read_text())["library"] == str(lib)
    assert client.app.state.librarian.config.library_root == lib and ctx.library == lib
    assert client.post("/api/root", json={"path": "/etc"}).status_code == 403
    assert "not a folder" in client.post("/api/root", json={"path": str(tmp_path / "no")}).json()["detail"]


# --- G7: the guard's status, and the old doors ---------------------------------------------------
def test_guard_route_shows_the_writers_guard(tmp_path, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live)
    g = client.get("/api/rekordbox/guard").json()
    assert g["found"] and g["ok"] is True and g["reasons"][0].startswith("Ready"), g
    client2, _ = _client(tmp_path, library=lib, live=live, probes=fake_probes(processes=["rekordbox"]))
    g = client2.get("/api/rekordbox/guard").json()
    assert g["ok"] is False and any("Quit Rekordbox" in r for r in g["reasons"])


def test_old_apply_refuses_to_move_a_file_rekordbox_knows(tmp_path, lib, live):
    client, _ = _old_client(tmp_path, library=lib, live=live)
    plan = client.post("/api/plan", json={"mode": "cleanup", "organize_by_genre": False}).json()
    junk = [a for a in plan["actions"] if "spotdown" in a["src"]]
    assert junk, plan
    r = client.post("/api/apply", json={"plan_id": plan["plan_id"], "keep_ids": [junk[0]["id"]]})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert "Rekordbox knows 1 of the file" in d and "Nothing was changed" in d and "Untick" in d
    assert (lib / "House" / "Chammak Challo_spotdown.org.mp3").exists()
    assert not db_runs_dir(lib).exists()


def test_old_door_allows_a_plan_that_updates_rekordbox_or_unknown_files(tmp_path, lib, live):
    ctx = WindowContext.create(tmp_path, settings=st.defaults(tmp_path, lib), rb_live=live,
                               probes=fake_probes(), persist=False)
    known = lib / "House" / "Artist - Known.mp3"
    move = Action(kind="move", src=known, dest=lib / "Other" / known.name, reason="t")
    assert old_door_refusal(ctx, Plan(library_root=lib, actions=[move])) is not None
    assert old_door_refusal(ctx, Plan(library_root=lib, actions=[move], rekordbox_db=True)) is None
    other = Action(kind="quarantine", src=lib / "x.mp3", dest=lib / "_quarantine" / "x.mp3", reason="t")
    assert old_door_refusal(ctx, Plan(library_root=lib, actions=[other])) is None


def test_old_dedupe_apply_refuses_a_rekordbox_known_copy(tmp_path, monkeypatch, lib, live):
    from librarian import dedupe

    client, _ = _old_client(tmp_path, library=lib, live=live)
    keep, drop = lib / "House" / "Chammak Challo_spotdown.org.mp3", lib / "House" / "Artist - Known.mp3"
    monkeypatch.setattr(dedupe, "rekordbox_playlists_by_path", lambda *a, **k: {})
    monkeypatch.setattr(dedupe, "analyze", lambda root, pl_map=None: {"groups": []})
    monkeypatch.setattr(dedupe, "valid_decisions", lambda d, ds: ds)
    r = client.post("/api/dedupe/apply", json={"decisions": [{"keep": str(keep), "drop": [str(drop)]}]})
    assert r.status_code == 409 and "Rekordbox knows" in r.json()["detail"]
    assert drop.exists()


# --- G5: jobs ------------------------------------------------------------------------------
def _job(client, job_id) -> dict:
    """A job as the pages see it. (GET /api/jobs/{id} is closed in the app, G15: the pages
    follow /api/jobs/current.) Read from the app's own job runner."""
    j = client.app.state.window.jobs.get(job_id)
    assert j is not None, f"no job {job_id}"
    return jsonable_encoder(j.to_dict())


def _wait(client, job_id, states=("done", "failed", "cancelled")):
    for _ in range(300):
        j = _job(client, job_id)
        if j["state"] in states:
            return j
        time.sleep(0.02)
    raise AssertionError(j)


def test_refresh_job_reads_rekordbox_again(tmp_path, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live)
    j = client.post("/api/rekordbox/refresh").json()
    assert j["kind"] == "refresh-rekordbox" and j["title"] == "Read Rekordbox again"
    j = _wait(client, j["id"])
    assert j["state"] == "done" and j["result"]["tracks"] == 2 and j["progress"]["label"] == "Done"
    assert ctx.facts.reads == 1


def test_check_library_job_progress_cancel_and_reattach(tmp_path, lib, monkeypatch):
    for i in range(30):
        make_file(lib / "Garage" / f"t{i:02}.mp3", b"x")
    client, ctx = _client(tmp_path, library=lib)
    j = client.post("/api/library/check?pause=0.05").json()
    for _ in range(200):
        cur = client.get("/api/jobs/current").json()["job"]  # a reopened page re-attaches
        if cur["progress"]["total"]:
            break
        time.sleep(0.02)
    assert cur["id"] == j["id"] and cur["state"] == "running" and cur["progress"]["total"] == 32
    busy = client.post("/api/rekordbox/refresh")
    assert busy.status_code == 409 and "Wait for \"Check the library\"" in busy.json()["detail"]
    r = client.post(f"/api/jobs/{j['id']}/cancel")
    assert r.status_code == 200 and "after the current file" in r.json()["detail"]
    j = _wait(client, j["id"])
    assert j["state"] == "cancelled" and j["progress"]["done"] < 32
    assert client.post(f"/api/jobs/{j['id']}/cancel").status_code == 409
    assert client.post("/api/jobs/nope/cancel").status_code == 409
    assert [x.id for x in ctx.jobs.list()] == [j["id"]]

    monkeypatch.setattr(routes, "is_cloud_only", lambda p: p.name == "t03.mp3")
    j2 = _wait(client, client.post("/api/library/check").json()["id"])
    assert j2["result"]["tracks"] == 32 and j2["result"]["cloud_only"] == 1
    assert client.get("/api/home").json()["library"]["check"]["cloud_only"] == 1


# --- G8: Runs --------------------------------------------------------------------------------
def _journal(runs: Path, run_id: str, lib: Path, *, status: str, n: int = 1, kind: str = "move",
             db: dict | None = None) -> None:
    acts = [JournalAction(Action(kind=kind, src=lib / f"a{i}.mp3", dest=lib / "B" / f"a{i}.mp3", reason="t"),
                          status="done" if status != APPLYING else "pending") for i in range(n)]
    j = Journal(run_id=run_id, library_root=lib, actions=acts, status=status, created=run_id[:15],
                rekordbox_db=db, run_dir=runs / run_id)
    write_journal(j)


def test_runs_lists_newest_first_with_unfinished_and_broken_runs_shown_plainly(tmp_path, lib, live):
    runs = db_runs_dir(lib)
    _journal(runs, "20261201-100000-aaaaaa", lib, status="applied", n=2)
    _journal(runs, "20261202-100000-bbbbbb", lib, status="applied", kind="quarantine",
             db={"kind": "apply", "outcome": None, "live_db": str(tmp_path / "another" / "master.db")})
    _journal(runs, "20261203-100000-cccccc", lib, status=APPLYING)
    (runs / "20261204-100000-dddddd").mkdir()
    (runs / "20261204-100000-dddddd" / "journal.json").write_text("{ broken")
    client, _ = _client(tmp_path, library=lib, live=live)
    d = client.get("/api/window/runs").json()
    assert d["state"] == "ready"
    assert any("belongs to another Rekordbox library" in m for m in d["settled"])
    ids = [r["run_id"] for r in d["runs"]]
    # the unreadable record is the newest, so it is listed first, dated, and no older run offers Undo
    assert ids == ["20261204-100000-dddddd", "20261203-100000-cccccc", "20261202-100000-bbbbbb",
                   "20261201-100000-aaaaaa"]
    broken, newest, db_run, old = d["runs"]
    assert broken["when"] == "04 Dec 2026, 10:00"
    assert not any(r["undoable"] for r in d["runs"])
    r = client.post("/api/window/undo", json={"run_id": "20261204-100000-dddddd"})
    assert r.status_code == 409 and "cannot be read" in r.json()["detail"]
    r = client.post("/api/window/undo", json={"run_id": "20261203-100000-cccccc"})
    assert r.status_code == 409 and "cannot be read" in r.json()["detail"]
    assert newest["unfinished"] and "stopped partway" in newest["status_words"]
    assert db_run["what"] == "Set aside 1 file (never deleted)." and db_run["unfinished"]
    assert "not been settled" in db_run["rekordbox"] and not db_run["undoable"]
    assert old["what"] == "Moved or renamed 2 files." and old["status_words"] == "Done." and not old["undoable"]
    assert old["when"] == "01 Dec 2026, 10:00"
    assert broken["broken"] and "cannot be read" in broken["what"] and not broken["undoable"]
    # what he can do, never "ask for help" (polish list); the folder by its name, not its whole path
    assert "move its folder (20261204-100000-dddddd) out of the runs folder" in broken["status_words"]
    assert "ask for help" not in broken["status_words"].lower() and str(runs) not in broken["status_words"]
    home = client.get("/api/home").json()
    assert [r["run_id"] for r in home["runs"]] == ids[:3]


def test_undo_only_the_newest_run(tmp_path, lib, live):
    from librarian.engine import apply_plan

    client, _ = _client(tmp_path, library=lib, live=live)
    runs = db_runs_dir(lib)
    a = make_file(lib / "Loose" / "one.mp3", b"1")
    b = make_file(lib / "Loose" / "two.mp3", b"2")
    j1 = apply_plan(Plan(library_root=lib, actions=[Action("move", a, lib / "Moved" / a.name, "t")]), runs,
                    backup=False, rb_live=live, rb_probes=fake_probes())
    time.sleep(1.1)  # run ids sort by the second
    j2 = apply_plan(Plan(library_root=lib, actions=[Action("move", b, lib / "Moved" / b.name, "t")]), runs,
                    backup=False, rb_live=live, rb_probes=fake_probes())
    r = client.post("/api/window/undo", json={"run_id": j1.run_id})
    assert r.status_code == 409 and "Only the newest run" in r.json()["detail"]
    assert "Undo on that one first" in r.json()["detail"]
    r = client.post("/api/window/undo", json={"run_id": j2.run_id})
    assert r.status_code == 200 and r.json()["message"] == "Undone: 1 file back where it was."
    assert b.exists() and (lib / "Moved" / a.name).exists()
    d = client.get("/api/window/runs").json()
    assert d["runs"][0]["status"] == "undone" and not d["runs"][0]["undoable"]
    assert d["runs"][0]["what"] == "Moved or renamed 1 file."
    assert d["runs"][0]["status_words"] == "Undone: 1 file back where it was."
    assert d["runs"][1]["run_id"] == j1.run_id and d["runs"][1]["undoable"]  # now the newest not undone
    assert client.post("/api/window/undo", json={"run_id": j1.run_id}).status_code == 200
    assert a.exists()


# --- Quit (G9) -----------------------------------------------------------------------------
def test_quit_button(tmp_path, lib):
    client, ctx = _client(tmp_path, library=lib)
    r = client.post("/api/quit")
    assert r.status_code == 409 and "not started by the app" in r.json()["detail"]
    called = []
    ctx.quit = lambda: called.append(1)
    r = client.post("/api/quit")
    assert r.status_code == 200 and "stopped" in r.json()["message"] and called == [1]


def test_ping_names_the_app(tmp_path, lib):
    client, _ = _client(tmp_path, library=lib)
    assert client.get("/api/ping").json()["app"] == routes.APP_NAME


# --- review fixes, round 1 ------------------------------------------------------------------
def _counting_snapshot(ctx, *, fail: bool):
    """Replace the facts' snapshot with one that counts its calls (and fails)."""
    from librarian import rb_db

    calls = []

    def snap(live):
        calls.append(live)
        if fail:
            raise PermissionError(13, "Permission denied", str(live))
        return rb_db.snapshot(live)
    ctx.facts._snapshot = snap
    return calls


def test_old_door_refuses_when_rekordbox_could_not_be_read(tmp_path, lib, live):
    """MF1: unknown facts must refuse, not allow (the guard failed open)."""
    window, ctx = _client(tmp_path, library=lib, live=live)
    client, _ = _old_client(tmp_path, library=lib, ctx=ctx)
    calls = _counting_snapshot(ctx, fail=True)
    h = window.get("/api/home").json()
    assert h["rekordbox"]["state"] == "failed"
    plan = client.post("/api/plan", json={"mode": "cleanup", "organize_by_genre": False}).json()
    junk = [a for a in plan["actions"] if "spotdown" in a["src"]]
    assert junk, plan
    r = client.post("/api/apply", json={"plan_id": plan["plan_id"], "keep_ids": [junk[0]["id"]]})
    assert r.status_code == 409, r.json()
    d = r.json()["detail"]
    assert "could not be read" in d and "Nothing was changed" in d and "Refresh" in d
    assert (lib / "House" / "Chammak Challo_spotdown.org.mp3").exists()
    assert not db_runs_dir(lib).exists()
    # one check reads Rekordbox at most once, however many files the plan moves
    calls.clear()
    known = lib / "House" / "Artist - Known.mp3"
    acts = [Action(kind="move", src=lib / "House" / f"x{i}.mp3", dest=lib / "O" / f"x{i}.mp3", reason="t")
            for i in range(5)] + [Action(kind="move", src=known, dest=lib / "O" / known.name, reason="t")]
    assert old_door_refusal(ctx, Plan(library_root=lib, actions=acts)) is not None
    assert len(calls) <= 1


def test_old_door_with_no_rekordbox_library_allows(tmp_path, lib):
    ctx = WindowContext.create(tmp_path, settings=st.defaults(tmp_path, lib), rb_live=None,
                               probes=fake_probes(), persist=False)
    ctx.facts._live = tmp_path / "no-rb" / "master.db"  # never there: no Rekordbox library at all
    move = Action(kind="move", src=lib / "House" / "Artist - Known.mp3", dest=lib / "O" / "k.mp3", reason="t")
    assert old_door_refusal(ctx, Plan(library_root=lib, actions=[move])) is None


def test_old_door_sees_through_a_symlinked_library(tmp_path, lib, live):
    """MF2: a library chosen through a link must not turn the guard off."""
    link = tmp_path / "MyLib"
    link.symlink_to(lib)
    window, ctx = _client(tmp_path, library=lib, live=live, home=tmp_path)
    r = window.post("/api/root", json={"path": str(link)})
    assert r.status_code == 200
    assert window.app.state.librarian.config.library_root == lib  # the real folder is kept
    assert ctx.library == lib
    client, _ = _old_client(tmp_path, library=lib, ctx=ctx)
    assert client.post("/api/root", json={"path": str(link)}).status_code == 200
    assert client.get("/api/config").json()["library_root"] == str(lib)
    plan = client.post("/api/plan", json={"mode": "cleanup", "organize_by_genre": False}).json()
    junk = [a for a in plan["actions"] if "spotdown" in a["src"]]
    r = client.post("/api/apply", json={"plan_id": plan["plan_id"], "keep_ids": [junk[0]["id"]]})
    assert r.status_code == 409 and "Rekordbox knows" in r.json()["detail"]
    assert (lib / "House" / "Chammak Challo_spotdown.org.mp3").exists()
    # and a plan that names files through the link is refused too
    via = link / "House" / "Artist - Known.mp3"
    move = Action(kind="move", src=via, dest=link / "O" / via.name, reason="t")
    assert old_door_refusal(ctx, Plan(library_root=link, actions=[move])) is not None


def test_window_undo_refuses_when_rekordbox_learned_the_new_place(tmp_path, lib, live):
    """MF3: undoing a file-only run must not strand a track Rekordbox now knows."""
    from librarian.engine import apply_plan

    client, ctx = _client(tmp_path, library=lib, live=live)
    a = make_file(lib / "Loose" / "June Arc - Rooftop Notes.mp3", b"r")
    dest = lib / "Hip-Hop" / a.name
    j = apply_plan(Plan(library_root=lib, actions=[Action("move", a, dest, "t")]), db_runs_dir(lib), backup=False)
    assert j.rekordbox_db is None
    add_track(live, "9", str(dest), genre=HOUSE_GENRE)  # he imported it afterwards
    r = client.post("/api/window/undo", json={"run_id": j.run_id})
    assert r.status_code == 409, r.json()
    d = r.json()["detail"]
    assert "Rekordbox now knows 1 of the files" in d and "nothing was changed" in d
    assert dest.exists() and not a.exists()
    # the old History door refuses too (in the old app: the window closes it, G15)
    old, _ = _old_client(tmp_path, library=lib, ctx=ctx)
    r = old.post("/api/undo", json={"run_id": j.run_id})
    assert r.status_code == 409 and "Rekordbox now knows" in r.json()["detail"]
    assert dest.exists()


def test_window_undo_refuses_when_rekordbox_could_not_be_read(tmp_path, lib, live):
    from librarian.engine import apply_plan

    client, ctx = _client(tmp_path, library=lib, live=live)
    a = make_file(lib / "Loose" / "one.mp3", b"1")
    j = apply_plan(Plan(library_root=lib, actions=[Action("move", a, lib / "M" / a.name, "t")]),
                   db_runs_dir(lib), backup=False)
    _counting_snapshot(ctx, fail=True)
    r = client.post("/api/window/undo", json={"run_id": j.run_id})
    assert r.status_code == 409 and "could not be read" in r.json()["detail"]
    assert (lib / "M" / a.name).exists()


def test_nothing_is_created_where_the_drive_should_be(tmp_path):
    """MF4 (G12): upload, plans and the old apply all refuse with the plug-in sentence (the old set
    builder is closed: see test_window_sets_routes)."""
    drive = tmp_path / "Volumes-SSD"
    away = drive / "Library"  # never created
    client, _ = _old_client(tmp_path, library=away)
    for path, body in (("/api/plan", {"mode": "cleanup"}), ("/api/organise", {})):
        r = client.post(path, json=body)
        assert r.status_code == 409 and r.json()["detail"].startswith(PLUG_IN), (path, r.text)
    r = client.post("/api/inbox/upload", files={"files": ("up.mp3", b"ID3x", "audio/mpeg")})
    assert r.status_code == 409 and r.json()["detail"].startswith(PLUG_IN)
    app_state = client.app.state.librarian
    app_state.plans["p1"] = Plan(library_root=away, actions=[
        Action(kind="move", src=away / "a.mp3", dest=away / "B" / "a.mp3", reason="t")])
    r = client.post("/api/apply", json={"plan_id": "p1", "keep_ids": [0]})
    assert r.status_code == 409 and r.json()["detail"].startswith(PLUG_IN)
    assert client.get("/api/setplan/sp-12345678/export?fmt=xml").status_code == 410
    assert not drive.exists()


def test_undo_with_no_runs_says_so(tmp_path, lib):
    client, _ = _client(tmp_path, library=lib)
    r = client.post("/api/window/undo", json={"run_id": "20261201-100000-aaaaaa"})
    assert r.status_code == 409 and r.json()["detail"] == "There are no runs to undo."


@pytest.mark.parametrize("path", ["/api/window/runs", "/api/home", "/api/rekordbox", "/api/dedupe/plan"])
def test_a_cross_site_request_with_no_origin_is_refused(tmp_path, lib, path):
    """G3: an <img> on another site sends no Origin or Referer, but the browser marks it cross-site."""
    client, ctx = _client(tmp_path, library=lib)
    for site in ("cross-site", "same-site"):
        r = client.get(path, headers={"Sec-Fetch-Site": site})
        assert r.status_code == 403 and "Another website" in r.json()["detail"]
    for site in ("same-origin", "none"):  # our own pages, and an address typed or bookmarked
        assert client.get("/api/home", headers={"Sec-Fetch-Site": site}).status_code == 200


def test_choosing_another_library_forgets_the_old_check(tmp_path, lib):
    client, ctx = _client(tmp_path, library=lib, home=tmp_path)
    ctx.library_check = {"tracks": 2, "cloud_only": 0, "cloud_files": [], "checked_at": 1.0}
    other = tmp_path / "Other"
    other.mkdir()
    assert client.post("/api/root", json={"path": str(other)}).status_code == 200
    assert client.get("/api/home").json()["library"]["check"] is None
    ctx.library_check = {"tracks": 2}
    assert client.post("/api/root", json={"path": str(lib)}).status_code == 200
    assert ctx.library_check is None and ctx.library == lib


# --- slice 1 leftovers ------------------------------------------------------------------------
def test_runs_and_home_show_the_undo_refusal_in_place_of_the_button(tmp_path, lib, live):
    from librarian.engine import apply_plan

    client, ctx = _client(tmp_path, library=lib, live=live)
    a = make_file(lib / "Loose" / "June Arc - Rooftop Notes.mp3", b"r")
    dest = lib / "Hip-Hop" / a.name
    j = apply_plan(Plan(library_root=lib, actions=[Action("move", a, dest, "t")]), db_runs_dir(lib), backup=False)
    row = client.get("/api/window/runs").json()["runs"][0]
    assert row["undoable"] and row["undo_refusal"] is None  # nothing stands in the way yet
    add_track(live, "9", str(dest), genre=HOUSE_GENRE)  # he imported it afterwards
    row = client.get("/api/window/runs").json()["runs"][0]
    assert row["run_id"] == j.run_id and row["undoable"]
    assert row["undo_refusal"] and "Rekordbox now knows 1 of the files" in row["undo_refusal"]
    refused = client.post("/api/window/undo", json={"run_id": j.run_id}).json()["detail"]
    assert row["undo_refusal"] == refused  # the same sentence the Undo route gives
    home = client.get("/api/home").json()
    assert home["runs"][0]["undo_refusal"] == refused
    for page in ("/home.html", "/runs.html"):
        text = client.get(page).text
        assert "r.undo_refusal ?" in text and 'class="refusal"' in text


def test_runs_page_hides_its_panel_when_the_library_is_away(tmp_path, lib):
    client, _ = _client(tmp_path, library=lib)
    text = client.get("/runs.html").text
    assert 'id="runsPanel"' in text and '$("runsPanel").hidden = d.state !== "ready"' in text
    assert "[hidden] { display:none !important; }" in client.get("/window.css").text


def test_home_counts_one_thing_in_the_singular(tmp_path, lib):
    text = _client(tmp_path, library=lib)[0].get("/home.html").text
    assert 'count(rb.tracks, "track")' in text and 'count(rb.playlists, "playlist")' in text
    assert '${word}${n === 1 ? "" : "s"}' in text and "} playlists</span>" not in text


def test_history_has_no_library_chooser(tmp_path, lib):
    pulse = _client(tmp_path, library=lib)[0].get("/history.html").text
    assert "working in" not in pulse and 'id="rootSel"' not in pulse
