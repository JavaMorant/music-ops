"""The Sets page's routes (S3 to S9, P3, P4, G7, G12, G14) on made-up data: a test database
built from the real schema's DDL, a made-up library of tiny files, fake probes."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, build_db, fake_probes, ins, make_file,
)
from rb_testplays import add_history, add_play_track

from librarian import rb_db
from librarian.paths import db_runs_dir
from librarian.webapp.app import create_app
from librarian.webapp.state import AppConfig
from librarian.window import sets as S
from librarian.window import settings as st
from librarian.window import setwrite as W
from librarian.window.routes import PLUG_IN, WindowContext
from librarian.window.sets_routes import SETPLAN_CLOSED

LOCAL = "http://127.0.0.1"
KEYS = ["Am", "Em", "Bm", "C", "G", "D", "F#m", "Dm", "8A", "Fm"]


def _client(home: Path, library: Path, live: Path | None, *, probes=None, passed=True):
    """``passed``: the settings say the supervised first run has been done (G14), as the app
    reads them from the file at start; False shows the app with changes switched off."""
    s = st.defaults(home, library)
    s.genre_folder = "Genres"
    s.first_run_passed = passed
    ctx = WindowContext.create(home, settings=s, rb_live=live, probes=probes or fake_probes(), persist=False)
    cfg = AppConfig(library_root=library, runs_dir=db_runs_dir(library), allowed_root_bases=[home])
    return TestClient(create_app(cfg, window=ctx), base_url=LOCAL), ctx


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    lib = tmp_path / "SSD" / "Library"
    for g in ("House", "Amapiano"):
        (lib / g).mkdir(parents=True)
    return lib


def _seed(db: Path, lib: Path, *, sets_folder=True, n=36):
    c = sqlite3.connect(db)
    ins(c, "djmdPlaylist", ID="502", Seq=2, Name="Amapiano", Attribute=0, ParentID="500", UUID="u-p2",
        rb_local_usn=4)
    if sets_folder:
        ins(c, "djmdPlaylist", ID="600", Seq=2, Name="Sets", Attribute=1, ParentID="root", UUID="u-s",
            rb_local_usn=4)
    for i in range(1, n + 1):
        g = "House" if i % 2 else "Amapiano"
        path = lib / g / f"Artist {i} - Track {i}.mp3"
        make_file(path, f"audio {i}".encode())
        add_play_track(db, str(i), str(path), title=f"Track {i}", artist=f"Artist {i}", genre=g,
                       bpm=112 + (i % 14), key=KEYS[i % len(KEYS)], length=180 + i, plays=i % 5, conn=c)
    add_history(db, "h1", "HISTORY 2026-12-03 (1)", "2026-12-03 18:00:00", ["1", "3", "5", "7"], conn=c)
    c.commit()
    c.close()


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    _seed(db, lib)
    return db


def _write_db(db: Path, fn) -> None:
    """A change made by "Rekordbox" (plain SQL), closed at once so no side file stays."""
    c = sqlite3.connect(db)
    try:
        fn(c)
        c.commit()
    finally:
        c.close()


def _job(client, ctx, r):
    assert r.status_code == 200, r.text
    j = ctx.jobs.wait(r.json()["id"], timeout=30)
    assert j.state == "done", (j.state, j.error)
    return j


def _proposed(client, ctx, **inputs):
    d = client.post("/api/sets", json={"name": inputs.pop("name", "Friday")}).json()
    r = client.put(f"/api/sets/{d['id']}", json={"minutes": 30, "minutes_each": 3, **inputs})
    assert r.status_code == 200, r.text
    _job(client, ctx, client.post(f"/api/sets/{d['id']}/propose", json={}))
    return client.get(f"/api/sets/{d['id']}").json()


def _playlist(live: Path, name: str):
    with rb_db.snapshot(live) as snap:
        rows = snap.query("SELECT ID, ParentID FROM djmdPlaylist WHERE Name = ? AND Attribute = 0", (name,))
        if not rows:
            return None, None, []
        pid, parent = rows[0]
        ids = [r[0] for r in snap.query("SELECT ContentID FROM djmdSongPlaylist WHERE PlaylistID = ? "
                                        "ORDER BY TrackNo", (pid,))]
        return pid, parent, ids


# --- inputs and the proposal ------------------------------------------------------------------------
def test_the_page_lists_his_genres_and_the_crowds(tmp_path, lib, live):
    client, _ = _client(tmp_path / "home", lib, live)
    d = client.get("/api/sets").json()
    assert d["state"] == "ready" and d["genres"] == ["House", "Amapiano"]
    assert [c["label"] for c in d["crowds"]] == ["Warm-up", "Build", "Peak time", "Closing", "Two peaks"]


def test_propose_with_the_drive_away_but_not_write(tmp_path, lib, live):
    away = tmp_path / "Gone" / "Library"  # never made
    _seed_paths = live  # the facts name tracks under lib; the library setting points elsewhere and is away
    client, ctx = _client(tmp_path / "home", away, _seed_paths)
    _write_db(live, lambda c: c.execute("UPDATE djmdContent SET FolderPath = replace(FolderPath, ?, ?)",
                                        (str(lib), str(away))))
    v = _proposed(client, ctx, genres=[["House", 100]])
    assert len(v["rows"]) == 10 and all(r["genre"] == "House" for r in v["rows"])
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert not w["enabled"] and w["message"].startswith(PLUG_IN)
    r = client.post(f"/api/sets/{v['id']}/write")
    assert r.status_code == 409 and r.json()["detail"].startswith(PLUG_IN)
    assert not away.exists() and not (tmp_path / "Gone").exists()


def test_inputs_are_checked_and_kept(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    d = client.post("/api/sets", json={"name": "Friday"}).json()
    url = f"/api/sets/{d['id']}"
    assert client.put(url, json={"minutes": 5}).status_code == 400
    assert client.put(url, json={"crowd": "journey"}).status_code == 400
    assert client.put(url, json={"genres": [["Techno", 50]]}).status_code == 400
    assert client.put(url, json={"must": ["999"]}).status_code == 400
    other = client.post("/api/sets", json={"name": "Saturday"}).json()
    assert client.put(f"/api/sets/{other['id']}", json={"name": "friday"}).status_code == 409
    v = client.put(url, json={"minutes": 90, "crowd": "closing", "genres": [["Amapiano", 70], ["House", 30]],
                              "must": ["4"], "dial": 80}).json()
    assert (v["minutes"], v["crowd"], v["genres"], v["dial"]) == (90, "closing", [["Amapiano", 70], ["House", 30]], 80)
    assert v["must"] == [{"id": "4", "title": "Artist 4 – Track 4"}]
    found = client.get("/api/sets/search", params={"q": "artist 17"}).json()["results"]
    assert [(r["id"], r["title"], r["problem"]) for r in found] == [("17", "Track 17", None)]
    assert client.get("/api/sets/search", params={"q": "  "}).json()["results"] == []


def test_the_minutes_of_each_track_are_kept_as_he_chose_them(tmp_path, lib, live):
    """Minutes of each track (after the first run, S9): one of the overview's list, kept with the set."""
    home = tmp_path / "home"
    client, ctx = _client(home, lib, live)
    assert client.get("/api/sets").json()["limits"] == {"minutes": [15, 360], "must": 30, "each": [1, 1.5, 2, 3]}
    d = client.post("/api/sets", json={"name": "Friday"}).json()
    url = f"/api/sets/{d['id']}"
    assert d["minutes_each"] == 2  # a new set starts at 2
    for each in (1, 2, 3, 1.5):
        assert client.put(url, json={"minutes_each": each}).json()["minutes_each"] == each
    client2, ctx2 = _client(home, lib, live)  # the app started again
    assert client2.get(url).json()["minutes_each"] == 1.5
    assert client2.put(url, json={"minutes": 30}).json()["minutes_each"] == 1.5  # another input leaves it
    _job(client2, ctx2, client2.post(f"{url}/propose", json={}))
    v = client2.get(url).json()
    assert len(v["rows"]) == 20 and v["minutes_each"] == 1.5
    assert v["total"]["words"].startswith("20 tracks for 30 minutes: about 1.5 min of each as you mix. ")


