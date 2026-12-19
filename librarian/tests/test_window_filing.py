"""Filing new music through the window's routes (rulings N6, N7, G5, G7, G10, G11, G12):
a whole filing run and its undo with Rekordbox's guard passing, with it refusing, and
with no Rekordbox library at all. Made-up files and a Rekordbox test database only."""

from __future__ import annotations

from pathlib import Path

from rb_testdb import _remove_scratch_folders, fake_probes, make_file  # noqa: F401  (autouse fixture)
from test_window_newmusic import PL_HOUSE, _rows, _scan, home, lib, live, mp3  # noqa: F401  (fixtures)
from test_window_routes import _client, _wait

from librarian import rb_db
from librarian.window.filing import NO_REKORDBOX
from librarian.window.routes import PLUG_IN


def _db_rows(live: Path) -> dict:
    with rb_db.snapshot(live) as snap:
        return {cid: (fp, g) for cid, fp, g in snap.query(
            "SELECT c.ID, c.FolderPath, g.Name FROM djmdContent c LEFT JOIN djmdGenre g ON g.ID = c.GenreID")}


def _entries(live: Path) -> list:
    with rb_db.snapshot(live) as snap:
        return [r[0] for r in snap.query("SELECT ContentID FROM djmdSongPlaylist WHERE PlaylistID = ? "
                                         "ORDER BY TrackNo", (PL_HOUSE,))]


def _ready_to_file(tmp_path, home, lib, live, **kw):
    mp3(home / "Downloads" / "new.mp3", 200, artist="Ana Sol", title="Brand New", genre="House")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home, **kw)
    _scan(client)
    return client, ctx, client.post("/api/newmusic/preview").json()


def _file(client, preview_id) -> dict:
    j = client.post("/api/newmusic/apply", json={"preview_id": preview_id})
    assert j.status_code == 200, j.text
    j = _wait(client, j.json()["id"])
    assert j["state"] == "done", j
    return j["result"]


def _idle(client) -> None:
    cur = client.get("/api/jobs/current").json()["job"]
    if cur:
        _wait(client, cur["id"])


def test_a_whole_filing_run_and_its_undo_with_rekordbox(tmp_path, home, lib, live):
    mp3(home / "Downloads" / "Short Sting.mp3", 30)
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    harbour_src = home / "Downloads" / "Old" / "Deeper" / "Rio Lane - Harbour.mp3"
    new_src = home / "Downloads" / "new.mp3"
    assert p["count"] == 2 and p["apply"]["enabled"]
    r = _file(client, p["id"])
    run_id = r["run_id"]
    new_dest, harbour_dest = lib / "House" / "Ana Sol - Brand New.mp3", lib / "House" / "Rio Lane - Harbour.mp3"
    # N7: how many, where, the originals, Rekordbox, what was left alone, Undo
    assert r["ok"] and r["headline"] == "Filed 2 tracks: 2 into House." and r["undo"]
    assert r["originals"][0].startswith(f"The originals are in the holding folder (~/Music/Librarian holding/{run_id})")
    assert r["rekordbox"] == ("Rekordbox was updated: 1 track already in your Collection followed its file; 1 new "
                              "track was added to your Collection, with its genre and at the end of its genre "
                              "playlist.")
    assert r["left_alone"] == [{"name": "Short Sting.mp3", "why": "Shorter than 90 seconds: left alone."}]
    # the files: copies in the library, originals in the holding folder, nothing deleted
    hold = ctx.settings.holding / run_id
    assert new_dest.exists() and harbour_dest.exists() and not new_src.exists() and not harbour_src.exists()
    assert (hold / "new.mp3").read_bytes() == new_dest.read_bytes()
    assert (hold / "Rio Lane - Harbour.mp3").read_bytes() == harbour_dest.read_bytes()
    # Rekordbox: the known track's row followed its file; the new one has a row, its genre, a playlist place
    rows = _db_rows(live)
    assert rows["2"][0] == str(harbour_dest)
    created = next(cid for cid, (fp, _g) in rows.items() if fp == str(new_dest))
    assert rows[created][1] == "House" and _entries(live) == ["1", created]
    # the result is kept for a reopened page, and the scan was read again
    state = client.get("/api/newmusic").json()
    assert state["result"]["run_id"] == run_id
    names = {x["name"] for g in state["scan"]["groups"] for x in g["rows"]}
    assert "new.mp3" not in names and "Rio Lane - Harbour.mp3" not in names
    # Runs describes it in plain words
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["run_id"] == run_id and "Filed 2 new tracks into the library" in runs[0]["what"]
    assert runs[0]["rekordbox"] == "Rekordbox was updated." and runs[0]["undoable"]
    # Undo from the Runs page (the result panel uses the same route)
    u = client.post("/api/window/undo", json={"run_id": run_id})
    assert u.status_code == 200, u.text
    u = u.json()
    assert u["message"] == u["headline"] == ("Undone: 2 filed tracks taken back out of your library (their "
                                             "originals are back where they were); Rekordbox was put back too.")
    assert u["tone"] == "ok" and u["notes"] == [
        "The track this filing added to your Rekordbox Collection stays there, pointing at its original again; "
        "remove it inside Rekordbox if you want."]
    assert sorted(x["where"] for x in u["files"]) == [
        "back in ~/Downloads/Old/Deeper; its library copy is in the run's undone folder",
        "back in ~/Downloads; its library copy is in the run's undone folder"]
    assert new_src.exists() and harbour_src.exists() and not new_dest.exists() and not harbour_dest.exists()
    undone = ctx.runs_dir() / run_id / "undone" / "House"
    assert (undone / "Ana Sol - Brand New.mp3").exists() and (undone / "Rio Lane - Harbour.mp3").exists()
    rows = _db_rows(live)
    assert rows["2"][0] == str(harbour_src) and rows[created][0] == str(new_src)  # created row pointed back
    assert _entries(live) == ["1"]
    _idle(client)
    state = client.get("/api/newmusic").json()
    assert state["result"] is None
    names = {x["name"] for g in state["scan"]["groups"] for x in g["rows"]}
    assert {"new.mp3", "Rio Lane - Harbour.mp3"} <= names  # waiting again
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["status"] == "undone" and runs[0]["rekordbox"] == "Rekordbox was put back too."
    assert runs[0]["what"] == "Filed 2 new tracks into the library (the originals went to the holding folder)."
    assert runs[0]["status_words"] == ("Undone: 2 filed tracks taken back out of your library (their originals "
                                       "are back where they were).")


