"""The first-run latch (window ruling G14): until the lead writes ``first_run_passed: true``
by hand into the settings file after the supervised first run, no page can move a file or
write to Rekordbox. Every route that can is refused on the server with one sentence, and
the pages disable their button with the same sentence; scans, previews, set proposals and
Undo work. Nothing in the app sets the latch, and saving another setting never loses it.

Made-up files and a test database only; the settings files are in the test's own home."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from rb_testdb import _remove_scratch_folders, add_entry, add_track, build_db, fake_probes, sql  # noqa: F401
from test_window_newmusic import PL_HOUSE, _rows, _scan, dj_library, mp3
from test_window_routes import LOCAL, _client, _wait

from librarian import rb_db
from librarian.paths import db_runs_dir
from librarian.webapp.app import create_app
from librarian.webapp.state import AppConfig
from librarian.window import filing, olddoors
from librarian.window import settings as st
from librarian.window.routes import WindowContext

LATCH = ("Changes are switched off until the first supervised run has been done. Previews work as normal.")
SRC = Path(__file__).resolve().parents[1] / "src" / "librarian"

# Every route of the app as `librarian app` starts it that can change a file of his or Rekordbox.
# Each must refuse while the latch is off. A new route that changes things goes here (and asks
# the shared status).
CHANGES = {
    "/api/newmusic/apply": "files new music and clears copies he already has (moves files, writes Rekordbox)",
    "/api/duplicates/apply": "sets copies aside (moves files, writes Rekordbox)",
    "/api/sets/{draft_id}/write": "writes a set into Rekordbox as a playlist (S7)",
}
# Every other route of that app that is not a plain read, and why it changes no file of his and
# not Rekordbox. (Its closed doors answer 410 with a sentence and change nothing: test_window_doors.)
OTHERS = {
    "/api/root": "chooses the library folder (the settings only; Home's folder picker)",
    # Sets (S3 to S6, S8): the app's own draft notes under Application Support; set proposals work (G14)
    "/api/sets": "starts a draft set (the app's own note)",
    "/api/sets/{draft_id}": "changes a draft set's inputs (the app's own note)",
    "/api/sets/{draft_id}/propose": "a set proposal (G14: proposals work)",
    "/api/sets/{draft_id}/places/{place}/swap": "a change to the draft on the page",
    "/api/sets/{draft_id}/places/{place}/lock": "a change to the draft on the page",
    "/api/sets/{draft_id}/places/{place}/remove": "a change to the draft on the page",
    "/api/rekordbox/refresh": "reads Rekordbox again (a snapshot)",
    "/api/library/check": "counts the library's files",
    "/api/jobs/{job_id}/cancel": "cancels a job between files",
    "/api/window/undo": "Undo is not latched (G14)",
    "/api/quit": "stops the app",
    "/api/newmusic/scan": "a scan",
    "/api/newmusic/rows/{row_id}/genre": "a choice on the page (and a remembered genre tag in the settings)",
    "/api/newmusic/rows/{row_id}/tick": "a tick on the page",
    "/api/newmusic/rows/{row_id}/clear": "a tick on the page",
    "/api/newmusic/clear-all": "ticks on the page",
    "/api/newmusic/preview": "a preview",
    "/api/duplicates/scan": "a scan",
    "/api/duplicates/groups/{group_id}/tick": "a tick on the page",
    "/api/duplicates/groups/{group_id}/keep": "a choice on the page",
    "/api/duplicates/pairs/{pair_id}/tick": "a tick on the page",
    "/api/duplicates/preview": "a preview",
}
# The old app (create_app with no window: only the old pages' tests build it; no command starts
# it, G15a) keeps the latch on its own routes as a second lock.
OLD_CHANGES = {
    "/api/apply": "the old plan table's Apply (moves and renames library files)",
    "/api/dedupe/apply": "the old duplicates page's Apply (moves library files)",
    "/api/inbox/upload": "puts uploaded music files into the library's Inbox",
}
OLD_OTHERS = {
    "/api/plan": "builds a plan to review (a preview)",
    "/api/organize": "builds a plan to review (a preview)",
    "/api/undo": "Undo is not latched (G14)",
    "/api/organise": "writes plans to review into an organise-run folder; moves nothing",
    "/api/settings/library": "chooses the library folder (the settings only)",
    "/api/library/index": "reads the library's files",
}


def _changing_routes(app) -> set[str]:
    """Every open route that is not a plain read (a closed door answers 410 to every method)."""
    return {r.path for r in app.routes if isinstance(r, APIRoute) and r.methods & {"POST", "PUT", "PATCH", "DELETE"}
            and olddoors.closed_sentence(r) is None}


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def lib(tmp_path: Path, home: Path) -> Path:
    root = tmp_path / "Music" / "Library"
    for g in ("House", "Amapiano"):
        (root / g).mkdir(parents=True)
    mp3(root / "House" / "Ana Sol - Song.mp3", 240, artist="Ana Sol", title="Song", genre="House")
    mp3(root / "Amapiano" / "Ana Sol - Song.mp3", 240, artist="Ana Sol", title="Song", genre="House")
    mp3(home / "Downloads" / "Kaya Mo - New One.mp3", 200, artist="Kaya Mo", title="New One", genre="House")
    return root


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    dj_library(db, names=(("House", PL_HOUSE),))
    add_track(db, "1", str(lib / "House" / "Ana Sol - Song.mp3"))
    add_entry(db, PL_HOUSE, "1", 1)
    return db


def _latched(tmp_path, home, lib, live):
    return _client(tmp_path, library=lib, live=live, home=home, first_run=False)


def test_the_sentence_is_the_rulings_word_for_word():
    assert st.FIRST_RUN_LATCH == LATCH


def test_every_route_that_can_change_a_file_or_rekordbox_refuses_while_the_latch_is_off(tmp_path, home, lib, live):
    """G14: the list of routes that are not plain reads is complete (a new one fails this
    test until it is listed), and each route that can change something refuses on the
    server with the sentence, before anything else, with nothing changed."""
    client, ctx = _latched(tmp_path, home, lib, live)
    found = _changing_routes(client.app)
    assert not set(CHANGES) & set(OTHERS)
    assert found == set(CHANGES) | set(OTHERS), (
        f"routes not listed: {sorted(found - set(CHANGES) - set(OTHERS))}; listed but gone: "
        f"{sorted((set(CHANGES) | set(OTHERS)) - found)}. A route that can change a file or Rekordbox goes in "
        "CHANGES and must ask the shared status (filing.refuse_while_latched).")
    files, db = _tree(tmp_path / "Music"), rb_db.sha256_file(live)
    downloads = _tree(home / "Downloads")
    for path in sorted(CHANGES):
        if path == "/api/inbox/upload":
            r = client.post(path, files={"files": ("Kaya Mo - Up.mp3", b"\xff\xe3" + bytes(400), "audio/mpeg")})
        else:
            r = client.post(path, json={})  # refused before the body is even read
        assert r.status_code == 409 and r.json()["detail"] == LATCH, (path, r.status_code, r.text)
    assert _tree(tmp_path / "Music") == files and _tree(home / "Downloads") == downloads
    assert rb_db.sha256_file(live) == db and not db_runs_dir(lib).exists()
    assert client.get("/api/jobs/current").json()["job"] is None


def test_the_old_app_keeps_the_latch_on_every_route_that_can_change_a_file(tmp_path, monkeypatch, home, lib, live):
    """A second lock: the old app (create_app with no window, as the old pages' tests build it)
    lists every route that is not a plain read, and each that can change a file refuses while
    the latch is off, reading it from the settings file of the home, as the app does."""
    fake_home = tmp_path / "servehome"
    monkeypatch.setenv("HOME", str(fake_home))
    cfg = AppConfig(library_root=lib, runs_dir=tmp_path / "runs", allowed_root_bases=[tmp_path])
    client = TestClient(create_app(cfg), base_url=LOCAL)
    found = _changing_routes(client.app)
    listed = set(CHANGES) | set(OTHERS) | set(OLD_CHANGES) | set(OLD_OTHERS)
    assert not set(OLD_CHANGES) & set(OLD_OTHERS) and not (set(OLD_CHANGES) | set(OLD_OTHERS)) & set(OTHERS)
    assert found == listed, (f"routes not listed: {sorted(found - listed)}; listed but gone: {sorted(listed - found)}")
    files, downloads = _tree(tmp_path / "Music"), _tree(home / "Downloads")
    for path in sorted(set(CHANGES) | set(OLD_CHANGES)):
        if path == "/api/inbox/upload":
            r = client.post(path, files={"files": ("Kaya Mo - Up.mp3", b"\xff\xe3" + bytes(400), "audio/mpeg")})
        else:
            r = client.post(path, json={})
        assert r.status_code == 409 and r.json()["detail"] == LATCH, (path, r.status_code, r.text)
    assert _tree(tmp_path / "Music") == files and _tree(home / "Downloads") == downloads
    assert not (tmp_path / "runs").exists() and not (lib / "Inbox").exists()
    st.settings_path(fake_home).parent.mkdir(parents=True)
    st.settings_path(fake_home).write_text(json.dumps({"first_run_passed": True}))
    r = TestClient(create_app(cfg), base_url=LOCAL).post("/api/apply", json={"plan_id": "x", "keep_ids": []})
    assert r.status_code == 409 and r.json()["detail"] == "plan expired — re-scan"  # past the latch


def test_new_music_scans_and_previews_work_and_the_page_shows_the_sentence(tmp_path, home, lib, live):
    client, ctx = _latched(tmp_path, home, lib, live)
    rows = _rows(_scan(client))
    new = rows["Kaya Mo - New One.mp3"]
    assert new["group"] == "new" and new["ticked"]
    p = client.post("/api/newmusic/preview").json()
    assert p["count"] == 1
    assert p["apply"]["enabled"] is False and p["apply"]["message"] == LATCH
    assert p["apply"]["guard"] == {**p["apply"]["guard"], "ok": False, "latched": True, "reasons": [LATCH]}
    r = client.post("/api/newmusic/apply", json={"preview_id": p["id"]})
    assert r.status_code == 409 and r.json()["detail"] == LATCH
    assert (home / "Downloads" / "Kaya Mo - New One.mp3").exists() and not db_runs_dir(lib).exists()
    g = client.get("/api/rekordbox/guard").json()  # Home's Rekordbox card stays true to Rekordbox
    assert g["ok"] is True and "latched" not in g
    page = client.get("/newmusic.html").text
    bar = page[page.index("function applyBar(p)"):page.index("function showPreview(")]
    latched = bar[bar.index("if (g.latched)"):bar.index("const refused")]
    assert "disabled" in latched and "checkAgain" not in latched  # no "Check again" while it is off


def test_duplicates_scans_and_previews_work_and_the_page_shows_the_sentence(tmp_path, home, lib, live):
    client, ctx = _latched(tmp_path, home, lib, live)
    j = _wait(client, client.post("/api/duplicates/scan").json()["id"])
    assert j["state"] == "done", j
    p = client.post("/api/duplicates/preview").json()
    assert p["count"] == 1 and p["apply"]["enabled"] is False and p["apply"]["message"] == LATCH
    r = client.post("/api/duplicates/apply", json={"preview_id": p["id"]})
    assert r.status_code == 409 and r.json()["detail"] == LATCH
    assert (lib / "Amapiano" / "Ana Sol - Song.mp3").exists() and not (lib / "_quarantine").exists()
    page = client.get("/duplicates.html").text
    bar = page[page.index("function applyBar(p)"):]
    latched = bar[bar.index("if (g.latched)"):bar.index("const refused")]
    assert "disabled" in latched and "checkAgain" not in latched


def test_home_shows_one_line_while_the_latch_is_off(tmp_path, home, lib, live):
    client, ctx = _latched(tmp_path, home, lib, live)
    assert client.get("/api/home").json()["changes_off"] == LATCH
    assert "home.changes_off" in client.get("/home.html").text
    on, _ = _client(tmp_path / "on", library=lib, live=live, home=tmp_path / "on" / "home")
    assert on.get("/api/home").json()["changes_off"] is None


def test_the_shared_status_carries_the_latch_before_the_guard(tmp_path, home, lib, live):
    client, ctx = _latched(tmp_path, home, lib, live)
    g = filing.guard_now(ctx)
    assert g["ok"] is False and g["latched"] is True and g["reasons"] == [LATCH]
    assert filing.apply_view(3, g) == {"enabled": False, "message": LATCH, "guard": g}
    ctx.settings.first_run_passed = True
    assert filing.guard_now(ctx)["ok"] is True and not filing.guard_now(ctx).get("latched")


def test_undo_is_not_latched(tmp_path, home, lib, live):
    """A run made while the latch is on can be undone after it is off (and the reverse
    cannot happen: nothing in the app sets it)."""
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)  # latch on
    _scan(client)
    p = client.post("/api/newmusic/preview").json()
    r = client.post("/api/newmusic/apply", json={"preview_id": p["id"]})
    assert r.status_code == 200
    result = _wait(client, r.json()["id"])["result"]
    assert result["ok"] and result["filed"] == 1
    j = client.get("/api/jobs/current").json()["job"]
    if j:
        _wait(client, j["id"])
    ctx.settings.first_run_passed = False
    u = client.post("/api/window/undo", json={"run_id": result["run_id"]})
    assert u.status_code == 200 and u.json()["status"] == "undone"
    assert (home / "Downloads" / "Kaya Mo - New One.mp3").exists()


# --- nothing in the app sets it, and nothing loses it -------------------------------------------------
def _saved(home: Path) -> dict:
    return json.loads(st.settings_path(home).read_text())


def _app_home(tmp_path, home, lib, live, *, passed):
    st.save(st.defaults(home, lib), home)
    data = _saved(home)
    data["first_run_passed"] = passed  # the lead's hand edit
    st.settings_path(home).write_text(json.dumps(data))
    ctx = WindowContext.create(home, rb_live=live, probes=fake_probes(), persist=True)
    cfg = AppConfig(library_root=lib, runs_dir=db_runs_dir(lib), allowed_root_bases=[home, tmp_path])
    return TestClient(create_app(cfg, window=ctx), base_url=LOCAL), ctx


def test_saving_any_setting_through_its_route_keeps_the_latch_passed(tmp_path, home, lib, live):
    client, ctx = _app_home(tmp_path, home, lib, live, passed=True)
    assert ctx.settings.first_run_passed is True
    other = home / "Other Library"
    (other / "House").mkdir(parents=True)
    assert client.post("/api/root", json={"path": str(other)}).status_code == 200  # Home's folder picker
    assert _saved(home)["first_run_passed"] is True and _saved(home)["library"] == str(other)
    assert client.post("/api/root", json={"path": str(lib)}).status_code == 200
    assert _saved(home)["first_run_passed"] is True
    mp3(home / "Downloads" / "Zed Ono - Tag.mp3", 200, artist="Zed Ono", title="Tag", genre="Afro Tech")
    _scan(client)
    rows = _rows(client.get("/api/newmusic").json()["scan"])
    row = rows["Zed Ono - Tag.mp3"]
    r = client.post(f"/api/newmusic/rows/{row['id']}/genre", json={"genre": "House", "remember": True})
    assert r.status_code == 200, r.text
    assert _saved(home)["first_run_passed"] is True and _saved(home)["aliases"]
    assert client.get("/api/home").json()["changes_off"] is None


@pytest.mark.parametrize("extra", [
    {"first_run_passed": True}, {"first_run_passed": "true"}, {"firstRunPassed": True},
    {"settings": {"first_run_passed": True}}, {"first_run": True, "passed": True},
])
def test_a_request_that_carries_the_latch_changes_nothing(tmp_path, home, lib, live, extra):
    client, ctx = _app_home(tmp_path, home, lib, live, passed=False)
    for path, body in (("/api/settings/library", {"path": str(lib), **extra}), ("/api/root", {"path": str(lib), **extra})):
        client.post(path, json=body)  # the first is closed in the app (G15): 410
        assert _saved(home)["first_run_passed"] is False and ctx.settings.first_run_passed is False, path
    mp3(home / "Downloads" / "Zed Ono - Tag.mp3", 200, artist="Zed Ono", title="Tag", genre="Afro Tech")
    _scan(client)
    row = _rows(client.get("/api/newmusic").json()["scan"])["Zed Ono - Tag.mp3"]
    r = client.post(f"/api/newmusic/rows/{row['id']}/genre", json={"genre": "House", "remember": True, **extra})
    assert r.status_code == 200 and _saved(home)["aliases"], r.text
    assert _saved(home)["first_run_passed"] is False and ctx.settings.first_run_passed is False
    assert st.load(home).first_run_passed is False
    assert client.get("/api/home").json()["changes_off"] == LATCH


def test_only_the_settings_file_says_it_is_passed(tmp_path):
    """Absent or anything but true is not passed; a damaged file is not passed."""
    home = tmp_path / "h"
    for value, passed in ((True, True), (False, False), ("true", False), (1, False), (None, False)):
        st.settings_path(home).parent.mkdir(parents=True, exist_ok=True)
        st.settings_path(home).write_text(json.dumps({"first_run_passed": value}))
        assert st.load(home).first_run_passed is passed, value
    st.settings_path(home).write_text(json.dumps({}))
    assert st.load(home).first_run_passed is False
    st.settings_path(home).write_text("{damaged")
    assert st.load(home).first_run_passed is False
    assert st.defaults(home).first_run_passed is False


def test_no_code_in_the_package_sets_the_latch():
    """Nothing in the app sets it (no route, no page, no command): outside the settings
    module, the package only reads it, or takes it from the settings file itself."""
    sets = re.compile(r"first_run_passed\s*=(?!=)(?!\s*passed_on_disk\()|first_run_passed\"?\s*:\s*true", re.I)
    found = []
    for path in sorted(SRC.rglob("*")):
        if path.suffix not in (".py", ".html", ".js") or path.name == "settings.py":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if sets.search(line):
                found.append(f"{path.relative_to(SRC)}:{n}: {line.strip()}")
    assert found == []
    cli = (SRC / "cli.py").read_text(encoding="utf-8")
    assert "first_run" not in cli