@pytest.mark.parametrize("minutes, places", [(60, 30), (15, 8)])
def test_a_new_set_made_on_the_page_starts_at_two_minutes_of_each_track(tmp_path, lib, live, minutes, places):
    """S9.1 amended by his answer of 26 Dec: "New set" starts at 2, and its first proposal is planned at 2."""
    client, ctx = _client(tmp_path / "home", lib, live)
    d = client.post("/api/sets", json={"name": "New"}).json()
    url = f"/api/sets/{d['id']}"
    assert d["minutes_each"] == 2 and client.get(url).json()["minutes_each"] == 2
    client.put(url, json={"minutes": minutes})
    _job(client, ctx, client.post(f"{url}/propose", json={}))
    v = client.get(url).json()
    assert len(v["rows"]) == places and v["minutes_each"] == 2
    assert v["total"]["words"].startswith(f"{places} tracks for {minutes} minutes: about ")


def test_minutes_of_each_track_that_are_not_in_the_list_are_refused(tmp_path, lib, live):
    home = tmp_path / "home"
    client, _ = _client(home, lib, live)
    url = f"/api/sets/{client.post('/api/sets', json={'name': 'Friday'}).json()['id']}"
    client.put(url, json={"minutes_each": 1.5})
    for wrong in (4, 0, 2.5):
        r = client.put(url, json={"minutes_each": wrong})
        assert r.status_code == 400 and r.json()["detail"] == "The minutes of each track must be 1, 1.5, 2 or 3.", wrong
        assert client.get(url).json()["minutes_each"] == 1.5
    assert json.loads((st.support_dir(home) / "sets" / "Friday.json").read_text())["minutes_each"] == 1.5
    sets = client.app.state.sets  # while the set is being proposed or written: refused like every input
    sets.busy.add(url.rsplit("/", 1)[-1])
    r = client.put(url, json={"minutes_each": 2})
    assert r.status_code == 409 and r.json()["detail"] == S.BUSY
    sets.busy.clear()
    assert client.get(url).json()["minutes_each"] == 1.5