def test_filing_is_refused_while_the_guard_refuses_and_nothing_changes(tmp_path, home, lib, live):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live, probes=fake_probes(processes=["rekordbox"]))
    a = p["apply"]
    assert not a["enabled"] and a["guard"]["found"] and not a["guard"]["ok"]
    assert any("Quit Rekordbox" in x for x in a["guard"]["reasons"])
    g = client.get("/api/rekordbox/guard").json()  # the "Check again" button
    assert not g["ok"] and any("Quit Rekordbox" in x for x in g["reasons"])
    r = _file(client, p["id"])  # the server checks again under the lock, whatever the page showed
    assert not r["ok"] and r["message"] == "Nothing was filed: Rekordbox must be closed first."
    assert not r.get("run_id") and (home / "Downloads" / "new.mp3").exists()
    assert not (lib / "House" / "Ana Sol - Brand New.mp3").exists()
    assert client.get("/api/window/runs").json()["runs"] == []


def test_filing_with_no_rekordbox_library(tmp_path, home, lib):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, None)
    assert p["apply"]["enabled"] and p["apply"]["guard"] == {"found": False, "ok": True, "reasons": [NO_REKORDBOX]}
    r = _file(client, p["id"])
    assert r["ok"] and r["filed"] == 1 and r["rekordbox"] == NO_REKORDBOX
    assert (lib / "House" / "Ana Sol - Brand New.mp3").exists()
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["rekordbox"] is None and "Filed 1 new track into the library" in runs[0]["what"]
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"].startswith("Undone: 1 filed track taken back out") and "Rekordbox" not in u["message"]
    assert (home / "Downloads" / "new.mp3").exists() and not (lib / "House" / "Ana Sol - Brand New.mp3").exists()
    _idle(client)


def test_apply_checks_the_preview_again_and_says_what_was_left_out(tmp_path, home, lib, live):
    mp3(home / "Downloads" / "second.mp3", 210, artist="Ana Sol", title="Second One", genre="House")
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    assert p["count"] == 3
    (home / "Downloads" / "second.mp3").rename(home / "moved away.mp3")
    make_file(lib / "House" / "Ana Sol - Brand New.mp3", b"a file that appeared meanwhile")
    r = _file(client, p["id"])
    assert r["ok"] and r["filed"] == 1  # only Harbour
    why = {x["name"]: x["why"] for x in r["left_alone"]}
    assert "no longer where it was" in why["second.mp3"] and "is now in House" in why["new.mp3"]
    assert (lib / "House" / "Ana Sol - Brand New.mp3").read_bytes() == b"a file that appeared meanwhile"
    _idle(client)


def test_apply_refuses_a_stale_preview_and_a_library_that_is_away(tmp_path, home, lib, live):
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = client.post("/api/newmusic/apply", json={"preview_id": "not-this-one"})
    assert r.status_code == 409 and "Build the preview again" in r.json()["detail"]
    lib.rename(lib.with_name("Library-away"))
    r = client.post("/api/newmusic/apply", json={"preview_id": p["id"]})
    assert r.status_code == 409 and r.json()["detail"] == PLUG_IN  # G12
    lib.with_name("Library-away").rename(lib)
    assert (home / "Downloads" / "new.mp3").exists()


