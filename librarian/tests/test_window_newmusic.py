"""New music up to the preview (N1 to N5, G10, G12, G13), the library index and his genres.

Every file is made up: tiny MP3s (silent frames, real tags and a real length) in a
temp home folder, and a Rekordbox test database from the schema fixture."""

from __future__ import annotations

import builtins
import time
from pathlib import Path

import pytest
from mutagen.easyid3 import EasyID3
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, add_entry, add_track, build_db, fake_probes, ins, make_file, sql,
)
from test_window_routes import _client, _wait

from librarian.window import metacache, newmusic
from librarian.window import settings as st
from librarian.window.libindex import build_index, his_genres, stale
from librarian.window.metacache import MetaCache
from librarian.window.newmusic import (
    CLOUD, HAVE, NEW, NOT_FILED, POSSIBLE, SAMPLES, loop_like_name, propose_genre, rekordbox_line,
)
from librarian.window.routes import PLUG_IN, WindowContext

DJ_FOLDER, PL_HOUSE, PL_AMA, PL_HIPHOP, PL_UKG = "600", "601", "602", "603", "604"


def mp3(path: Path, seconds: float, **tags) -> Path:
    """A tiny MP3 (MPEG-2.5 Layer III, 8 kbps, 8 kHz: 72-byte frames of 72 ms) with real tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = bytes([0xFF, 0xE3, 0x18, 0xC4]) + bytes(68)
    path.write_bytes(frame * (int(seconds / 0.072) + 1))
    if tags:
        t = EasyID3()
        for k, v in tags.items():
            t[k] = v
        t.save(path)
    return path


def dj_library(db: Path, names=(("House", PL_HOUSE), ("Amapiano", PL_AMA), ("Hip-Hop", PL_HIPHOP),
                                 ("UK Garage", PL_UKG))) -> None:
    import sqlite3

    c = sqlite3.connect(db)
    ins(c, "djmdPlaylist", ID=DJ_FOLDER, Seq=2, Name="DJ Library", Attribute=1, ParentID="root", UUID="u-dj",
        rb_local_usn=5)
    for i, (name, pid) in enumerate(names):
        ins(c, "djmdPlaylist", ID=pid, Seq=i + 1, Name=name, Attribute=0, ParentID=DJ_FOLDER, UUID=f"u-{pid}",
            rb_local_usn=6 + i)
    c.commit()
    c.close()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "Music" / "Library"
    mp3(root / "House" / "Kaya Bloom - Night Drive.mp3", 240, artist="Kaya Bloom", title="Night Drive")
    mp3(root / "House" / "Zed Ono - Glass.mp3", 200, artist="Someone Else", title="Not Glass")
    for i, t in enumerate(("Low Tide", "Paper Crowns", "Static Bloom")):
        mp3(root / "Hip-Hop" / f"June Arc - {t}.mp3", 180 + i, artist="June Arc", title=t)
    mp3(root / "Amapiano" / "Tumi Vale - Sunday.mp3", 300, artist="Tumi Vale", title="Sunday")
    mp3(root / "House" / "Tumi Vale - Lift.mp3", 260, artist="Tumi Vale", title="Lift")
    return root


@pytest.fixture
def live(tmp_path: Path, lib: Path, home: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    dj_library(db)
    add_track(db, "1", str(lib / "House" / "Kaya Bloom - Night Drive.mp3"), rating=3, plays=4)
    add_entry(db, PL_HOUSE, "1", 1)
    # In Downloads but two folders down: only Rekordbox's entry brings it in (N1a).
    outside = mp3(home / "Downloads" / "Old" / "Deeper" / "Rio Lane - Harbour.mp3", 210, artist="Rio Lane",
                  title="Harbour", genre="House")
    add_track(db, "2", str(outside))
    # Elsewhere on this Mac: counted by folder, left alone; Rekordbox's own folder never listed.
    add_track(db, "5", str(mp3(home / "Music" / "Beats" / "Beat One.mp3", 120)))
    add_track(db, "6", str(mp3(home / "Music" / "Beats" / "Beat Two.mp3", 120)))
    add_track(db, "7", str(mp3(home / "Music" / "rekordbox" / "Sampler" / "Kit.mp3", 120)))
    return db


def _ctx(home: Path, lib: Path, live: Path | None, **kw) -> WindowContext:
    s = st.defaults(home, lib)
    s.first_run_passed = True  # the test home's latch is on (G14)
    return WindowContext.create(home, settings=s, rb_live=live, probes=fake_probes(), persist=False)


def _scan(client) -> dict:
    j = _wait(client, client.post("/api/newmusic/scan").json()["id"])
    assert j["state"] == "done", j
    return client.get("/api/newmusic").json()["scan"]


def _rows(scan: dict) -> dict:
    return {r["name"]: r for g in scan["groups"] for r in g["rows"]}


# --- N1: where it looks --------------------------------------------------------------------------
def test_where_it_looks_depth_hidden_library_and_holding(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "Loose One.mp3", 200, artist="Ana Sol", title="Loose One")
    mp3(dl / "Sub" / "One Down.mp3", 200, artist="Ana Sol", title="One Down")
    mp3(dl / "Sub" / "Deeper" / "Too Deep.mp3", 200, artist="Ana Sol", title="Too Deep")
    mp3(dl / ".hidden" / "Hidden Folder.mp3", 200)
    mp3(dl / ".Hidden File.mp3", 200)
    mp3(dl / "Librarian holding" / "Held.mp3", 200)
    mp3(lib / "Inbox" / "In Library.mp3", 200)
    make_file(dl / "notes.pdf", b"%PDF")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    ctx.settings.holding = dl / "Librarian holding"
    ctx.settings.sources = [dl, lib / "Inbox", home / "Nowhere"]
    scan = _scan(client)
    rows = _rows(scan)
    assert {"Loose One.mp3", "One Down.mp3", "Rio Lane - Harbour.mp3"} <= set(rows)
    for never in ("Too Deep.mp3", "Hidden Folder.mp3", ".Hidden File.mp3", "Held.mp3", "In Library.mp3",
                  "notes.pdf", "Kaya Bloom - Night Drive.mp3"):
        assert never not in rows, never
    assert rows["One Down.mp3"]["where"] == "Downloads › Sub"
    assert rows["Rio Lane - Harbour.mp3"]["where"] == "Rekordbox, in ~/Downloads/Old/Deeper"
    assert "Beat One.mp3" not in rows and "Kit.mp3" not in rows
    assert scan["elsewhere"] == [{"folder": "~/Music/Beats", "count": 2}] and scan["elsewhere_count"] == 2
    assert scan["looked_in"] == ["~/Downloads"]
    assert any("inside your library" in n for n in scan["notes"]) and any("is not there" in n for n in scan["notes"])


def test_a_rekordbox_track_on_another_drive_is_not_looked_at(tmp_path):
    assert newmusic._drive(Path("/Volumes/STICK/Contents/a.mp3")) == "/Volumes/STICK"
    assert newmusic._drive(Path("/Users/x/Music/a.mp3")) is None


# --- N2: what each file is ---------------------------------------------------------------------
def test_every_kind_of_file(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "Ana Sol - Real Track.mp3", 200, artist="Ana Sol", title="Real Track", genre="House")
    mp3(dl / "Short Sting.mp3", 30)
    for i in range(4):
        mp3(dl / "Drum Pack" / f"hit {i}.mp3", 20)
    mp3(dl / "Drum Pack" / "Long In Pack.mp3", 120)        # long, but in a sample folder
    for i in range(5):
        mp3(dl / "Album" / f"Ana Sol - Song {i}.mp3", 200 + i * 20, artist="Ana Sol", title=f"Song {i}")
    mp3(dl / "Keys_124_Fmin.mp3", 120)
    mp3(dl / "Pad 90bpm C#m.mp3", 120)
    mp3(dl / "Kick Heavy.mp3", 120)
    mp3(dl / "Vocal One Shot.mp3", 120)
    mp3(dl / "Ana Sol - Track 2024.mp3", 200, artist="Ana Sol", title="Track 2024")
    make_file(dl / "Video.mp4", b"not really")
    make_file(dl / "Voice.opus", b"not really")
    make_file(dl / "Broken.mp3", b"no frames here")
    make_file(dl / "Pack.zip", b"PK")
    make_file(dl / "Other.zip", b"PK")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    scan = _scan(client)
    rows = _rows(scan)
    group = {n: r["group"] for n, r in rows.items()}
    assert group["Ana Sol - Real Track.mp3"] == NEW
    assert group["Ana Sol - Track 2024.mp3"] == NEW
    assert all(group[f"Ana Sol - Song {i}.mp3"] == NEW for i in range(5))  # a folder of long tracks
    for n in ("Short Sting.mp3", "hit 0.mp3", "Long In Pack.mp3", "Keys_124_Fmin.mp3", "Pad 90bpm C#m.mp3",
              "Kick Heavy.mp3", "Vocal One Shot.mp3"):
        assert group[n] == SAMPLES, n
        assert "left alone" in rows[n]["reason"] and not rows[n]["ticked"] and not rows[n]["tickable"]
    assert "sample pack" in rows["Long In Pack.mp3"]["reason"]
    assert "loop" in rows["Keys_124_Fmin.mp3"]["reason"]
    for n in ("Video.mp4", "Voice.opus", "Broken.mp3"):
        assert group[n] == NOT_FILED and not rows[n]["ticked"], n
    assert "video" in rows["Video.mp4"]["reason"] and "Rekordbox cannot play" in rows["Voice.opus"]["reason"]
    assert "length could not be read" in rows["Broken.mp3"]["reason"]
    assert "Pack.zip" not in rows and scan["counts"]["archives"] == 2
    assert scan["archives"]["line"].startswith("2 archives (.zip) left alone")
    assert [g["title"] for g in scan["groups"]] == ["New tracks", "Possible duplicates", "You already have these",
                                                     "Samples and loops", "Not filed automatically",
                                                     "In iCloud, not on this Mac"]


def test_loop_like_names():
    for name in ("Keys_124_Fmin", "Pad 90bpm C#m", "Bass 128 Am", "Melody 140 Bbmin", "Top Loop", "kick_03",
                 "Snare roll", "one-shot vox", "OneShot Clap", "Perc 100BPM F#"):
        assert loop_like_name(name), name
    for name in ("Artist - Song 2024", "Artist - Song (Extended Mix)", "B Young - 128", "Looping Thoughts",
                 "Kickstart My Heart", "Song in C", "Track 01"):
        assert not loop_like_name(name), name


# --- G13: in iCloud, never opened -----------------------------------------------------------------
def test_a_cloud_only_file_is_listed_and_never_opened(tmp_path, home, lib, live, monkeypatch):
    dl = home / "Downloads"
    cloud = mp3(dl / "Up In The Cloud.mp3", 200, artist="Ana Sol", title="Up In The Cloud")
    mp3(dl / "Here.mp3", 200, artist="Ana Sol", title="Here")
    flag = lambda p, st=None: Path(p).name == cloud.name  # noqa: E731
    monkeypatch.setattr(newmusic, "is_cloud_only", flag)
    monkeypatch.setattr(metacache, "is_cloud_only", flag)
    opened = []
    real_open = builtins.open

    def guarded_open(file, *a, **k):
        if isinstance(file, (str, Path)) and Path(file).name == cloud.name:
            opened.append(file)
            raise AssertionError("a cloud-only file was opened")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded_open)
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    read = []
    real_reader = ctx.cache().reader
    ctx.cache().reader = lambda p: (read.append(p), real_reader(p))[1]
    scan = _scan(client)
    rows = _rows(scan)
    r = rows[cloud.name]
    assert r["group"] == CLOUD and "In iCloud, not on this Mac" in r["reason"] and not r["ticked"]
    assert opened == [] and cloud not in read and any(p.name == "Here.mp3" for p in read)
    assert rows["Here.mp3"]["group"] == NEW


# --- N3: do I have it already ----------------------------------------------------------------------
def test_same_review_and_another_version(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "nd copy.mp3", 240.5, artist="Kaya Bloom", title="Night Drive")
    mp3(dl / "nd longer.mp3", 247, artist="Kaya Bloom", title="Night Drive")
    mp3(dl / "nd ext.mp3", 330, artist="Kaya Bloom", title="Night Drive (Extended Mix)")
    mp3(dl / "fresh.mp3", 200, artist="Kaya Bloom", title="Morning Run")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    have, maybe, ext, fresh = rows["nd copy.mp3"], rows["nd longer.mp3"], rows["nd ext.mp3"], rows["fresh.mp3"]
    assert have["group"] == HAVE and not have["ticked"] and not have["tickable"]
    assert have["library_match"].endswith("House/Kaya Bloom - Night Drive.mp3")
    assert "exact version" in have["reason"]
    assert maybe["group"] == POSSIBLE and not maybe["ticked"] and maybe["reason"] == (
        "Maybe the same as Kaya Bloom - Night Drive.mp3 in your library: this one is 7 seconds longer.")
    assert maybe["library_match"].endswith("Kaya Bloom - Night Drive.mp3")
    assert ext["group"] == NEW and "another version of this song" in ext["another_version"]
    # N4b: the library's copy of the song (another version) decides the genre first
    assert (ext["genre"], ext["genre_rule"]) == ("House", "library") and "Night Drive.mp3) is in House" in ext["genre_why"]
    assert fresh["group"] == NEW and fresh["another_version"] is None


def test_the_same_recording_waiting_twice_keeps_the_better_copy(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "Ana Sol - Twice.mp3", 200, artist="Ana Sol", title="Twice")
    mp3(dl / "Sub" / "Ana Sol - Twice (1).mp3", 200, artist="Ana Sol", title="Twice")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    assert rows["Ana Sol - Twice.mp3"]["group"] == NEW
    second = rows["Ana Sol - Twice (1).mp3"]
    assert second["group"] == POSSIBLE and "also waiting here" in second["reason"] and not second["ticked"]


# --- N4: which genre ------------------------------------------------------------------------------
def test_three_genre_rules_and_a_remembered_alias(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "a.mp3", 200, artist="Ana Sol", title="Tagged", genre="house")
    mp3(dl / "b.mp3", 200, artist="Ana Sol", title="Aliased", genre="Afro Tech")
    mp3(dl / "c.mp3", 200, artist="June Arc", title="By Artist")
    mp3(dl / "d.mp3", 200, artist="Tumi Vale", title="Split Artist")
    mp3(dl / "e.mp3", 200, artist="Ana Sol", title="Guess", genre="Deep House Vibes")
    mp3(dl / "f.mp3", 200, artist="Ana Sol", title="Unseen", genre="Gqom")
    mp3(dl / "g.mp3", 200, artist="Ana Sol", title="Unseen Too", genre="gqom")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    ctx.settings.aliases = {"Afro Tech": "Amapiano"}
    rows = _rows(_scan(client))
    a, b, c, d, e, f = (rows[f"{x}.mp3"] for x in "abcdef")
    assert (a["genre"], a["genre_rule"], a["ticked"]) == ("House", "tag", True)
    assert (b["genre"], b["genre_rule"]) == ("Amapiano", "alias") and "Afro Tech" in b["genre_why"]
    assert (c["genre"], c["genre_rule"]) == ("Hip-Hop", "artist") and "3 of your 3 tracks by June Arc" in c["genre_why"]
    assert d["genre"] is None and d["genre_rule"] == "choose" and not d["ticked"]  # 1 House, 1 Amapiano
    assert e["genre"] is None and e["guess"] == "House" and "Best guess: House" in e["genre_why"]
    assert f["genre"] is None and not f["ticked"] and f["dest"] is None
    r = client.post(f"/api/newmusic/rows/{f['id']}/tick", json={"ticked": True})
    assert r.status_code == 409 and "Pick a genre" in r.json()["detail"]
    # he picks a genre for an unseen tag: the row is ticked, and the app offers to remember it
    r = client.post(f"/api/newmusic/rows/{f['id']}/genre", json={"genre": "Amapiano"}).json()
    assert r["row"]["genre"] == "Amapiano" and r["row"]["ticked"] and r["row"]["dest_folder"] == "Amapiano"
    assert r["offer_alias"] == {"tag": "Gqom", "genre": "Amapiano"} and r["remembered"] is None
    g = _rows(client.get("/api/newmusic").json()["scan"])["g.mp3"]
    assert g["genre"] is None  # not remembered yet
    r = client.post(f"/api/newmusic/rows/{f['id']}/genre", json={"genre": "Amapiano", "remember": True}).json()
    assert r["remembered"] == {"tag": "Gqom", "genre": "Amapiano"} and r["also"] == [g["id"]]
    assert "Remembered" in r["message"] and ctx.settings.aliases["Gqom"] == "Amapiano"
    g = _rows(client.get("/api/newmusic").json()["scan"])["g.mp3"]
    assert (g["genre"], g["genre_rule"], g["ticked"]) == ("Amapiano", "alias", True)
    bad = client.post(f"/api/newmusic/rows/{f['id']}/genre", json={"genre": "Polka"})
    assert bad.status_code == 409 and "not one of your genres" in bad.json()["detail"]


def test_a_remembered_alias_is_saved_in_the_settings_file(tmp_path, home, lib):
    s = st.defaults(home, lib)
    s.aliases = {"Afro Tech": "Amapiano"}
    st.save(s, home)
    again = st.load(home)
    assert again.aliases == {"Afro Tech": "Amapiano"} and again.genre_folder == "DJ Library"


def test_propose_genre_without_an_index():
    from librarian.window.libindex import Genres

    g = Genres("rekordbox", ["House", "Amapiano"])
    assert propose_genre("HOUSE", None, g, {}, None)["genre"] == "House"
    assert propose_genre(None, "Someone", g, {}, None)["rule"] == "choose"
    assert propose_genre("x", None, g, {"X": "Polka"}, None)["rule"] == "choose"  # an alias to no genre


# --- his genres ----------------------------------------------------------------------------------
def test_his_genres_from_rekordbox_or_the_library_folders(tmp_path, home, lib, live):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    g = client.get("/api/newmusic").json()["genres"]
    # N4a: "UK Garage" has no library folder, so it is not offered as a genre
    assert g == {"source": "rekordbox", "names": ["House", "Amapiano", "Hip-Hop"], "message": None,
                 "others": ["UK Garage"]}
    ctx.settings.genre_folder = "My Genres"
    g = client.get("/api/newmusic").json()["genres"]
    assert g["source"] == "folders" and g["names"] == ["Amapiano", "Hip-Hop", "House"]
    assert 'no playlist folder named "My Genres"' in g["message"]
    client2, _ = _client(tmp_path, library=lib, live=None, home=home)
    g = client2.get("/api/newmusic").json()["genres"]
    assert g["source"] == "folders" and "No Rekordbox library" in g["message"]


# --- N5: where it goes -------------------------------------------------------------------------
def test_destinations_never_collide(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "z1.mp3", 200, artist="Zed Ono", title="Glass", genre="House")     # a library file has the name
    mp3(dl / "m1.mp3", 200, artist="Zed Ono", title="Mirror", genre="House")
    mp3(dl / "m2.mp3", 260, artist="Zed Ono", title="Mirror", genre="House")    # another version, same name
    mp3(dl / "Untagged Thing (Intro Edit).MP3", 200, genre="Amapiano")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    assert rows["z1.mp3"]["dest"] == str(lib / "House" / "Zed Ono - Glass (2).mp3")
    assert {rows["m1.mp3"]["dest_name"], rows["m2.mp3"]["dest_name"]} == {"Zed Ono - Mirror.mp3",
                                                                          "Zed Ono - Mirror (2).mp3"}
    assert rows["Untagged Thing (Intro Edit).MP3"]["dest"] == str(lib / "Amapiano" / "Untagged Thing (Intro Edit).mp3")
    assert (lib / "House" / "Zed Ono - Glass.mp3").exists() and not (lib / "House" / "Zed Ono - Glass (2).mp3").exists()


def test_a_genre_never_makes_a_new_top_folder_and_a_folder_spelled_differently_is_reused(tmp_path, home, lib, live):
    (lib / "Hip-Hop").rename(lib / "hip hop")
    dl = home / "Downloads"
    mp3(dl / "u.mp3", 200, artist="Ana Sol", title="U", genre="UK Garage")
    mp3(dl / "h.mp3", 200, artist="Ana Sol", title="H", genre="Hip-Hop")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    assert rows["u.mp3"]["genre"] is None and rows["u.mp3"]["dest"] is None  # no UK Garage folder (N4a)
    r = client.post(f"/api/newmusic/rows/{rows['u.mp3']['id']}/genre", json={"genre": "UK Garage"})
    assert r.status_code == 409 and "not one of your genres" in r.json()["detail"]
    assert rows["h.mp3"]["dest_folder"] == "hip hop"
    assert not (lib / "UK Garage").exists()


# --- the preview ----------------------------------------------------------------------------------
def test_preview_lines_and_apply_waits(tmp_path, home, lib, live):
    dl = home / "Downloads"
    mp3(dl / "new.mp3", 200, artist="Ana Sol", title="Brand New", genre="House")
    mp3(dl / "untick.mp3", 200, artist="Ana Sol", title="Not This One", genre="House")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    harbour = rows["Rio Lane - Harbour.mp3"]
    assert harbour["genre"] == "House" and harbour["ticked"] and harbour["rb_known"]
    assert client.post(f"/api/newmusic/rows/{rows['untick.mp3']['id']}/tick",
                       json={"ticked": False}).json()["row"]["ticked"] is False
    p = client.post("/api/newmusic/preview").json()
    by = {i["src_name"]: i for i in p["items"]}
    assert set(by) == {"new.mp3", "Rio Lane - Harbour.mp3"} and p["count"] == 2
    assert by["new.mp3"]["rekordbox"] == "New to Rekordbox: will be added and put in House."
    assert by["new.mp3"]["dest"] == str(lib / "House" / "Ana Sol - Brand New.mp3")
    assert by["Rio Lane - Harbour.mp3"]["rekordbox"] == "Already in your Collection: its entry will follow the file."
    assert p["apply"]["enabled"] and p["apply"]["guard"]["ok"] and p["apply"]["guard"]["found"]
    assert ctx.newmusic_preview["id"] == p["id"] and len(ctx.newmusic_preview["items"]) == 2
    assert client.get("/api/newmusic").json()["preview"] == p  # a reopened page shows it again
    client.post(f"/api/newmusic/rows/{rows['untick.mp3']['id']}/tick", json={"ticked": False})
    assert client.get("/api/newmusic").json()["preview"] is None  # a row changed: build it again
    # nothing was moved, copied or made
    assert (dl / "new.mp3").exists() and not (lib / "House" / "Ana Sol - Brand New.mp3").exists()
    (dl / "new.mp3").unlink()
    p = client.post("/api/newmusic/preview").json()
    assert p["count"] == 1 and any("no longer there" in x for x in p["problems"])


def test_rekordbox_lines():
    assert rekordbox_line(False, "House", has_rekordbox=False, playlist=False).startswith("No Rekordbox library")
    assert "no House playlist" in rekordbox_line(False, "House", has_rekordbox=True, playlist=False)


def test_preview_with_no_rekordbox_library(tmp_path, home, lib):
    mp3(home / "Downloads" / "new.mp3", 200, artist="Ana Sol", title="Brand New", genre="House")
    client, _ = _client(tmp_path, library=lib, live=None, home=home)
    rows = _rows(_scan(client))
    assert rows["new.mp3"]["dest"] == str(lib / "House" / "Ana Sol - Brand New.mp3")
    p = client.post("/api/newmusic/preview").json()
    assert p["items"][0]["rekordbox"] == "No Rekordbox library on this Mac: only the file is filed."


# --- G12: the library away ----------------------------------------------------------------------
def test_library_away_refuses_scan_and_preview_and_makes_nothing(tmp_path, home):
    drive = tmp_path / "Volumes-SSD"
    away = drive / "Library"
    mp3(home / "Downloads" / "new.mp3", 200, artist="Ana Sol", title="Brand New")
    client, _ = _client(tmp_path, library=away, home=home)
    d = client.get("/api/newmusic").json()
    assert d["state"] == "away" and d["message"] == PLUG_IN and d["scan"] is None
    for path in ("/api/newmusic/scan", "/api/newmusic/preview"):
        r = client.post(path)
        assert r.status_code == 409 and r.json()["detail"] == PLUG_IN, path
    r = client.post("/api/newmusic/rows/r1/genre", json={"genre": "House"})
    assert r.status_code == 409 and r.json()["detail"] == PLUG_IN
    assert not drive.exists()


def test_the_last_scan_is_not_shown_while_the_library_is_away(tmp_path, home, lib, live):
    mp3(home / "Downloads" / "new.mp3", 200, artist="Ana Sol", title="Brand New", genre="House")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    client.post("/api/newmusic/preview")
    lib.rename(lib.with_name("Library-away"))
    d = client.get("/api/newmusic").json()
    assert d["state"] == "away" and d["scan"] is None and d["preview"] is None and d["message"] == PLUG_IN
    lib.with_name("Library-away").rename(lib)
    d = client.get("/api/newmusic").json()
    assert d["scan"] is not None and d["preview"] is not None  # plugged back in: still there


def test_no_scan_yet_says_so(tmp_path, home, lib):
    client, _ = _client(tmp_path, library=lib, home=home)
    r = client.post("/api/newmusic/preview")
    assert r.status_code == 409 and "Press Scan" in r.json()["detail"]


# --- the library index --------------------------------------------------------------------------
def test_index_has_rekordbox_facts_and_knows_when_it_is_stale(tmp_path, home, lib, live):
    ctx = _ctx(home, lib, live)
    facts = ctx.facts.current()
    genres = his_genres(facts, "DJ Library", lib)
    seen = []
    idx = build_index(lib, ctx.cache(), facts, genres, genre_folder_name="DJ Library",
                      progress=lambda d, t, lab: seen.append((d, t)))
    assert len(idx.tracks) == 7 and seen[-1] == (7, 7)
    nd = idx.by_key[next(k for k in idx.by_key if k.endswith("night drive.mp3"))]
    assert nd.rb == {"in_collection": True, "id": "1", "cues": 0, "playlists": 1, "rating": 3, "plays": 4,
                     "genre_playlists": ["House"]}
    assert nd.genre == "House" and nd.info.length_s and nd.info.artist == "Kaya Bloom"
    assert sum(1 for t in idx.tracks if t.rb) == 1
    assert idx.artist_genre("June Arc")[1:] == (3, 3, True)
    assert not stale(idx, lib, facts, "DJ Library")
    assert stale(idx, lib, facts, "Other Folder") and stale(idx, lib / "House", facts, "DJ Library")
    time.sleep(0.01)
    mp3(lib / "House" / "New Arrival.mp3", 200)
    assert stale(idx, lib, facts, "DJ Library")  # the library changed
    idx2 = build_index(lib, ctx.cache(), facts, genres, genre_folder_name="DJ Library")
    add_track(live, "3", str(lib / "House" / "New Arrival.mp3"))
    assert stale(idx2, lib, ctx.facts.current(), "DJ Library")  # Rekordbox changed
    assert ctx.cache().hits >= 7  # the second build read the tags from the cache


def test_index_job_and_scan_job_cancel(tmp_path, home, lib, live):
    for i in range(40):
        mp3(home / "Downloads" / f"Ana Sol - Song {i:02}.mp3", 100 + i, artist="Ana Sol", title=f"Song {i}")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    from librarian.window.nm_routes import index_job  # its route is closed in the app (G15): Scan reads the library

    j = _wait(client, ctx.jobs.start("index-library", "Read your library", index_job(ctx)).id)
    assert j["state"] == "done" and j["result"]["tracks"] == 7 and j["result"]["in_collection"] == 1
    slow = ctx.cache().reader
    ctx.cache().reader = lambda p: (time.sleep(0.03), slow(p))[1]
    j = client.post("/api/newmusic/scan").json()
    assert j["title"] == "Look for new music"
    for _ in range(200):
        cur = client.get("/api/jobs/current").json()["job"]
        if cur["progress"]["total"]:
            break
        time.sleep(0.02)
    assert client.post(f"/api/jobs/{j['id']}/cancel").status_code == 200
    j = _wait(client, j["id"])
    assert j["state"] == "cancelled" and client.get("/api/newmusic").json()["scan"] is None


# --- Home and the page --------------------------------------------------------------------------
def test_home_card_shows_the_last_scan_and_the_page_is_in_the_navigation(tmp_path, home, lib, live):
    mp3(home / "Downloads" / "a.mp3", 200, artist="Ana Sol", title="A", genre="House")
    mp3(home / "Downloads" / "b.mp3", 200, artist="Ana Sol", title="B", genre="Polka")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    card = client.get("/api/home").json()["new_music"]
    assert card["ready"] and not card["scanned"] and "Press Scan" in card["message"]
    _scan(client)
    card = client.get("/api/home").json()["new_music"]
    assert card["scanned"] and card["counts"]["new"] == 3 and card["counts"]["choose"] == 1
    assert card["message"] == "1 still needs a genre before filing."
    nav = client.get("/nav.js").text
    assert '["new", "/newmusic.html"' in nav
    page = client.get("/newmusic.html").text
    assert '<nav class="tabs" id="nav" data-active="new">' in page and "https://" not in page
    for words in ("/api/newmusic/apply", "Check again", "Scan", "left alone", "/api/newmusic/preview",
                  "cannot be stopped once it has started"):
        assert words in page, words
    home_page = client.get("/home.html").text
    assert "newCard(home.new_music" in home_page and "nm.counts" in home_page
