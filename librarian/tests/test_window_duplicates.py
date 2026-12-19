"""Duplicates up to the preview (D1 to D3, G10, G12, G13).

Every file is made up: tiny MP3s with real tags and a real length in a temp
library, and a Rekordbox test database from the schema fixture."""

from __future__ import annotations

import sqlite3
import time
import unicodedata
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, add_entry, add_track, build_db, ins,
)
from test_window_newmusic import PL_AMA, PL_HIPHOP, PL_HOUSE, dj_library, mp3
from test_window_routes import _client, _wait

from librarian.dedup_v2 import DIFFERENT, FileInfo, pair_verdict
from librarian.window import duplicates as D
from librarian.window.libindex import LibraryIndex, LibTrack, file_info
from librarian.window.routes import PLUG_IN
from librarian.window.words import size_words

ND = "Kaya Bloom - Night Drive"


def add_cue(db: Path, cid: str, n: int = 1) -> None:
    c = sqlite3.connect(db)
    for i in range(n):
        ins(c, "djmdCue", ID=f"cue-{cid}-{i}", ContentID=cid, InMsec=1000 * i, Kind=1, UUID=f"u-q{cid}{i}",
            rb_local_usn=70)
    c.commit()
    c.close()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "Music" / "Library"
    # true copies: three of one recording
    mp3(root / "House" / f"{ND}.mp3", 240, artist="Kaya Bloom", title="Night Drive")
    mp3(root / "House" / f"{ND} (1).mp3", 240, artist="Kaya Bloom", title="Night Drive")
    mp3(root / "Amapiano" / f"{ND}.mp3", 240.3, artist="Kaya Bloom", title="Night Drive")
    # a doubtful pair: lengths 5 s apart
    mp3(root / "Amapiano" / "Tumi Vale - Sunday.mp3", 300, artist="Tumi Vale", title="Sunday")
    mp3(root / "House" / "Tumi Vale - Sunday.mp3", 305.5, artist="Tumi Vale", title="Sunday")
    # distinct versions that must never be grouped
    mp3(root / "Hip-Hop" / "June Arc - Low Tide (Intro Clean).mp3", 180, artist="June Arc",
        title="Low Tide (Intro Clean)")
    mp3(root / "Hip-Hop" / "June Arc - Low Tide (Intro Dirty).mp3", 180, artist="June Arc",
        title="Low Tide (Intro Dirty)")
    mp3(root / "House" / "Zed Ono - Glass (Kaya Remix).mp3", 200, artist="Zed Ono", title="Glass (Kaya Remix)")
    mp3(root / "House" / "Zed Ono - Glass (Tumi Remix).mp3", 200, artist="Zed Ono", title="Glass (Tumi Remix)")
    # a file two Rekordbox entries point at
    mp3(root / "House" / "Rio Lane - Harbour.mp3", 210, artist="Rio Lane", title="Harbour")
    return root


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    dj_library(db)
    add_track(db, "1", str(lib / "House" / f"{ND}.mp3"), rating=3, plays=4)
    add_entry(db, PL_HOUSE, "1", 1)
    add_track(db, "2", str(lib / "House" / f"{ND} (1).mp3"), rating=1, plays=9)
    add_cue(db, "2", 3)
    add_entry(db, PL_HOUSE, "2", 2)
    add_entry(db, PL_HIPHOP, "2", 1)
    add_track(db, "3", str(lib / "Amapiano" / "Tumi Vale - Sunday.mp3"), rating=2)
    add_entry(db, PL_AMA, "3", 1)
    add_track(db, "4", str(lib / "House" / "Rio Lane - Harbour.mp3"), plays=2)
    # the same file again, spelled in another Unicode form and case
    add_track(db, "5", unicodedata.normalize("NFD", str(lib / "house" / "rio lane - harbour.mp3")), plays=7)
    return db


def _scan(client) -> dict:
    j = _wait(client, client.post("/api/duplicates/scan").json()["id"])
    assert j["state"] == "done", j
    return client.get("/api/duplicates").json()["scan"]


