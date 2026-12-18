"""The History page's routes (H1 to H8) and the closed Pulse door (P3), on made-up data."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, build_db, fake_probes,
)
from rb_testplays import add_history, add_play_track

from librarian.paths import db_runs_dir
from librarian.webapp.app import create_app
from librarian.webapp.state import AppConfig
from librarian.window import history as H
from librarian.window import settings as st
from librarian.window.history_routes import NO_SESSIONS, PULSE_CLOSED
from librarian.window.routes import WindowContext

LOCAL = "http://127.0.0.1"


def _client(home: Path, library: Path | None, live: Path | None):
    s = st.defaults(home, library)
    ctx = WindowContext.create(home, settings=s, rb_live=live, probes=fake_probes(), persist=False)
    lib = library or home / "unset"
    cfg = AppConfig(library_root=lib, runs_dir=db_runs_dir(lib), allowed_root_bases=[home])
    return TestClient(create_app(cfg, window=ctx), base_url=LOCAL), ctx


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    return tmp_path / "SSD" / "Library"  # never made: the drive is away


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb")
    c = sqlite3.connect(db)
    for i in range(1, 7):
        add_play_track(db, str(i), f"{lib}/House/t{i}.mp3", title=f"Track {i}", artist="Made Up", genre="House",
                       bpm=120 + i, key="Am", length=200 + 10 * i, plays=1 if i < 5 else 0,
                       file_date="2026-09-01", conn=c)
    add_play_track(db, "7", f"{tmp_path}/home/Downloads/t1.mp3", title="Track 1", artist="Made Up", genre=None,
                   bpm=121, key="Am", length=211, plays=1, cues=1, conn=c)
    for n in range(32):
        items = ["1", "7"] if n % 2 else ["2", "3"]
        if n >= 22:
            items.append("4")
        add_history(db, f"h{n}", f"HISTORY 2026-12-03 ({n + 1})", "2026-12-03 18:03:23", items, conn=c)
    add_history(db, "e1", "HISTORY 2025-07-31", "2025-07-31 10:00:00", [], conn=c)
    c.commit()
    c.close()
    return db


def test_overview_with_the_drive_away(tmp_path, lib, live):
    client, _ = _client(tmp_path / "home", lib, live)
    d = client.get("/api/history").json()
    assert d["state"] == "ready" and d["note"] == H.NOTE and d["message"] is None
    assert d["sessions"] == 32 and d["empty_lists"] == 1 and "1 empty history list" in d["empty_note"]
    w = d["window"]
    assert (w["key"], w["sessions"], w["label"]) == ("30", 30, "Last 30 sessions")
    assert w["plays"] == 30 * 2 + 10 and w["recordings"] == 4  # 1 and 7 are one recording
    assert [x["key"] for x in d["windows"]] == ["10", "30", "all"]
    assert client.get("/api/history?window=all").json()["window"]["sessions"] == 32
    r = client.get("/api/history?window=7")
    assert r.status_code == 400 and r.json()["detail"] == H.WINDOW_WORDS
    assert not lib.exists()


def test_most_played_trends_sessions_mix_and_not_played(tmp_path, lib, live):
    client, _ = _client(tmp_path / "home", lib, live)
    most = client.get("/api/history/most?window=10").json()["tracks"]
    assert most[0]["id"] == "7" and most[0]["plays"] == 10 and most[0]["copies"] == 2
    t = client.get("/api/history/trends").json()
    assert [r["id"] for r in t["risers"]] == ["4"] and t["fallers"] == [] and t["needed"] == 0
    s = client.get("/api/history/sessions?window=10").json()["sessions"]
    assert len(s) == 10 and s[0]["id"] == "h31" and s[0]["tracks"] == 3 and s[0]["genres"] == ["House"]
    one = client.get("/api/history/sessions/h31").json()
    assert [x["n"] for x in one["tracks"]] == [1, 2, 3] and one["tracks"][0]["tempo"] == 121.0
    assert one["tracks"][0]["key"] == "Am"
    assert client.get("/api/history/sessions/e1").status_code == 404  # an empty list is not a session
    m = client.get("/api/history/mix?window=all").json()
    assert m["total"] == 32 * 2 + 10 and m["genres"][0]["name"] in ("House", "No genre")
    n = client.get("/api/history/not-played").json()
    assert n["count"] == 2 and [t["id"] for g in n["groups"] for t in g["tracks"]] == ["5", "6"]


def test_with_no_rekordbox_library_nothing_errors(tmp_path, lib):
    client, _ = _client(tmp_path / "home", lib, None)
    for path in ("/api/history", "/api/history/most", "/api/history/trends", "/api/history/sessions",
                 "/api/history/mix", "/api/history/not-played"):
        r = client.get(path)
        assert r.status_code == 200 and r.json()["state"] == "none", path
        assert "No Rekordbox library" in r.json()["message"]
    assert client.get("/api/history/sessions/x").status_code == 409


def test_no_sessions_yet(tmp_path, lib):
    db = build_db(tmp_path / "rb")
    client, _ = _client(tmp_path / "home", lib, db)
    d = client.get("/api/history").json()
    assert d["state"] == "ready" and d["sessions"] == 0 and d["message"] == NO_SESSIONS
    assert client.get("/api/history/trends").json()["needed"] == 30


def _tree(root: Path) -> dict:
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            out[str(p)] = (p.stat().st_size, p.stat().st_mtime_ns)
    return out


def test_history_changes_nothing(tmp_path, lib, live):
    """H8: every History route is a read, and nothing on disk changes."""
    client, _ = _client(tmp_path / "home", lib, live)
    client.get("/api/history")  # the first read of Rekordbox's facts
    before = _tree(tmp_path)
    for path in ("/api/history", "/api/history/most", "/api/history/trends", "/api/history/sessions",
                 "/api/history/sessions/h3", "/api/history/mix", "/api/history/not-played", "/history.html"):
        assert client.get(path).status_code == 200, path
        assert client.post(path).status_code == 405, path
    assert _tree(tmp_path) == before


# --- P3: the old Pulse page and routes are closed --------------------------------------------------
OLD = [("get", "/api/pulse"), ("get", "/api/pulse/usb"), ("post", "/api/pulse/ingest"),
       ("post", "/api/pulse/organise"), ("get", "/api/pulse/sets"), ("post", "/api/pulse/sets"),
       ("get", "/api/pulse/next?track=x"), ("get", "/api/pulse/sets/report?key=a|b"),
       ("get", "/api/pulse/sets/card?key=a|b")]


def test_the_old_pulse_door_refuses_under_the_fake_home(tmp_path, lib, live, monkeypatch):
    """Nothing in the window reads a stick or writes under the old DJ folder."""
    from librarian import history_archive, pulse_usb, rb_db, setlog

    home = Path.home()  # the guard's fake home: the old routes used it
    dj = home / "DJ"
    had = dj.exists()
    before = _tree(dj) if had else None
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"{name} was called")
        return f

    for mod, name in ((pulse_usb, "find_usbs"), (pulse_usb, "read_stick"), (pulse_usb, "usb_insights"),
                      (pulse_usb, "stick_sets"), (pulse_usb, "available"), (setlog, "save_one"),
                      (setlog, "load"), (rb_db, "locate_db")):
        monkeypatch.setattr(mod, name, boom(name))
    monkeypatch.setattr(history_archive, "DIR", tmp_path / "must-not-exist")
    client, _ = _client(tmp_path / "home", lib, live)
    for method, path in OLD:
        kw = {"json": {"folder": str(tmp_path), "key": "a|b"}} if method == "post" else {}
        r = getattr(client, method)(path, **kw)
        assert r.status_code == 410 and r.json()["detail"] == PULSE_CLOSED, path
    page = client.get("/pulse.html")
    assert page.status_code == 410 and "History page" in page.text and 'href="/history.html"' in page.text
    assert '<script src="/nav.js"></script>' in page.text
    assert calls == []
    assert dj.exists() == had and (_tree(dj) if had else None) == before
    assert not (tmp_path / "must-not-exist").exists()
    # the guard on every route still comes first
    r = client.get("/api/pulse", headers={"Host": "evil.example"})
    assert r.status_code == 403


def test_the_nav_opens_the_new_history_page(tmp_path, lib):
    client, _ = _client(tmp_path / "home", lib, None)
    nav = client.get("/nav.js").text
    assert '["history", "/history.html"' in nav and "/pulse.html" not in nav
    page = client.get("/history.html").text
    assert '<nav class="tabs" id="nav" data-active="history"></nav>' in page
    assert '<script src="/nav.js"></script>' in page and '<link rel="stylesheet" href="/window.css" />' in page
    assert "https://" not in page and "cdn" not in page.lower()  # nothing from the internet
    assert "/api/pulse" not in page and "method:" not in page  # reads only