def test_the_set_stays_as_it_is_until_he_proposes_again(tmp_path, lib, live):
    """S9.5: a change of the minutes of each track moves nothing in the set on the page."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx, minutes=15, must=["4", "5", "6", "7", "8", "9"])  # one more than the 5 places
    url = f"/api/sets/{v['id']}"
    v = client.post(f"{url}/places/1/lock", json={"entry": v["rows"][1]["id"], "locked": True}).json()
    assert len(v["rows"]) == 5 and v["total"]["words"].startswith("5 tracks for 15 minutes: about 3 min of each")
    assert len(v["notes"]) == 1 and "did not fit" in v["notes"][0]
    after = client.put(url, json={"minutes_each": 1}).json()
    assert after["minutes_each"] == 1
    assert {k: x for k, x in after.items() if k != "minutes_each"} == {
        k: x for k, x in v.items() if k != "minutes_each"}  # the rows, the locks, the notes, the total, when
    assert client.get(f"{url}/write").json()["enabled"]  # and it can still be written as it is
    _job(client, ctx, client.post(f"{url}/propose", json={"again": True}))
    now = client.get(url).json()
    assert len(now["rows"]) == 15 and now["rows"][1]["id"] == v["rows"][1]["id"] and now["rows"][1]["locked"]
    assert {"4", "5", "6", "7", "8", "9"} <= {r["id"] for r in now["rows"]} and now["notes"] == []
    assert now["total"]["words"].startswith("15 tracks for 15 minutes: about 1 min of each as you mix. ")


def _fifteen_then_five(client, ctx, lock_at: int, **inputs):
    """A set of 15 tracks for 15 minutes with place ``lock_at`` locked, proposed again at 3 minutes each."""
    v = _proposed(client, ctx, minutes=15, minutes_each=1, **inputs)
    assert len(v["rows"]) == 15
    url, row = f"/api/sets/{v['id']}", v["rows"][lock_at - 1]
    client.post(f"{url}/places/{lock_at - 1}/lock", json={"entry": row["id"], "locked": True})
    client.put(url, json={"minutes_each": 3})
    _job(client, ctx, client.post(f"{url}/propose", json={"again": True}))
    return row, client.get(url).json()


def test_a_lock_past_the_last_place_is_named_with_the_number_of_places(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    row, v = _fifteen_then_five(client, ctx, 9, crowd="closing")
    assert len(v["rows"]) == 5 and row["id"] not in [r["id"] for r in v["rows"]]
    assert v["notes"] == [f"Locked track {row['artist']} – {row['title']} did not fit in a set of 5 tracks, "
                          "so it is out."]


def test_a_dropped_lock_that_is_chosen_again_for_another_place_is_not_said_to_be_out(tmp_path, lib, live):
    """With few tracks the search can choose it again, unlocked, for a place in the new set: then it is not out."""
    client, ctx = _client(tmp_path / "home", lib, live)
    row, v = _fifteen_then_five(client, ctx, 9, crowd="peak")
    now = {r["id"]: r for r in v["rows"]}
    assert len(now) == 5 and row["id"] in now and not now[row["id"]]["locked"] and v["notes"] == []


def test_a_locked_must_play_that_is_in_the_new_set_is_not_said_to_be_out(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    row, v = _fifteen_then_five(client, ctx, 8, must=["4"])
    assert row["id"] == "4" and row["must"]  # the must-play stood at place 8 of 15, past the last place of 5
    assert len(v["rows"]) == 5 and "4" in [r["id"] for r in v["rows"]] and v["notes"] == []


def test_lock_swap_remove_and_propose_again(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    url, ids = f"/api/sets/{v['id']}", [r["id"] for r in v["rows"]]
    v = client.post(f"{url}/places/2/lock", json={"entry": ids[2], "locked": True}).json()
    assert v["rows"][2]["locked"]
    choices = client.get(f"{url}/places/5/choices", params={"entry": ids[5]}).json()["choices"]
    assert len(choices) == 5
    v = client.post(f"{url}/places/5/swap", json={"entry": ids[5], "to": choices[0]["id"]}).json()
    now = [r["id"] for r in v["rows"]]
    assert now[5] == choices[0]["id"] and now[:5] == ids[:5] and now[6:] == ids[6:]
    v = client.post(f"{url}/places/7/remove", json={"entry": ids[7]}).json()
    assert len(v["rows"]) == 9 and ids[7] not in [r["id"] for r in v["rows"]]
    r = client.post(f"{url}/places/7/remove", json={"entry": ids[7]})
    assert r.status_code == 409 and "changed since" in r.json()["detail"]
    _job(client, ctx, client.post(f"{url}/propose", json={"again": True}))
    v = client.get(url).json()
    again = [r["id"] for r in v["rows"]]
    assert again[2] == ids[2] and again[5] == choices[0]["id"] and ids[7] not in again
    assert len(again) == 10


def test_a_draft_survives_a_restart(tmp_path, lib, live):
    home = tmp_path / "home"
    client, ctx = _client(home, lib, live)
    v = _proposed(client, ctx, name="Keep me")
    assert (st.support_dir(home) / "sets" / "Keep me.json").is_file()
    client2, _ = _client(home, lib, live)
    again = client2.get(f"/api/sets/{v['id']}").json()
    assert [r["id"] for r in again["rows"]] == [r["id"] for r in v["rows"]]


# --- writing into Rekordbox (S7) ---------------------------------------------------------------------
def test_write_into_the_sets_folder_show_it_on_runs_and_undo(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    ids = [r["id"] for r in v["rows"]]
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert w["enabled"] and w["where"]["in_folder"] and w["guard"]["ok"] and w["button"] == 'Write "Friday" into Rekordbox'
    j = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write"))
    res = j.result
    assert res["ok"] and res["headline"] == ('Written into Rekordbox: the playlist "Friday" in your Sets folder, with '
                                             '10 tracks in the order of the set. Open Rekordbox to play it.')
    pid, parent, entries = _playlist(live, "Friday")
    assert parent == "600" and entries == ids
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["what"] == 'Wrote the set "Friday" into Rekordbox: a playlist in your Sets folder with 10 tracks.'
    assert "the playlist \"Friday\" was made in your Sets folder" in runs[0]["rekordbox"] and runs[0]["undoable"]
    # U2: the Undo question comes from the server, the same on Runs, Home and the Sets page
    question = runs[0]["undo_question"]
    assert question == ('Undo the set "Friday"? Its 10 tracks are taken back out of the playlist "Friday" in '
                        "Rekordbox; a track you added there yourself stays. No file moves, and the playlist itself "
                        "stays: delete it in Rekordbox if you want.")
    assert client.get("/api/home").json()["runs"][0]["undo_question"] == question
    assert client.get(f"/api/sets/{v['id']}").json()["written_state"]["status"] == "applied"
    assert client.get(f"/api/sets/{v['id']}").json()["written_state"]["undo_question"] == question
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert not w["enabled"] and w["message"] == ('This set is in Rekordbox already, as "Friday". To write it again, '
                                                 "give it another name.")
    u = client.post("/api/window/undo", json={"run_id": res["run_id"]}).json()
    assert u["message"] == ('Undone: 10 tracks taken back out of the playlist "Friday" in Rekordbox. The playlist '
                            "itself stays, empty: delete it in Rekordbox if you want (right-click it, then Delete).")
    assert u["notes"] == [] and u["headline"] == u["message"] and u["tone"] == "ok" and u["files"] == []
    pid2, parent2, entries2 = _playlist(live, "Friday")
    assert pid2 == pid and parent2 == "600" and entries2 == []
    row = client.get("/api/window/runs").json()["runs"][0]
    assert row["status"] == "undone" and row["rekordbox"] == W.UNDO_LEAVES  # the shape of other runs' words
    assert row["status_words"] == 'Undone: 10 tracks taken back out of the playlist "Friday".'
    assert row["what"] == 'Wrote the set "Friday" into Rekordbox: a playlist in your Sets folder with 10 tracks.'
    assert row["undo_question"] is None and row["undo_lines"] == [] and not row["undoable"]
    ws = client.get(f"/api/sets/{v['id']}").json()["written_state"]
    assert ws["status"] == "undone" and W.UNDO_LEAVES in ws["words"]
    # writing again under the same name is refused: the playlist is still there
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert not w["enabled"] and w["message"].startswith('The playlist "Friday" that Undo left is still in')
    client.put(f"/api/sets/{v['id']}", json={"name": "Friday again"})
    assert client.get(f"/api/sets/{v['id']}/write").json()["enabled"]


def test_the_write_job_asks_the_shared_status_again_under_the_apply_lock(tmp_path, lib, live):
    """G14: the job checks the latch again before anything changes (as filing and setting
    aside do), so a write that got past the route while it was on writes nothing."""
    from librarian.window import sets as S

    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    ctx.settings.first_run_passed = False  # (as if it were off when the job starts)

    class Handle:
        def progress(self, *a):
            pass

        def point_of_no_return(self):
            raise AssertionError("the write went past its checks")

    res = W._write(ctx, client.app.state.sets, S.PoolCache(), v["id"], Handle())
    assert not res["ok"] and res["message"] == "Nothing was written. " + st.FIRST_RUN_LATCH
    assert res["reasons"] == [st.FIRST_RUN_LATCH]
    assert _playlist(live, "Friday")[0] is None and not db_runs_dir(lib).exists()


def test_without_a_sets_folder_it_goes_at_the_top_level(tmp_path, lib):
    db = build_db(tmp_path / "rb2", xml=True)
    _seed(db, lib, sets_folder=False)
    client, ctx = _client(tmp_path / "home", lib, db)
    v = _proposed(client, ctx, name="Top")
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert not w["where"]["in_folder"] and "make a playlist folder named Sets" in w["where"]["words"]
    _job(client, ctx, client.post(f"/api/sets/{v['id']}/write"))
    _pid, parent, entries = _playlist(db, "Top")
    assert parent == "root" and len(entries) == 10


def test_the_refusals_say_what_to_do(tmp_path, lib, live):
    home = tmp_path / "home"
    client, ctx = _client(home, lib, live, passed=False)
    v = _proposed(client, ctx)
    url = f"/api/sets/{v['id']}"
    w = client.get(f"{url}/write").json()
    # G14: the shared status's latch, the same sentence as New music and Duplicates, never "Check again"
    assert not w["enabled"] and w["latch"] and w["message"] == st.FIRST_RUN_LATCH
    assert w["guard"]["latched"] and w["guard"]["reasons"] == [st.FIRST_RUN_LATCH]
    r = client.post(f"{url}/write")
    assert r.status_code == 409 and r.json()["detail"] == st.FIRST_RUN_LATCH
    assert client.get("/api/jobs/current").json()["job"]["kind"] == "propose-set"  # no write was started
    page = client.get("/sets.html").text
    bar = page[page.index("async function writeCheck()"):page.index("function written()")]
    assert "!w.latch && !g.latched" in bar  # the latch is not offered "Check again"
    ctx.settings.first_run_passed = True  # the lead's hand edit, read when the app starts
    # a name that is taken in that place
    _write_db(live, lambda c: ins(c, "djmdPlaylist", ID="601", Seq=1, Name="friday", Attribute=0,
                                  ParentID="600", UUID="u-x", rb_local_usn=9))
    w = client.get(f"{url}/write").json()
    assert not w["enabled"] and "Give this set another name" in w["message"]
    client.put(url, json={"name": "Friday late"})
    # a missing file
    first = v["rows"][0]
    gone = next(lib.rglob(f"Artist {first['id']} - *.mp3"))
    gone.rename(gone.with_suffix(".bak"))
    w = client.get(f"{url}/write").json()
    assert not w["enabled"] and w["missing"][0]["place"] == 1 and "not on this Mac" in w["message"]
    assert client.post(f"{url}/write").status_code == 409
    gone.with_suffix(".bak").rename(gone)
    # the guard refuses while a side file sits beside the database; "Check again" after it is gone
    side = live.with_name("master.db-shm")
    side.write_bytes(b"")
    w = client.get(f"{url}/write").json()
    assert not w["enabled"] and not w["guard"]["ok"] and w["message"].startswith("Rekordbox must be closed")
    assert client.post(f"{url}/write").status_code == 409
    side.unlink()
    w = client.get(f"{url}/write").json()
    assert w["enabled"] and w["guard"]["ok"], w
    assert _playlist(live, "Friday late")[0] is None  # nothing was written by any refusal


def _deleted_playlist(live: Path, name: str, *, pid="700", parent="600", old_entry="2"):
    """A playlist Rekordbox keeps marked deleted, with one entry of an old set in it."""
    def fn(c):
        ins(c, "djmdPlaylist", ID=pid, Seq=3, Name=name, Attribute=0, ParentID=parent, UUID=f"u-{pid}",
            rb_local_usn=9, rb_local_deleted=1)
        ins(c, "djmdSongPlaylist", ID=f"sp-{pid}", PlaylistID=pid, ContentID=old_entry, TrackNo=1,
            UUID=f"u-sp-{pid}", rb_local_usn=9, rb_local_deleted=1)
    _write_db(live, fn)


def _rows_of(live: Path, pid: str) -> int:
    with rb_db.snapshot(live) as snap:
        return snap.query("SELECT count(*) FROM djmdSongPlaylist WHERE PlaylistID = ?", (pid,))[0][0]


def test_a_name_held_by_a_playlist_rekordbox_marks_deleted_is_refused(tmp_path, lib, live):
    """S7: two sets are never merged, not even into a playlist Rekordbox keeps as deleted
    (the writer's edit 4 would find that row and add the set to it)."""
    client, ctx = _client(tmp_path / "home", lib, live)
    _deleted_playlist(live, "Saturday")
    v = _proposed(client, ctx, name="Saturday")
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert not w["enabled"] and "Give this set another name" in w["message"], w
    assert "deleted" in w["message"]
    r = client.post(f"/api/sets/{v['id']}/write")
    assert r.status_code == 409 and "another name" in r.json()["detail"]
    assert _rows_of(live, "700") == 1  # nothing was added to the deleted row
    client.put(f"/api/sets/{v['id']}", json={"name": "Saturday late"})
    assert client.get(f"/api/sets/{v['id']}/write").json()["enabled"]


def test_a_write_that_found_its_playlist_already_there_is_not_called_a_success(tmp_path, lib, live, monkeypatch):
    """When edit 4 reports the playlist was already there (the check before the run missed
    it), the result is not a success, and the page and Runs never say the playlist was made."""
    client, ctx = _client(tmp_path / "home", lib, live)
    _deleted_playlist(live, "Saturday")
    v = _proposed(client, ctx, name="Saturday")
    monkeypatch.setattr(W, "deleted_name_refusal", lambda *a, **k: None)
    j = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write"))
    res = j.result
    assert not res["ok"] and res["undo"] and res["run_id"]
    assert "already" in res["message"] and "Undo" in res["message"]
    ws = client.get(f"/api/sets/{v['id']}").json()["written_state"]
    assert ws["status"] == "applied" and ws.get("merged")
    assert "Open Rekordbox to play it" not in ws["words"] and "already" in ws["words"]
    row = client.get("/api/window/runs").json()["runs"][0]
    assert "was made" not in (row["rekordbox"] or "") and "already" in row["what"]
    w = client.get(f"/api/sets/{v['id']}/write").json()
    assert not w["enabled"]
    u = client.post("/api/window/undo", json={"run_id": res["run_id"]}).json()
    assert "stays, empty" not in u["message"]
    assert _rows_of(live, "700") == 1  # Undo took the set's tracks back out; the old entry stays


def test_the_undo_words_are_true_when_he_changed_the_playlist_in_rekordbox(tmp_path, lib, live):
    """U2: the words after an undo come from what is there, never a fixed "stays, empty"."""
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    res = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write")).result
    pid, _parent, entries = _playlist(live, "Friday")

    def his_session(c):  # took one out and added his own track at the top
        c.execute("DELETE FROM djmdSongPlaylist WHERE PlaylistID = ? AND ContentID = ?", (pid, entries[3]))
        c.execute("UPDATE djmdSongPlaylist SET TrackNo = TrackNo + 1 WHERE PlaylistID = ?", (pid,))
        ins(c, "djmdSongPlaylist", ID="his-1", PlaylistID=pid, ContentID="36", TrackNo=1, UUID="u-his",
            rb_local_usn=99)
    _write_db(live, his_session)
    u = client.post("/api/window/undo", json={"run_id": res["run_id"]}).json()
    assert _playlist(live, "Friday")[2] == ["36"]
    assert "empty" not in u["message"] and "9 tracks taken back out" in u["message"], u
    assert "1 track you added" in u["message"] and "1 track was already out of it" in u["message"]
    assert u["tone"] == "warm"  # some of its tracks were no longer there: amber, from the server
    row = client.get("/api/window/runs").json()["runs"][0]
    assert "empty" not in row["rekordbox"]
    ws = client.get(f"/api/sets/{v['id']}").json()["written_state"]
    assert "empty" not in ws["words"]


def test_the_undo_words_say_so_when_he_deleted_the_playlist(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx)
    res = _job(client, ctx, client.post(f"/api/sets/{v['id']}/write")).result
    pid = _playlist(live, "Friday")[0]
    _write_db(live, lambda c: (c.execute("DELETE FROM djmdSongPlaylist WHERE PlaylistID = ?", (pid,)),
                               c.execute("DELETE FROM djmdPlaylist WHERE ID = ?", (pid,))))
    u = client.post("/api/window/undo", json={"run_id": res["run_id"]}).json()
    assert "stays" not in u["message"] and "no longer in Rekordbox" in u["message"], u
    assert u["tone"] == "warm"


# --- the old door and the page (P3, G10) --------------------------------------------------------------
OLD = [("post", "/api/setplan"), ("get", "/api/setplan/sp-12345678"), ("post", "/api/setplan/sp-12345678/reroll"),
       ("get", "/api/setplan/sp-12345678/export?fmt=xml")]


def _tree(p: Path) -> dict:
    return {str(x.relative_to(p)): x.stat().st_size for x in p.rglob("*")}


def test_the_old_set_builder_refuses_under_the_fake_home(tmp_path, lib, live, monkeypatch):
    """Nothing in the window reads a stick or writes under the old DJ folder."""
    from librarian import pulse_usb, setlog
    from librarian.setplan import store

    dj = Path.home() / "DJ"  # the guard's fake home: the old routes used it
    had = dj.exists()
    before = _tree(dj) if had else None
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"{name} was called")
        return f

    for mod, name in ((pulse_usb, "find_usbs"), (pulse_usb, "read_stick"), (setlog, "save_one"),
                      (store, "load_pool_cached"), (store, "save_plan")):
        monkeypatch.setattr(mod, name, boom(name))
    client, ctx = _client(tmp_path / "home", lib, live)
    for method, path in OLD:
        r = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 410 and r.json()["detail"] == SETPLAN_CLOSED, path
    page = client.get("/setplan.html")
    assert page.status_code == 410 and 'href="/sets.html"' in page.text and "Sets page" in page.text
    _proposed(client, ctx)  # the new page works and touches none of it either
    assert calls == []
    assert dj.exists() == had and (_tree(dj) if had else None) == before
    assert not (db_runs_dir(lib) / "setplan-pool.json").exists()
    assert client.get("/api/setplan", headers={"Host": "evil.example"}).status_code == 403