def _by_name(scan: dict) -> dict:
    return {(f["folder"], f["name"]): f for f in scan["files"].values()}


# --- D1: the scan's three groups ---------------------------------------------------------------
def test_scan_finds_true_copies_a_doubtful_pair_and_two_entries_one_file(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    files = _by_name(scan)
    assert scan["counts"] == {"groups": 1, "copies": 2, "pairs": 1, "twins": 1, "ticked": 2,
                              "freed": scan["counts"]["freed"], "compared": 9, "cloud": 0, "held": 0}
    # true copies: the copy with cues stays (D2), the other two are pre-ticked
    g = scan["groups"][0]
    keep = scan["files"][g["keep"]]
    assert (keep["folder"], keep["name"]) == ("House", f"{ND} (1).mp3")
    assert keep["cues"] == 3 and keep["playlists"] == 2 and keep["plays"] == 9 and keep["rating"] == 1
    assert keep["in_collection"] is True and keep["tagged"] is True and keep["format"] == "MP3"
    assert g["files"][0] == g["keep"] and sorted(g["ticked"]) == sorted(g["files"][1:])
    assert g["suggested"] == g["keep"]
    assert g["reason"] == "The same recording: same artist, title and version, and the lengths match."
    other = files[("Amapiano", f"{ND}.mp3")]
    assert other["in_collection"] is False and other["cues"] == 0 and other["playlists"] == 0
    assert scan["counts"]["freed"] == sum(scan["files"][f]["size"] for f in g["ticked"]) > 0
    # the doubtful pair: un-ticked, with a plain reason
    p = scan["pairs"][0]
    assert p["ticked"] is None and p["reason"] == "Tumi Vale - Sunday.mp3 (in House) is 5.5 seconds longer"
    assert {scan["files"][p["a"]]["folder"], scan["files"][p["b"]]["folder"]} == {"Amapiano", "House"}
    # versions are never grouped
    names = {scan["files"][f]["name"] for g in scan["groups"] for f in g["files"]}
    names |= {scan["files"][x]["name"] for p in scan["pairs"] for x in (p["a"], p["b"])}
    assert not any("Low Tide" in n or "Glass" in n for n in names)
    # two Rekordbox entries, one file
    t = scan["twins"][0]
    assert t["name"] == "Rio Lane - Harbour.mp3" and t["folder"] == "House" and t["in_library"]
    assert [e["id"] for e in t["entries"]] == ["4", "5"] and [e["plays"] for e in t["entries"]] == [2, 7]
    assert scan["apply"] == {"enabled": False, "message": D.APPLY_LATER}


def test_the_versions_in_the_fixture_are_different_by_the_rules(lib):
    def info(p):
        return file_info(p, {"artist": p.stem.split(" - ")[0], "title": p.stem.split(" - ")[1], "length_s": 180.0})
    a, b = lib / "Hip-Hop" / "June Arc - Low Tide (Intro Clean).mp3", lib / "Hip-Hop" / "June Arc - Low Tide (Intro Dirty).mp3"
    assert pair_verdict(info(a), info(b))[0] == DIFFERENT
    a, b = lib / "House" / "Zed Ono - Glass (Kaya Remix).mp3", lib / "House" / "Zed Ono - Glass (Tumi Remix).mp3"
    assert pair_verdict(info(a), info(b))[0] == DIFFERENT


def test_without_rekordbox_the_old_order_holds_and_facts_are_unknown(tmp_path, home, lib):
    client, _ = _client(tmp_path, library=lib, live=None, home=home)
    scan = _scan(client)
    g = scan["groups"][0]
    keep = scan["files"][g["keep"]]
    # today's order: rating 0 for all, same quality, so the original name and then the path
    assert (keep["folder"], keep["name"]) == ("Amapiano", f"{ND}.mp3")
    assert keep["in_collection"] is None and keep["cues"] is None and keep["rating"] is None
    assert scan["twins"] == [] and scan["facts_known"] is False


# --- the routes ------------------------------------------------------------------------------------
def test_untick_and_tick_a_copy(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    g = scan["groups"][0]
    drop = g["ticked"][0]
    r = client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": drop, "ticked": False})
    assert r.status_code == 200 and drop not in r.json()["group"]["ticked"] and r.json()["counts"]["ticked"] == 1
    r = client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": drop, "ticked": True})
    assert drop in r.json()["group"]["ticked"] and r.json()["counts"]["ticked"] == 2
    r = client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": g["keep"], "ticked": True})
    assert r.status_code == 409 and "copy that stays" in r.json()["detail"]
    r = client.post("/api/duplicates/groups/nope/tick", json={"file_id": drop, "ticked": True})
    assert r.status_code == 409 and "Press Scan" in r.json()["detail"]


def test_choose_another_copy_to_stay_and_the_refused_change(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    files = _by_name(scan)
    g = scan["groups"][0]
    original = files[("House", f"{ND}.mp3")]["id"]
    outside = files[("Amapiano", f"{ND}.mp3")]["id"]
    old = g["keep"]
    # refused: the copy that stays would be one the Collection does not know
    r = client.post(f"/api/duplicates/groups/{g['id']}/keep", json={"file_id": outside})
    assert r.status_code == 409
    assert r.json()["detail"] == (f"{ND}.mp3 (in Amapiano) is not in your Rekordbox Collection and {ND} (1).mp3 is, so "
                                  f"{ND} (1).mp3 cannot be set aside in favour of it. Keep a copy your Collection "
                                  "knows as the copy that stays.")
    assert client.get("/api/duplicates").json()["scan"]["groups"][0]["keep"] == old  # nothing changed
    # allowed: another copy the Collection knows
    r = client.post(f"/api/duplicates/groups/{g['id']}/keep", json={"file_id": original})
    assert r.status_code == 200
    ng = r.json()["group"]
    assert ng["keep"] == original and ng["files"][0] == original and ng["suggested"] == old
    # D2b: the old copy's three cues are not on the one that stays now, so it is not ticked
    assert ng["ticked"] == [outside] and r.json()["counts"]["held"] == 1
    # and back
    ng = client.post(f"/api/duplicates/groups/{g['id']}/keep", json={"file_id": old}).json()["group"]
    assert ng["keep"] == old and sorted(ng["ticked"]) == sorted([original, outside])


def test_tick_one_of_a_doubtful_pair(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    p = scan["pairs"][0]
    known = next(x for x in (p["a"], p["b"]) if scan["files"][x]["in_collection"])
    unknown = p["b"] if known == p["a"] else p["a"]
    r = client.post(f"/api/duplicates/pairs/{p['id']}/tick", json={"file_id": known, "ticked": True})
    assert r.status_code == 409 and "is in your Rekordbox Collection and" in r.json()["detail"]
    assert r.json()["detail"] == (
        "Tumi Vale - Sunday.mp3 (in Amapiano) is in your Rekordbox Collection and Tumi Vale - Sunday.mp3 (in House) "
        "is not, so Tumi Vale - Sunday.mp3 (in Amapiano) cannot be set aside in favour of it. Keep Tumi Vale - "
        "Sunday.mp3 (in Amapiano) as the copy that stays, or add Tumi Vale - Sunday.mp3 (in House) to Rekordbox first.")
    r = client.post(f"/api/duplicates/pairs/{p['id']}/tick", json={"file_id": unknown, "ticked": True})
    assert r.status_code == 200 and r.json()["pair"]["ticked"] == unknown and r.json()["counts"]["ticked"] == 3
    r = client.post(f"/api/duplicates/pairs/{p['id']}/tick", json={"file_id": unknown, "ticked": False})
    assert r.json()["pair"]["ticked"] is None and r.json()["counts"]["ticked"] == 2
    r = client.post(f"/api/duplicates/pairs/{p['id']}/tick", json={"file_id": "f999", "ticked": True})
    assert r.status_code == 409


def test_preview_lines_total_and_apply_waits(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    p = scan["pairs"][0]
    unknown = next(x for x in (p["a"], p["b"]) if not scan["files"][x]["in_collection"])
    client.post(f"/api/duplicates/pairs/{p['id']}/tick", json={"file_id": unknown, "ticked": True})
    v = client.post("/api/duplicates/preview").json()
    assert v["count"] == 3 and v["problems"] == []
    lines = {(i["file"]["folder"], i["file"]["name"]): (i["keep"]["name"], i["rekordbox"]) for i in v["items"]}
    assert lines == {
        ("House", f"{ND}.mp3"): (f"{ND} (1).mp3", D.LINE_BOTH),
        ("Amapiano", f"{ND}.mp3"): (f"{ND} (1).mp3", D.LINE_NOT_IN),
        ("House", "Tumi Vale - Sunday.mp3"): ("Tumi Vale - Sunday.mp3", D.LINE_NOT_IN),
    }
    sizes = {f["id"]: f["size"] for f in scan["files"].values()}
    assert v["size"] == sum(i["size"] for i in v["items"]) == sum(sizes[i["file"]["id"]] for i in v["items"])
    assert v["message"] == (f"3 files would be set aside (never deleted), {size_words(v['size'])} in all. The space "
                            "is freed when you empty the set-aside folder.")
    assert v["apply"]["enabled"] and v["apply"]["guard"]["ok"] and v["apply"]["message"].startswith("Rekordbox is closed")
    assert client.get("/api/duplicates").json()["preview"]["id"] == v["id"]
    items = ctx.duplicates_preview["items"]
    assert {i.rb_track_id for i in items} == {"1", None} and {i.rb_keep_id for i in items} == {"2", "3"}
    # a change drops the preview
    g = scan["groups"][0]
    client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": g["ticked"][0], "ticked": False})
    assert client.get("/api/duplicates").json()["preview"] is None


def test_preview_leaves_out_a_file_that_has_gone(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    (lib / "Amapiano" / f"{ND}.mp3").unlink()
    v = client.post("/api/duplicates/preview").json()
    assert v["count"] == 1 and v["problems"] == [
        f"{ND}.mp3 is no longer there, so {ND}.mp3 was left out. Press Scan to look again."]


def test_nothing_ticked_says_so(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    g = scan["groups"][0]
    for f in g["ticked"]:
        client.post(f"/api/duplicates/groups/{g['id']}/tick", json={"file_id": f, "ticked": False})
    v = client.post("/api/duplicates/preview").json()
    assert v["count"] == 0 and v["message"].startswith("Nothing is ticked.")


def test_no_scan_yet_says_so(tmp_path, home, lib):
    client, _ = _client(tmp_path, library=lib, home=home)
    r = client.post("/api/duplicates/preview")
    assert r.status_code == 409 and "Press Scan" in r.json()["detail"]


# --- contradictory ticks (unit) ---------------------------------------------------------------------
def _file(fid, name, rb=None):
    p = Path(f"/lib/{name}.mp3")
    return D.DupFile(fid, p, "", FileInfo(path=p, artist="A", title=name), {"size": 10}, rb, True)


def test_a_copy_that_stays_cannot_be_set_aside_too():
    rb = {"id": "9", "cues": 0, "playlists": 0, "plays": 0, "rating": 0}
    files = {f: _file(f, f, rb) for f in ("k", "d", "x")}
    scan = D.DupScan("s", Path("/lib"), files, [D.CopyGroup("g1", ["k", "d"], "k", "k", {"d"})],
                     [D.Pair("p1", "k", "x", "Length differs")], [], True)
    with pytest.raises(D.DupError, match="k.mp3 is the copy that stays for d.mp3"):
        D.tick_pair(scan, "p1", "k", True)
    assert scan.pairs[0].ticked is None
    D.tick_pair(scan, "p1", "x", True)  # x set aside in favour of k: fine
    assert scan.aside() == {"d": "k", "x": "k"}
    scan.groups.append(D.CopyGroup("g2", ["x", "y"], "x", "x", set()))
    files["y"] = _file("y", "y", rb)
    with pytest.raises(D.DupError, match="x.mp3 is the copy that stays for y.mp3"):
        D.tick_copy(scan, "g2", "y", True)


# --- G12: the library away ------------------------------------------------------------------------
def test_library_away_refuses_everything_and_hides_the_scan(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    client.post("/api/duplicates/preview")
    lib.rename(lib.with_name("Library-away"))
    d = client.get("/api/duplicates").json()
    assert d["state"] == "away" and d["message"] == PLUG_IN and d["scan"] is None and d["preview"] is None
    g, p = scan["groups"][0], scan["pairs"][0]
    for path, body in (("/api/duplicates/scan", None), ("/api/duplicates/preview", None),
                       (f"/api/duplicates/groups/{g['id']}/tick", {"file_id": g["ticked"][0], "ticked": False}),
                       (f"/api/duplicates/groups/{g['id']}/keep", {"file_id": g["files"][1]}),
                       (f"/api/duplicates/pairs/{p['id']}/tick", {"file_id": p["a"], "ticked": True})):
        r = client.post(path, json=body) if body else client.post(path)
        assert r.status_code == 409 and r.json()["detail"] == PLUG_IN, path
    assert not lib.exists()
    lib.with_name("Library-away").rename(lib)
    d = client.get("/api/duplicates").json()
    assert d["scan"]["groups"][0]["ticked"] == g["ticked"] and d["preview"] is not None


# --- the scan job: progress and cancel -------------------------------------------------------------
def test_scan_job_progress_and_cancel(tmp_path, home, lib, live):
    for i in range(30):
        mp3(lib / "Garage" / f"Ana Sol - Song {i:02}.mp3", 100 + i, artist="Ana Sol", title=f"Song {i}")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    slow = ctx.cache().reader
    ctx.cache().reader = lambda p: (time.sleep(0.03), slow(p))[1]
    j = client.post("/api/duplicates/scan").json()
    assert j["kind"] == "scan-duplicates" and j["title"] == "Look for duplicates"
    for _ in range(200):
        cur = client.get("/api/jobs/current").json()["job"]
        if cur["progress"]["total"]:
            break
        time.sleep(0.02)
    assert cur["id"] == j["id"] and cur["progress"]["label"].startswith("Reading your library")
    assert client.post(f"/api/jobs/{j['id']}/cancel").status_code == 200
    j = _wait(client, j["id"])
    assert j["state"] == "cancelled" and client.get("/api/duplicates").json()["scan"] is None


def test_scan_again_builds_a_new_result(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    first = _scan(client)
    time.sleep(0.01)
    mp3(lib / "House" / "Tumi Vale - Sunday (2).mp3", 300.5, artist="Tumi Vale", title="Sunday")
    second = _scan(client)
    assert second["id"] != first["id"] and second["finished"] > first["finished"]
    assert second["counts"]["groups"] == 2


# --- G13 and speed ---------------------------------------------------------------------------------
def _synthetic(n_songs: int, copies: int) -> LibraryIndex:
    tracks = []
    for s in range(n_songs):
        for c in range(copies):
            p = Path(f"/lib/G{s % 7}/Artist {s % 97} - Song {s}{' (1)' if c else ''}{'' if c < 2 else c}.mp3")
            meta = {"artist": f"Artist {s % 97}", "title": f"Song {s}", "length_s": 200.0 + (c * 0.5 if s % 5 else c * 6),
                    "bitrate_kbps": 320, "size": 1000 + c}
            rb = {"in_collection": True, "id": str(len(tracks)), "cues": c % 2, "playlists": c, "rating": 0,
                  "plays": 1, "genre_playlists": []} if c != 1 else None
            tracks.append(LibTrack(p, file_info(p, meta), meta, cloud=(s % 50 == 0 and c == 0), rb=rb))
    return LibraryIndex(library=Path("/lib"), tracks=tracks, signature=(), facts_read_at=1.0, genre_folder="DJ Library")


def test_cloud_only_files_are_never_compared():
    idx = _synthetic(10, 2)
    scan = D.scan_duplicates(idx, None)
    assert scan.cloud == 1 and scan.compared == 18
    assert idx.tracks[0].path not in {f.path for f in scan.files.values()}


def test_a_scan_of_2000_records_takes_a_few_seconds():
    idx = _synthetic(667, 3)
    assert len(idx.tracks) == 2001
    t0 = time.perf_counter()
    scan = D.scan_duplicates(idx, None)
    took = time.perf_counter() - t0
    assert took < 5.0, took
    c = scan.counts()
    assert c["groups"] > 400 and c["pairs"] > 100 and len(scan.to_dict()["files"]) > 1000
    names = [(scan.files[g.keep].info.artist.casefold(), scan.files[g.keep].info.title.casefold()) for g in scan.groups]
    assert names == sorted(names, key=lambda n: (n[0], n[1]))  # artist and title order


# --- Home and the page -----------------------------------------------------------------------------
def test_home_card_navigation_and_page(tmp_path, home, lib, live):
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    card = client.get("/api/home").json()["duplicates"]
    assert card["ready"] and not card["scanned"] and "Press Scan" in card["message"]
    _scan(client)
    card = client.get("/api/home").json()["duplicates"]
    assert card["scanned"] and card["counts"]["groups"] == 1 and card["counts"]["pairs"] == 1
    assert card["counts"]["twins"] == 1 and card["message"].startswith("2 copies ticked to set aside (never deleted)")
    nav = client.get("/nav.js").text
    assert '["dupes", "/duplicates.html"' in nav
    page = client.get("/duplicates.html").text
    assert '<nav class="tabs" id="nav" data-active="dupes">' in page and "https://" not in page
    for words in ("/api/duplicates/apply", "True copies", "Check these",
                  "Two Rekordbox entries, one file", "/api/duplicates/preview", "set aside (never deleted)"):
        assert words in page, words
    assert "quarantine" not in page.lower()
    # a large result: 100 lines at a time, rows built only for an opened group, the preview paged too
    for paged in ("const PAGE = 100", "scan.groups.slice(0, shown.groups)", "scan.pairs.slice(0, shown.pairs)",
                  "p.items.slice(0, shown.preview)", 'open.has(g.id) ? groupBody(g) : ""'):
        assert paged in page, paged
    home_page = client.get("/home.html").text
    assert "dupCard(home.duplicates" in home_page and 'class="card soon" id="dupCard"' not in home_page
    assert "dedupe.html" not in nav and "dedupe.html" not in home_page and "dedupe.html" not in page


def test_reasons_are_plain_words():
    assert D._plain("possible duplicate: length differs by 5.5s") == "The lengths differ by 5.5 seconds"
    assert D._plain("possible duplicate: length differs by 7.0s") == "The lengths differ by 7 seconds"
    assert D._plain("possible duplicate: differs only by a credit/original-mix/year qualifier; audio vs video container") \
        == 'The titles differ only by a credit, "original mix" or a year; one of them is a video file'
    assert D._plain("possible duplicate: length unknown (unknown vs 200.0s)") == "A length could not be read"
    assert D._plain("possible duplicate: generic title and different file sizes; no artist and different filenames") \
        == "A very common title, and the file sizes differ; no artist tag, and the file names differ"


def test_one_size_format_and_seconds_words():
    from librarian.window.words import seconds_words, size_words

    assert [size_words(n) for n in (0, 900, 845_517, 8_600_000, 3 << 30)] == \
        ["0 bytes", "900 bytes", "826 KB", "8.2 MB", "3.0 GB"]
    assert size_words(1024 * 825 + 512) == "826 KB"  # halves round up, as the page's script does
    assert [seconds_words(x) for x in (7.0, 1.0, 5.5, -2.0)] == ["7 seconds", "1 second", "5.5 seconds", "2 seconds"]
    page = (Path(D.__file__).parent.parent / "web" / "duplicates.html").read_text()
    assert "toFixed(0)} KB" in page and "toFixed(1)} MB" in page  # the page writes sizes the same way