def test_the_page_offers_apply_check_again_and_undo():
    page = (Path(__file__).parents[1] / "src" / "librarian" / "web" / "newmusic.html").read_text()
    for words in ("/api/newmusic/apply", "Check again", "/api/rekordbox/guard", "Undo this filing",
                  "/api/window/undo", "cannot be stopped once it has started changing things", "never deleted"):
        assert words in page, words
    assert "https://" not in page and "quarantine" not in page.lower()


def test_a_writer_refusal_in_the_rehearsal_files_nothing_and_says_what_to_do(tmp_path, home, lib, live):
    from rb_testdb import ins
    import sqlite3

    c = sqlite3.connect(live)
    ins(c, "djmdGenre", ID="99", Name="House", UUID="u-g99", rb_local_usn=9)  # a second genre named exactly House
    c.commit()
    c.close()
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = _file(client, p["id"])
    assert not r["ok"] and r["message"].startswith("Nothing was filed and nothing was changed: Rekordbox has 2 "
                                                   "genres named exactly 'House'. Rename or merge one")
    assert (home / "Downloads" / "new.mp3").exists() and not (lib / "House" / "Ana Sol - Brand New.mp3").exists()
    assert client.get("/api/window/runs").json()["runs"] == []
    assert client.get("/api/newmusic").json()["preview"]["id"] == p["id"]  # he can fix it and file again


def test_an_undo_after_he_emptied_the_holding_folder_keeps_the_filed_tracks_and_says_so(tmp_path, home, lib, live):
    """The originals are gone (he emptied the holding folder, as the result allows), so the
    library copies stay, their rows keep their genre and playlist place, and the words say
    so: not 'the originals are back', not 'everything was put back'."""
    import shutil

    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = _file(client, p["id"])
    run_id = r["run_id"]
    new_dest = lib / "House" / "Ana Sol - Brand New.mp3"
    created = next(cid for cid, (fp, _g) in _db_rows(live).items() if fp == str(new_dest))
    shutil.rmtree(ctx.settings.holding / run_id)
    u = client.post("/api/window/undo", json={"run_id": run_id})
    assert u.status_code == 200, u.text
    u = u.json()
    assert "taken back out" not in u["message"] and "back where" not in u["message"], u["message"]
    assert u["message"] == "Undone, but none of the 2 filed tracks could be put back (see below).", u["message"]
    assert "pointing at" not in " ".join([u["message"], *u["notes"]]), u
    assert new_dest.exists() and (lib / "House" / "Rio Lane - Harbour.mp3").exists()
    rows = _db_rows(live)
    assert rows[created] == (str(new_dest), "House") and created in _entries(live)  # genre and place kept
    _idle(client)
    run = client.get("/api/window/runs").json()["runs"][0]
    assert "Everything it moved was put back" not in run["status_words"], run
    assert "stayed where" not in run["status_words"] and "the rest" not in run["status_words"], run
    assert run["status_words"] == u["message"] and len(run["undo_lines"]) == 2, run


def test_a_run_that_stops_partway_is_told_in_plain_words(tmp_path):
    from librarian.window.filing import plain_cause

    lib = tmp_path / "SSD" / "Music"
    assert plain_cause(PermissionError(13, "Permission denied", str(tmp_path / ".librarian-runs")), lib) == (
        "The drive that holds your library was disconnected.")
    lib.mkdir(parents=True)
    said = plain_cause(PermissionError(13, "Permission denied", str(tmp_path / "Librarian holding")), lib)
    assert said == "The librarian was not allowed to write in Librarian holding." and "Errno" not in said
    said = plain_cause(FileNotFoundError(2, "No such file or directory", str(tmp_path / "Ana - One.mp3")), lib)
    assert said == "Ana - One.mp3 was no longer where it was."


def test_a_dead_rekordbox_track_at_one_destination_leaves_only_that_file_out(tmp_path, home, lib, live):
    """He downloads again a track he lost: Rekordbox still has a track at the place it would
    be filed, with no file. That file is left out with what to do; the rest is filed."""
    from rb_testdb import add_track

    dead = lib / "House" / "Ana Sol - Brand New.mp3"
    add_track(live, "77", str(dead))
    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = _file(client, p["id"])
    assert r["ok"] and r["filed"] == 1, r
    why = {x["name"]: x["why"] for x in r["left_alone"]}
    assert "Relocate" in why["new.mp3"], why
    assert not dead.exists() and (home / "Downloads" / "new.mp3").exists()
    assert (lib / "House" / "Rio Lane - Harbour.mp3").exists()
    _idle(client)