FORBIDDEN = ("journey", "arc", "harmonic", "freshness", "reroll", "anchor")


def test_the_nav_opens_the_sets_page_in_plain_words(tmp_path, lib):
    client, _ = _client(tmp_path / "home", lib, None)
    nav = client.get("/nav.js").text
    assert '["sets", "/sets.html"' in nav and "/setplan.html" not in nav
    page = client.get("/sets.html").text
    assert '<nav class="tabs" id="nav" data-active="sets"></nav>' in page
    assert '<script src="/nav.js"></script>' in page and '<link rel="stylesheet" href="/window.css" />' in page
    assert "https://" not in page and "cdn" not in page.lower() and "/api/setplan" not in page
    for word in FORBIDDEN:
        assert not re.search(rf"\b{word}\b", page, re.I), word
    assert "innerHTML = `" not in page or "esc(" in page


def test_the_page_has_the_minutes_of_each_track_beside_the_length(tmp_path, lib):
    """Minutes of each track (after the first run, S9): the list, its options, both sends and the new sentence."""
    client, _ = _client(tmp_path / "home", lib, None)
    page = client.get("/sets.html").text
    row = page[page.index('<label for="minutes">Length</label>'):page.index("<label>Crowd</label>")]
    assert re.sub(r"\s+", " ", re.sub(r"<select[^>]*></select>", "[list]", re.sub(r"<input[^>]*>", "[number]", row))
                  ).endswith('<div class="row">[number] <span class="muted">minutes, about</span> [list] '
                             '<span class="muted">min of each track</span></div> ')
    assert '<select id="each" aria-label="Minutes of each track"></select>' in row  # its options come from the limits
    inputs = page[page.index("function inputs()"):page.index("function dialWords()")]
    assert "over.limits.each.map(" in inputs and '$("each").value = d.minutes_each;' in inputs
    assert '$("each").onchange = () => change({ minutes_each: Number($("each").value) });' in page  # by itself
    propose = page[page.index("async function propose()"):page.index("// --- loading")]
    sent = propose[propose.index('send("PUT"'):propose.index('send("POST"')]
    for field in ('name: $("name").value', 'minutes: Number($("minutes").value)', 'dial: Number($("dial").value)',
                  'minutes_each: Number($("each").value)'):
        assert field in sent, field
    assert ('$("proposeNote").textContent = d.rows.length\n'
            '    ? "The set below stays as it is until you propose again. Locked tracks stay where they are; the others '
            'change. Tracks you removed stay out." : "";') in inputs


