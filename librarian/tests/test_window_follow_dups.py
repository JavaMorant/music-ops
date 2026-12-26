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

from librarian.window.clearing import cues_behind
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
    assert ("After you empty the set-aside folder, Rekordbox lists the spare entry as missing. In Rekordbox, choose "
            "File > Display All Missing Files. That window can list other tracks of yours too: select only rows with "
            "\"_quarantine\" in their location, then press Delete.") in r["notes"]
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
    assert u["notes"] == [
        "Rekordbox now lists the spare entry of the copy you removed from the set-aside folder as missing. In "
        "Rekordbox, choose File > Display All Missing Files. That window can list other tracks of yours too: select "
        "only rows with \"_quarantine\" in their location, then press Delete."]
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-3'") == [("1",)]


# --- L4a: nothing may change after the preview ------------------------------------------------------
def _tick_amapiano(client) -> dict:
    scan = _scan(client)
    ids, g = _ids(scan), scan["groups"][0]
    client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": ids["Amapiano"], "ticked": True})
    p = client.post("/api/duplicates/preview").json()
    assert {i["file"]["folder"]: i["warn"] for i in p["items"]} == {"Amapiano": cues_behind(1, "set-aside folder"),
                                                                     "Hip-Hop": None}
    return p


@pytest.mark.parametrize("session,why", [
    ("more",
     "Since the preview, its Rekordbox entry has 2 cues that the copy that stays does not have. Cues do not move: "
     "they would stay with this entry in the set-aside folder, so this copy was not set aside. Scan again to see it."),
    ("fewer",
     "Since the preview, no cue of its Rekordbox entry would stay behind any more, not 1 as the preview said, so this "
     "copy was not set aside. Scan again to see it."),
])
def test_l4a_a_copy_whose_cues_behind_changed_since_the_preview_is_not_set_aside(tmp_path, home, lib, live,
                                                                                  session, why):
    """L4a on Duplicates: the preview showed Amapiano's entry leaving 1 cue behind (he ticked
    it himself). A Rekordbox session adds a cue to it, or removes that one: at apply the copy
    is left out with a sentence; the copy whose line is unchanged is set aside, and the
    result says "as the preview said" only of cues it did leave."""
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    p = _tick_amapiano(client)
    if session == "more":  # a Rekordbox session: hot cue C at 90 s on Amapiano's entry
        _row(live, "djmdCue", ID="q2b", ContentID="2", InMsec=90000, Kind=3, Comment="", UUID="u2b")
    else:  # he deletes its hot cue B
        c = sqlite3.connect(live)
        c.execute("DELETE FROM djmdCue WHERE ID = 'q2'")
        c.commit()
        c.close()
    r = _apply(client, p["id"])
    assert r["ok"] and r["set_aside"] == 1 and [f["folder"] for f in r["files"]] == ["Hip-Hop"]
    assert {"name": SONG, "why": why} in r["left_alone"]
    assert (lib / "Amapiano" / SONG).exists() and "as the preview said" not in " ".join(r["notes"])


def test_l4a_a_copy_the_collection_knows_differently_since_the_preview_is_not_set_aside(tmp_path, home, lib, live):
    """The branch: Hip-Hop's entry was removed from the Collection after the preview, so the
    preview's Rekordbox line (its places move to the copy that stays) is no longer what
    would happen."""
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    p = client.post("/api/duplicates/preview").json()
    assert [i["file"]["folder"] for i in p["items"]] == ["Hip-Hop"]
    c = sqlite3.connect(live)
    for t in ("djmdSongPlaylist", "djmdSongMyTag", "djmdSongHistory"):
        c.execute(f"DELETE FROM {t} WHERE ContentID = '3'")
    c.execute("DELETE FROM djmdContent WHERE ID = '3'")
    c.commit()
    c.close()
    j = client.post("/api/duplicates/apply", json={"preview_id": p["id"]})
    from test_window_setaside import _wait_long

    r = _wait_long(client, j.json()["id"])["result"]
    assert not r["ok"] and (lib / "Hip-Hop" / SONG).exists()
    assert {"name": SONG, "why": ("Since the preview, Rekordbox's Collection changed for this copy or the copy that "
                                  "stays, so what the preview said about Rekordbox is no longer what would happen, "
                                  "and this copy was not set aside. Scan again to see it.")} in r["left_alone"]


def test_l4a_an_unchanged_line_is_set_aside_as_the_preview_said(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    r = _apply(client, _tick_amapiano(client)["id"])
    assert r["ok"] and r["set_aside"] == 2
    assert ("1 cue stayed with the spare entry in the set-aside folder, as the preview said: cues do not move."
            in r["notes"])


def test_a_preview_that_the_apply_found_stale_is_dropped_with_its_button(tmp_path, home, lib, live):
    """Window rulings, "A preview that an apply found stale is dropped", on Duplicates: the
    only ticked copy's line changed since the preview, so nothing was set aside; the page
    shows the result and the old preview goes with its button."""
    from test_window_setaside import _wait_long

    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    p = client.post("/api/duplicates/preview").json()
    c = sqlite3.connect(live)  # Hip-Hop's entry leaves the Collection after the preview
    for t in ("djmdSongPlaylist", "djmdSongMyTag", "djmdSongHistory"):
        c.execute(f"DELETE FROM {t} WHERE ContentID = '3'")
    c.execute("DELETE FROM djmdContent WHERE ID = '3'")
    c.commit()
    c.close()
    j = client.post("/api/duplicates/apply", json={"preview_id": p["id"]})
    r = _wait_long(client, j.json()["id"])["result"]
    assert not r["ok"] and r["stale"] == 1 and "run_id" not in r
    page = client.get("/api/duplicates").json()
    assert page["result"] == r and page["preview"] is None
    again = client.post("/api/duplicates/apply", json={"preview_id": p["id"]})
    assert again.status_code == 409 and "Build the preview again" in again.json()["detail"]
    html = client.get("/duplicates.html").text
    load = html[html.index("async function load()"):]
    assert "if (page.preview) showPreview(page.preview, false);\n  else { shownPreview = null; clearPreview(); }" in load
