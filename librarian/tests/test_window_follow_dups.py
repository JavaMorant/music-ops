"""Nothing he made in Rekordbox is left behind, on the Duplicates page (window rulings D2a,
D2b, D4, L1, L4, L5): more cues stay; a copy whose entry holds a cue the staying entry
lacks is not pre-ticked, also after he chooses another copy to stay, and the summary counts
it; setting aside moves My Tags and history beside playlist places, plays and rating; the
words say so; undo puts it back. Made-up files and a test database only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders, add_entry, add_track, build_db, ins  # noqa: F401  (autouse fixture)
from test_window_newmusic import PL_AMA, PL_HIPHOP, PL_HOUSE, dj_library, mp3
from test_window_routes import _client
from test_window_setaside import _apply, _idle, _q

from librarian.window.clearing import MISSING_TODO, cues_behind
from librarian.window.duplicates import LINE_BOTH

SONG = "Kaya Bloom - Night Drive.mp3"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "Music" / "Library"
    for g in ("House", "Amapiano", "Hip-Hop"):
        mp3(root / g / SONG, 240, artist="Kaya Bloom", title="Night Drive")
    return root


def _row(db, table, **vals):
    c = sqlite3.connect(db)
    ins(c, table, **vals)
    c.commit()
    c.close()


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    """House (entry 1): three hot cues A, rating 1, so it stays (D2a: more cues). Amapiano
    (entry 2): one hot cue B at 60 s that entry 1 lacks, rating 5. Hip-Hop (entry 3): no cue,
    a My Tag and a history entry, in Hip-Hop."""
    db = build_db(tmp_path / "rb", xml=True)
    dj_library(db)
    add_track(db, "1", str(lib / "House" / SONG), rating=1, plays=3)
    add_track(db, "2", str(lib / "Amapiano" / SONG), rating=5, plays=1)
    add_track(db, "3", str(lib / "Hip-Hop" / SONG), plays=2)
    add_entry(db, PL_HOUSE, "1", 1)
    add_entry(db, PL_AMA, "2", 1)
    add_entry(db, PL_HIPHOP, "3", 1)
    for i in range(3):
        _row(db, "djmdCue", ID=f"q1-{i}", ContentID="1", InMsec=1000 + i * 100, Kind=1, Comment="1.1Bars", UUID=f"u1{i}")
    _row(db, "djmdCue", ID="q2", ContentID="2", InMsec=60000, Kind=2, Comment="Drop", UUID="u2")
    _row(db, "djmdSongMyTag", ID="mt-3", MyTagID="900", ContentID="3", UUID="um3")
    _row(db, "djmdSongHistory", ID="h-3", HistoryID="800", ContentID="3", TrackNo=1, UUID="uh3")
    return db


def _scan(client) -> dict:
    from test_window_routes import _wait

    j = _wait(client, client.post("/api/duplicates/scan").json()["id"])
    assert j["state"] == "done", j
    return client.get("/api/duplicates").json()["scan"]


def _ids(scan) -> dict:
    return {f["folder"]: f["id"] for f in scan["files"].values()}


def test_more_cues_stay_and_a_copy_with_a_cue_the_staying_entry_lacks_is_not_pre_ticked(tmp_path, home, lib, live):
    client, _ctx = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    ids, g = _ids(scan), scan["groups"][0]
    assert g["keep"] == ids["House"]                      # D2a: three cues beat one, whatever the rating
    assert g["ticked"] == [ids["Hip-Hop"]]                # D2b: Amapiano's cue B would stay behind
    assert g["held"] == {ids["Amapiano"]: cues_behind(1, "set-aside folder")}
    assert g["held"][ids["Amapiano"]] == ("This copy's Rekordbox entry has 1 cue that the copy that stays does not "
                                          "have. Cues do not move: they would stay with this entry in the set-aside "
                                          "folder.")
    assert scan["counts"]["held"] == 1 and scan["counts"]["ticked"] == 1
    # he may tick it himself: the preview says what would stay behind
    r = client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": ids["Amapiano"], "ticked": True})
    assert r.status_code == 200 and r.json()["counts"]["held"] == 0
    p = client.post("/api/duplicates/preview").json()
    warns = {i["file"]["folder"]: i["warn"] for i in p["items"]}
    assert warns == {"Amapiano": cues_behind(1, "set-aside folder"), "Hip-Hop": None}
    assert {i["rekordbox"] for i in p["items"]} == {LINE_BOTH}
    assert LINE_BOTH == "Its playlist places, plays, rating, My Tags and history move to the copy that stays."


def test_choosing_another_copy_to_stay_pre_ticks_again_by_the_same_rule(tmp_path, home, lib, live):
    client, _ctx = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    ids, g = _ids(scan), scan["groups"][0]
    r = client.post(f"/api/duplicates/groups/{g['id']}/keep", json={"file_id": ids["Amapiano"]}).json()
    # House's three hot cues A are not on Amapiano's entry: House is not ticked; Hip-Hop is
    assert r["group"]["keep"] == ids["Amapiano"] and r["group"]["ticked"] == [ids["Hip-Hop"]]
    assert r["group"]["held"] == {ids["House"]: cues_behind(3, "set-aside folder")}
    assert r["counts"]["held"] == 1
    r = client.post(f"/api/duplicates/groups/{g['id']}/keep", json={"file_id": ids["House"]}).json()
    assert r["group"]["ticked"] == [ids["Hip-Hop"]] and r["counts"]["held"] == 1


def test_setting_aside_moves_my_tags_and_history_and_undo_puts_them_back(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    cues = _q(live, "SELECT * FROM djmdCue")
    p = client.post("/api/duplicates/preview").json()
    assert [i["file"]["folder"] for i in p["items"]] == ["Hip-Hop"]
    r = _apply(client, p["id"])
    assert r["ok"] and r["set_aside"] == 1
    assert {"name": SONG, "why": ("Not ticked, so it stays in Amapiano: its Rekordbox entry has 1 cue that the copy "
                                  "that stays does not have, and cues do not move.")} in r["left_alone"]
    assert r["rekordbox"] == ("Rekordbox was updated: its entry followed it into the set-aside folder, so nothing "
                              "points at a missing file; playlist places moved to the copy that stays: 1; plays and "
                              "ratings merged: 1; My Tags moved: 1; history entries moved: 1.")
    assert MISSING_TODO.format(folder="set-aside folder", entries="entry") in r["notes"]
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-3'") == [("1",)]
    assert _q(live, "SELECT ContentID FROM djmdSongHistory WHERE ID = 'h-3'") == [("1",)]
    assert _q(live, "SELECT * FROM djmdCue") == cues
    _idle(client)
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["rekordbox"] == ("Rekordbox was updated. Playlist places moved to the copy that stays: 1; plays and "
                                    "ratings merged: 1; My Tags moved: 1; history entries moved: 1.")
    assert r["undo_question"] == ("Undo this setting aside? Copies still in the set-aside folder go back where they "
                                  "were, with their playlist places, plays, ratings, My Tags and history in "
                                  "Rekordbox; copies that are no longer there stay as they are. Nothing is deleted.")
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"] == "Undone: 1 set-aside copy back where it was; Rekordbox was put back too."
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-3'") == [("3",)]
    assert _q(live, "SELECT ContentID FROM djmdSongHistory WHERE ID = 'h-3'") == [("3",)]
    assert (lib / "Hip-Hop" / SONG).exists()


def test_a_set_aside_copy_that_is_gone_keeps_its_my_tags_with_the_copy_that_stays(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    r = _apply(client, client.post("/api/duplicates/preview").json()["id"])
    aside = lib / "_quarantine"
    for f in aside.rglob("*.mp3"):
        f.unlink()  # he empties the set-aside folder (made-up files in a test folder)
    _idle(client)
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"] == "Undone, but the set-aside copy could not be put back (see below)."
    assert u["files"][0]["why"].endswith("In Rekordbox, its playlist places, plays, rating, My Tags and history stay "
                                         "with the copy that stays.")
    assert u["notes"] == ["Rekordbox now lists the spare entry of the copy you removed from the set-aside folder as "
                          "missing: in Rekordbox, choose File > Display All Missing Files, then Delete."]
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-3'") == [("1",)]