def test_the_api_says_none_of_the_engines_words(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    v = _proposed(client, ctx, crowd="twopeaks", must=["3"])
    text = json.dumps(client.get(f"/api/sets/{v['id']}").json()) + json.dumps(client.get("/api/sets").json())
    text += json.dumps(client.get(f"/api/sets/{v['id']}/places/1/choices",
                                  params={"entry": v["rows"][1]["id"]}).json())
    for word in FORBIDDEN:
        assert not re.search(rf"\b{word}\b", text, re.I), word
    assert os.path.isdir(st.support_dir(tmp_path / "home") / "sets")


def test_the_must_play_search_puts_usable_tracks_first_before_it_cuts(tmp_path, lib):
    db = build_db(tmp_path / "rb3", xml=True)
    c = sqlite3.connect(db)
    for i in range(1, 31):  # thirty Rekordbox has not analysed, read before the one that can be played
        path = lib / "House" / f"Zed - Raw {i}.mp3"
        make_file(path, f"raw {i}".encode())
        add_play_track(db, str(i), str(path), title=f"Raw {i}", artist="Zed", genre="House", bpm=0, key=None,
                       length=200, conn=c)
    path = lib / "House" / "Zed - Ready.mp3"
    make_file(path, b"ready")
    add_play_track(db, "99", str(path), title="Ready", artist="Zed", genre="House", bpm=124, key="Am",
                   length=200, conn=c)
    c.commit()
    c.close()
    client, _ = _client(tmp_path / "home", lib, db)
    found = client.get("/api/sets/search", params={"q": "zed"}).json()["results"]
    assert len(found) == 25 and found[0]["id"] == "99" and found[0]["problem"] is None


def test_undo_is_offered_on_the_sets_page_only_for_the_newest_run(tmp_path, lib, live):
    client, ctx = _client(tmp_path / "home", lib, live)
    first = _proposed(client, ctx, name="First")
    _job(client, ctx, client.post(f"/api/sets/{first['id']}/write"))
    assert client.get(f"/api/sets/{first['id']}").json()["written_state"]["undo_here"]
    # Run ids sort by their second, then by a random tail: write the second set in a later second.
    first_id = client.get(f"/api/sets/{first['id']}").json()["written_state"]["run_id"]
    while time.strftime("%Y%m%d-%H%M%S") <= first_id[:15]:
        time.sleep(0.05)
    second = _proposed(client, ctx, name="Second")
    _job(client, ctx, client.post(f"/api/sets/{second['id']}/write"))
    ws = client.get(f"/api/sets/{first['id']}").json()["written_state"]
    assert not ws["undo_here"] and "Runs page" in ws["undo_words"]
    assert client.get(f"/api/sets/{second['id']}").json()["written_state"]["undo_here"]


def test_the_old_pages_refuse_under_any_spelling(tmp_path, lib, live):
    client, _ = _client(tmp_path / "home", lib, live)
    for path in ("/setplan.html", "/SETPLAN.html", "/SetPlan.html", "/setplan.html/", "/Pulse.html", "/pulse.html/",
                 "/PULSE.HTML"):
        r = client.get(path)
        assert r.status_code == 410 and "This page has closed" in r.text, path
    assert client.get("/sets.html").status_code == 200 and client.get("/History.html").status_code == 200
    assert client.get("/Pulse.html", headers={"Host": "evil.example"}).status_code == 403
