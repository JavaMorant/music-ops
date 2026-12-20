"""G15: the app that ``librarian app`` starts serves six pages (Home, New music, Duplicates,
Sets, History, Runs) and the routes those pages call, nothing else. Every other page of the
old web app and every route none of the six pages calls is closed: taken out of the app,
answering 410 with one sentence that names the page to use instead, under any spelling of
its address. A new route, or a forgotten old one, fails the first test here.

The app is built the way ``librarian app`` builds it (``launcher.build_server``), on made-up
files and a test Rekordbox database."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from rb_testdb import _remove_scratch_folders, add_track, build_db, fake_probes, make_file  # noqa: F401
from starlette.routing import Mount

from librarian import rb_db
from librarian.paths import db_runs_dir
from librarian.model import Action, Plan
from librarian.webapp.app import WEB_DIR, create_app
from librarian.webapp.state import AppConfig
from librarian.window import launcher, olddoors
from librarian.window import settings as st
from librarian.window.history_routes import PULSE_CLOSED
from librarian.window.routes import WindowContext
from librarian.window.sets_routes import SETPLAN_CLOSED

LOCAL = "http://127.0.0.1"
SRC = Path(__file__).resolve().parents[1] / "src" / "librarian"

# What each page loads: the page itself and its scripts (read from its <script src>).
PAGES = {
    "home": ("home.html", "nav.js", "workspace.js"),
    "newmusic": ("newmusic.html", "nav.js"),
    "duplicates": ("duplicates.html", "nav.js"),
    "sets": ("sets.html", "nav.js"),
    "history": ("history.html", "nav.js"),
    "runs": ("runs.html", "nav.js"),
}
EVERY = tuple(PAGES)
# Every route the app keeps, with the pages that call it (their scripts, read by hand; the
# driven run's network log agrees). Two are not a page's: "/" is the address typed or
# bookmarked (it sends the browser to Home) and /api/ping is how `librarian app` and the
# Dock icon see that the librarian is already running.
KEPT = {
    ("GET", "/"): ("address",),
    ("GET", "/api/ping"): ("launcher",),
    ("GET", "/api/roots"): ("home",),  # the folder picker (workspace.js)
    ("POST", "/api/root"): ("home",),  # the folder picker (workspace.js)
    ("GET", "/api/home"): ("home",),
    ("POST", "/api/library/check"): ("home",),
    ("POST", "/api/rekordbox/refresh"): ("home",),
    ("GET", "/api/rekordbox/guard"): ("home", "newmusic", "duplicates"),
    ("GET", "/api/jobs/current"): ("home", "newmusic", "duplicates", "sets"),
    ("POST", "/api/jobs/{job_id}/cancel"): ("home", "newmusic", "duplicates", "sets"),
    ("GET", "/api/window/runs"): ("runs",),
    ("POST", "/api/window/undo"): ("home", "newmusic", "duplicates", "sets", "runs"),
    ("POST", "/api/quit"): EVERY,  # Quit Librarian (nav.js)
    ("GET", "/api/newmusic"): ("newmusic",),
    ("POST", "/api/newmusic/scan"): ("newmusic",),
    ("POST", "/api/newmusic/rows/{row_id}/genre"): ("newmusic",),
    ("POST", "/api/newmusic/rows/{row_id}/tick"): ("newmusic",),
    ("POST", "/api/newmusic/rows/{row_id}/clear"): ("newmusic",),
    ("POST", "/api/newmusic/clear-all"): ("newmusic",),
    ("POST", "/api/newmusic/preview"): ("newmusic",),
    ("POST", "/api/newmusic/apply"): ("newmusic",),
    ("GET", "/api/duplicates"): ("duplicates",),
    ("POST", "/api/duplicates/scan"): ("duplicates",),
    ("POST", "/api/duplicates/groups/{group_id}/tick"): ("duplicates",),
    ("POST", "/api/duplicates/groups/{group_id}/keep"): ("duplicates",),
    ("POST", "/api/duplicates/pairs/{pair_id}/tick"): ("duplicates",),
    ("POST", "/api/duplicates/preview"): ("duplicates",),
    ("POST", "/api/duplicates/apply"): ("duplicates",),
    ("GET", "/api/history"): ("history",),
    ("GET", "/api/history/most"): ("history",),
    ("GET", "/api/history/trends"): ("history",),
    ("GET", "/api/history/sessions"): ("history",),
    ("GET", "/api/history/sessions/{session_id}"): ("history",),
    ("GET", "/api/history/mix"): ("history",),
    ("GET", "/api/history/not-played"): ("history",),
    ("GET", "/api/sets"): ("sets",),
    ("POST", "/api/sets"): ("sets",),
    ("GET", "/api/sets/search"): ("sets",),
    ("GET", "/api/sets/{draft_id}"): ("sets",),
    ("PUT", "/api/sets/{draft_id}"): ("sets",),
    ("POST", "/api/sets/{draft_id}/propose"): ("sets",),
    ("GET", "/api/sets/{draft_id}/places/{place}/choices"): ("sets",),
    ("POST", "/api/sets/{draft_id}/places/{place}/swap"): ("sets",),
    ("POST", "/api/sets/{draft_id}/places/{place}/lock"): ("sets",),
    ("POST", "/api/sets/{draft_id}/places/{place}/remove"): ("sets",),
    ("GET", "/api/sets/{draft_id}/write"): ("sets",),
    ("POST", "/api/sets/{draft_id}/write"): ("sets",),
}
# Every closed address (every method) and its sentence.
CLOSED = {
    "/index.html": olddoors.INDEX_CLOSED,
    "/dedupe.html": olddoors.DEDUPE_CLOSED,
    "/pulse.html": PULSE_CLOSED,
    "/setplan.html": SETPLAN_CLOSED,
    "/api/config": olddoors.INDEX_CLOSED,
    "/api/plan": olddoors.INDEX_CLOSED,
    "/api/organize": olddoors.INDEX_CLOSED,
    "/api/apply": olddoors.INDEX_CLOSED,
    "/api/runs": olddoors.RUNS_CLOSED,
    "/api/undo": olddoors.RUNS_CLOSED,
    "/api/inbox/upload": olddoors.UPLOAD_CLOSED,
    "/api/organise": olddoors.ORGANISE_CLOSED,
    "/api/dedupe": olddoors.DEDUPE_CLOSED,
    "/api/dedupe/{rest:path}": olddoors.DEDUPE_CLOSED,
    "/api/pulse": PULSE_CLOSED,
    "/api/pulse/{rest:path}": PULSE_CLOSED,
    "/api/setplan": SETPLAN_CLOSED,
    "/api/setplan/{rest:path}": SETPLAN_CLOSED,
    "/api/settings": olddoors.SETTINGS_CLOSED,
    "/api/settings/library": olddoors.SETTINGS_CLOSED,
    "/api/rekordbox": olddoors.REKORDBOX_CLOSED,
    "/api/jobs": olddoors.JOBS_CLOSED,
    "/api/jobs/{job_id}": olddoors.JOBS_CLOSED,
    "/api/library/index": olddoors.INDEX_JOB_CLOSED,
}
# The files the static pages serve: the six pages and what they load; the rest are closed.
SERVED = {"home.html", "newmusic.html", "duplicates.html", "sets.html", "history.html", "runs.html",
          "nav.js", "workspace.js", "window.css"}
PAGE_NAMES = ("Home", "New music", "Duplicates", "Sets", "History", "Runs")


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "Music" / "Library"
    make_file(root / "House" / "Artist - Known.mp3", b"known")
    make_file(root / "House" / "Artist - Known (1).mp3", b"known")
    make_file(root / "House" / "Chammak Challo_spotdown.org.mp3", b"junk-name")
    make_file(root / "Inbox" / "Waiting.mp3", b"waiting")
    return root


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "House" / "Artist - Known.mp3"))
    return db


def _app(tmp_path: Path, lib: Path, live: Path | None):
    """The app exactly as `librarian app` builds it (not started), with the latch on."""
    home = tmp_path / "home"
    s = st.defaults(home, lib)
    s.first_run_passed = True
    ctx = WindowContext.create(home, settings=s, rb_live=live, probes=fake_probes(), persist=False)
    app, _server = launcher.build_server(ctx, 8793)
    return TestClient(app, base_url=LOCAL), ctx


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _example(path: str) -> str:
    """A real address for a route path: each {part} filled in."""
    return re.sub(r"\{[^}]+:path\}", "x/y", re.sub(r"\{[^}:]+\}", "abc123", path))


def _spellings(addr: str) -> list[str]:
    """The address, and other spellings of it a browser or a hand-typed request may send:
    other case, a trailing slash, doubled slashes (a leading pair is sent as %2F, which the
    server reads as "/": a bare "//" would name a host), percent-encoding, once and twice."""
    i = addr.index("/", 1) + 1 if addr.count("/") > 1 else 1  # the first letter after "/api/" (or "/")
    enc = "%{:02X}".format(ord(addr[i]))
    inner = addr[1:]
    doubled = "/" + inner.replace("/", "//") if "/" in inner else "/%2F" + inner
    return [addr, addr.upper(), addr.title(), addr + "/", doubled, "/%2F" + inner,
            addr[:i] + enc + addr[i + 1:], addr[:i] + enc.replace("%", "%25") + addr[i + 1:],
            doubled.upper() + "/"]


def test_every_route_is_called_by_one_of_the_six_pages_or_closed(tmp_path, lib, live):
    client, _ = _app(tmp_path, lib, live)
    kept, closed = set(), {}
    for r in client.app.routes:
        if isinstance(r, Mount):
            assert r.path in ("", "/") and r.name == "web"  # the static pages (the next test)
            continue
        sentence = olddoors.closed_sentence(r)
        if sentence is not None:
            closed[r.path] = sentence
            assert {"GET", "POST"} <= set(r.methods), r.path
            continue
        assert isinstance(r, APIRoute), r
        kept |= {(m, r.path) for m in r.methods if m != "HEAD"}
    assert kept == set(KEPT), (
        f"routes no page is known to call: {sorted(kept - set(KEPT))}; listed but gone: {sorted(set(KEPT) - kept)}. "
        "A route one of the six pages calls goes in KEPT with that page; any other is closed (window/olddoors.py).")
    assert closed == CLOSED
    for sentence in set(CLOSED.values()):  # one sentence, naming the page to use instead
        assert sentence.count(". ") == 0 and sentence.endswith("."), sentence
        assert any(name in sentence for name in PAGE_NAMES), sentence


def test_every_kept_route_is_called_by_the_pages_named_for_it():
    """The KEPT list is true: each page named for a route calls it in its scripts."""
    def source(page: str) -> str:
        if page == "launcher":
            return (SRC / "window" / "launcher.py").read_text(encoding="utf-8")
        return "\n".join((WEB_DIR / f).read_text(encoding="utf-8") for f in PAGES[page])

    for (method, path), pages in KEPT.items():
        if pages == ("address",):
            continue
        pieces = [p.strip("/") for p in re.split(r"\{[^}]+\}", path) if p.strip("/")]
        for page in pages:
            text = source(page)
            assert f'"{path}"' in text or all(p in text for p in pieces), (method, path, page)


def test_the_static_pages_serve_only_the_six_pages_and_what_they_load(tmp_path, lib, live):
    client, _ = _app(tmp_path, lib, live)
    files = {p.name for p in WEB_DIR.iterdir() if p.is_file()}
    closed_pages = {p.lstrip("/") for p in CLOSED if p.endswith(".html")}
    assert files == SERVED | closed_pages, f"a page that is neither served nor closed: {files - SERVED - closed_pages}"
    for name in sorted(SERVED):
        assert client.get(f"/{name}").status_code == 200, name
    for name in sorted(closed_pages):
        r = client.get(f"/{name}")
        assert r.status_code == 410 and "This page has closed" in r.text, name


def test_every_page_and_file_served_asks_the_server_each_time_and_the_closed_stay_closed(tmp_path, lib, live):
    """After the recheck (FINAL): every page, script and stylesheet the app serves carries
    "Cache-Control: no-cache", on a 200 and on the 304 that answers a matching If-None-Match or
    If-Modified-Since, so after an update the pages are the running server's. Every closed
    address still answers 410 with its sentence, a conditional request to a closed page too."""
    client, _ = _app(tmp_path, lib, live)
    for name in sorted(SERVED):
        for method in ("get", "head"):
            r = getattr(client, method)(f"/{name}")
            assert r.status_code == 200 and r.headers.get("cache-control") == "no-cache", (method, name, r.headers)
        etag, modified = r.headers["etag"], r.headers["last-modified"]
        for asked in ({"If-None-Match": etag}, {"If-Modified-Since": modified}):
            r = client.get(f"/{name}", headers=asked)
            assert r.status_code == 304 and r.headers.get("cache-control") == "no-cache", (name, asked, r.headers)
            assert r.headers.get("etag") == etag, name
    for path, sentence in CLOSED.items():
        r = client.get(_example(path))
        assert r.status_code == 410, (path, r.status_code)
        if path.endswith(".html"):
            assert "This page has closed" in r.text and sentence.replace("'", "&#x27;") in r.text, path
            for asked in ({"If-None-Match": "*"}, {"If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}):
                r = client.get(path, headers=asked)
                assert r.status_code == 410 and "This page has closed" in r.text, (path, asked)
        else:
            assert r.json() == {"detail": sentence}, path


def test_every_closed_address_answers_410_with_its_sentence_and_changes_nothing(tmp_path, lib, live):
    """GET and POST, under every spelling: 410 with its sentence. Requests that the old routes
    would have acted on (an apply of a cached plan, an upload, a duplicates apply, an undo)
    leave the files and the Rekordbox database byte for byte as they were."""
    client, ctx = _app(tmp_path, lib, live)
    downloads = ctx.home / "Downloads"
    make_file(downloads / "Kaya Mo - New One.mp3", b"new")
    files, dls, db = _tree(tmp_path / "Music"), _tree(downloads), rb_db.sha256_file(live)
    junk = lib / "House" / "Chammak Challo_spotdown.org.mp3"
    client.app.state.librarian.plans["p1"] = Plan(library_root=lib, actions=[
        Action(kind="move", src=junk, dest=lib / "Other" / junk.name, reason="t")])
    bodies = {
        "/api/apply": {"json": {"plan_id": "p1", "keep_ids": [0]}},
        "/api/inbox/upload": {"files": {"files": ("House/Artist - Known.mp3", b"\xff\xe3" + bytes(64), "audio/mpeg")}},
        "/api/dedupe/apply": {"json": {"decisions": [{"keep": str(lib / "House" / "Artist - Known.mp3"),
                                                      "drop": [str(lib / "House" / "Artist - Known (1).mp3")]}]}},
        "/api/undo": {"json": {"run_id": "20261201-100000-aaaaaa"}},
        "/api/settings/library": {"json": {"path": str(tmp_path)}},
        "/api/plan": {"json": {"mode": "cleanup"}},
        "/api/organise": {"json": {"folder": str(lib)}},
    }
    seen = 0
    for path, sentence in CLOSED.items():
        addr = _example(path)
        for spelt in _spellings(addr):
            for method in ("get", "post"):
                kw = bodies.get(addr, {}) if method == "post" else {}
                r = getattr(client, method)(spelt, **kw)
                assert r.status_code == 410, (method, spelt, r.status_code, r.text[:200])
                if path.endswith(".html"):
                    assert "This page has closed" in r.text and sentence.replace("'", "&#x27;") in r.text, spelt
                else:
                    assert r.json() == {"detail": sentence}, (method, spelt)
                seen += 1
    assert seen == len(CLOSED) * 9 * 2
    assert _tree(tmp_path / "Music") == files and _tree(downloads) == dls and rb_db.sha256_file(live) == db
    assert not db_runs_dir(lib).exists() and not (lib.parent / "_quarantine").exists()
    assert client.app.state.librarian.plans  # the cached plan was never consumed
    assert st.load(ctx.home) is None or st.load(ctx.home).library == lib


def test_the_root_spelt_with_two_slashes_does_not_load_the_old_page(tmp_path, lib, live):
    client, _ = _app(tmp_path, lib, live)
    assert client.get("/", follow_redirects=False).headers["location"] == "/home.html"
    # "//" matches no route, so the static pages would serve their folder's index.html (the old
    # plan page): the file it would serve is refused, whatever address reached it.
    for spelt in ("/%2F", "/%2F%2F", "/%2Findex.html", "/./index.html", "/.%2Findex.html", "/web/..%2Findex.html"):
        r = client.get(spelt, follow_redirects=False)
        assert r.status_code == 410 and "This page has closed" in r.text, spelt
        assert olddoors.INDEX_CLOSED in r.text, spelt


def test_a_closed_address_is_refused_to_another_website_first(tmp_path, lib, live):
    client, _ = _app(tmp_path, lib, live)
    for spelt in ("/API/APPLY", "/index.html/", "/api//dedupe/apply"):
        r = client.post(spelt, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403 and "Another website" in r.json()["detail"], spelt


def test_the_open_routes_keep_working_beside_the_closed_ones(tmp_path, lib, live):
    """A kept address next to a closed one is not caught by it (/api/jobs/current beside the
    closed /api/jobs/{job_id}; /api/rekordbox/guard beside the closed /api/rekordbox)."""
    client, ctx = _app(tmp_path, lib, live)
    assert client.get("/api/jobs/current").json() == {"job": None}
    assert client.get("/api/rekordbox/guard").json()["found"] is True
    j = client.post("/api/library/check").json()
    assert client.post(f"/api/jobs/{j['id']}/cancel").status_code in (200, 409)
    assert client.get("/api/home").status_code == 200 and client.get("/api/roots").status_code == 200
    assert client.get("/api/ping").json()["app"] == "librarian-window"


def test_the_switch_is_the_window_the_app_is_given(tmp_path, lib, live, first_run_home):
    """``librarian app`` gives create_app its window context, and only that app is closed.
    The old app (no window: the old pages' tests) keeps its pages and routes, behind the
    first-run latch (test_window_latch)."""
    cfg = AppConfig(library_root=lib, runs_dir=tmp_path / "runs", allowed_root_bases=[tmp_path])
    old = TestClient(create_app(cfg), base_url=LOCAL)
    assert old.get("/index.html").status_code == 200 and old.get("/dedupe.html").status_code == 200
    assert old.get("/api/config").status_code == 200 and old.get("/api/runs").status_code == 200
    assert old.post("/api/plan", json={"mode": "cleanup"}).status_code == 200
    assert old.get("/api/settings").status_code == 200 and old.get("/api/jobs").status_code == 200
    ctx = WindowContext.create(tmp_path / "h", settings=st.defaults(tmp_path / "h", lib), persist=False)
    new = TestClient(create_app(cfg, window=ctx), base_url=LOCAL)
    for path in ("/index.html", "/api/config", "/api/runs", "/api/settings", "/api/jobs"):
        assert new.get(path).status_code == 410, path
    assert new.post("/api/plan", json={"mode": "cleanup"}).status_code == 410
    built = launcher.build_server(ctx, 8793)[0]  # what `librarian app` serves
    assert {r.path for r in built.routes if olddoors.closed_sentence(r)} == set(CLOSED)
