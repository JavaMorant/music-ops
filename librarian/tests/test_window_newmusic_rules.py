"""New music: the rule fixes after the dry run on his real Downloads (window rulings N1a,
N2a, N2b, N2c, N3a, N3b, N3b-1, N3c, N3d, N4a, N4b, N4c, N5a; 18 Dec 2026).

Every file here is made up: each case is a stand-in for one the dry run found, never his
own names. N1a and N4a are also covered in test_window_newmusic.py (the shared fixture
puts a Rekordbox track two folders down in Downloads and others elsewhere on the Mac)."""

from __future__ import annotations

from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, add_track, build_db, sql,
)
from test_dedup_version_safe import wav
from test_window_newmusic import _rows, _scan, dj_library, home, lib, live, mp3  # noqa: F401  (fixtures)
from test_window_routes import _client

from librarian.dedup_v2 import FileInfo
from librarian.window import newmusic
from librarian.window.newmusic import HAVE, NEW, POSSIBLE, SAMPLES, dest_name, loop_like_name


# --- N2a: tracks before samples ------------------------------------------------------------
def test_short_tracks_he_has_tagged_tracks_and_rekordbox_tracks_are_not_samples(tmp_path, home, lib, live):
    mp3(lib / "House" / "Mira Vale - Little Flip.mp3", 82, artist="Mira Vale", title="Little Flip")
    dl = home / "Downloads"
    mp3(dl / "Mira Vale_Little Flip.mp3", 82, artist="Mira Vale", title="Little Flip")    # he has it, 82 s
    mp3(dl / "Ana Sol - Short Edit.mp3", 53, artist="Ana Sol", title="Short Edit")       # tagged, 53 s: a track
    mp3(dl / "Ana Sol - Too Short.mp3", 40, artist="Ana Sol", title="Too Short")         # tagged, 40 s: a sample
    mp3(dl / "Pad 124 Am.mp3", 60, artist="Ana Sol", title="Pad")                        # tagged but loop-named
    known = mp3(dl / "untagged sting.mp3", 30)                                           # Rekordbox has it
    add_track(live, "9", str(known))
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    assert rows["Mira Vale_Little Flip.mp3"]["group"] == HAVE
    assert rows["Ana Sol - Short Edit.mp3"]["group"] == NEW
    assert rows["Ana Sol - Too Short.mp3"]["group"] == SAMPLES
    assert "Shorter than 45 seconds" in rows["Ana Sol - Too Short.mp3"]["reason"]
    assert rows["Pad 124 Am.mp3"]["group"] == SAMPLES and "Shorter than 90" in rows["Pad 124 Am.mp3"]["reason"]
    assert rows["untagged sting.mp3"]["group"] == NEW and rows["untagged sting.mp3"]["rb_known"]


# --- N2b: loop names ------------------------------------------------------------------------
@pytest.mark.parametrize("name", [
    "Kit 2 Male Vocal Dry Key C major 131bpm-130", "Pad 120 E minor", "Stab 128bpm Key F#", "Keys_124_Fmin",
    "Choir 96 Bb maj",
])
def test_a_key_written_with_a_space_and_a_tempo_mark_a_loop(name):
    assert loop_like_name(name)


@pytest.mark.parametrize("name", ["Artist - Key Largo 120", "Artist - Song (A Minor Thing) 1999", "Song in C",
                                  "B Young - 128", "Artist - Song 2024"])
def test_ordinary_titles_stay_tracks(name):
    assert not loop_like_name(name)


# --- N2c: a length only Rekordbox could read -----------------------------------------------------
def test_rekordbox_length_when_the_file_cannot_be_read(tmp_path, home, lib, live):
    dl = home / "Downloads"
    odd = dl / "Ana Sol - Odd File.m4a"
    odd.parent.mkdir(parents=True, exist_ok=True)
    odd.write_bytes(b"not something this app can read")
    add_track(live, "9", str(odd))
    sql(live, "UPDATE djmdContent SET Length = 341 WHERE ID = '9'")
    (dl / "Unknown Broken.m4a").write_bytes(b"nor this")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    r = rows[odd.name]
    assert r["group"] == NEW and r["length_s"] == 341 and "Rekordbox's" in r["length_note"]
    assert rows["Unknown Broken.m4a"]["group"] == "not_filed"


# --- N3b, N3c: his eye for a same-length name, and the nearest version named -------------------
def test_same_length_name_differing_by_a_word_is_a_possible_duplicate(tmp_path, home, lib, live):
    mp3(lib / "House" / "Kaya Bloom - Night Drive (Extended Mix).mp3", 330, artist="Kaya Bloom",
        title="Night Drive (Extended Mix)")
    dl = home / "Downloads"
    mp3(dl / "nd ukg.mp3", 241, artist="Kaya Bloom", title="Night Drive (UK Garage)")
    mp3(dl / "nd radio.mp3", 318, artist="Kaya Bloom", title="Night Drive (Radio Edit)")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    ukg = rows["nd ukg.mp3"]
    assert ukg["group"] == POSSIBLE and not ukg["ticked"] and "(UK Garage)" in ukg["reason"]
    assert ukg["library_match"].endswith("Kaya Bloom - Night Drive.mp3")
    radio = rows["nd radio.mp3"]
    assert radio["group"] == NEW and "Night Drive (Extended Mix).mp3" in radio["another_version"]


# --- N3b-1: version words decide ---------------------------------------------------------------------
def test_a_name_that_differs_by_version_words_is_another_version_whatever_the_length(tmp_path, home, lib, live):
    """"(Intro Clean)" beside a library "(Intro Dirty)" of the same length is new, with the
    N3c sentence: the differing words are version words, so it is another version."""
    mp3(lib / "Hip-Hop" / "Tolu Reign - Paper Planes (Intro Dirty).mp3", 205, artist="Tolu Reign",
        title="Paper Planes (Intro Dirty)")
    mp3(home / "Downloads" / "Tolu Reign - Paper Planes (Intro Clean).mp3", 205, artist="Tolu Reign",
        title="Paper Planes (Intro Clean)")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    r = _rows(_scan(client))["Tolu Reign - Paper Planes (Intro Clean).mp3"]
    assert r["group"] == NEW and r["ticked"], r
    assert r["another_version"] == ("You have another version of this song: Tolu Reign - Paper Planes "
                                    "(Intro Dirty).mp3. This one is new and stays new.")


def test_a_remix_beside_the_original_of_the_same_length_is_new(tmp_path, home, lib, live):
    mp3(home / "Downloads" / "nd remix.mp3", 240, artist="Kaya Bloom", title="Night Drive (Sol Remix)")
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    r = _rows(_scan(client))["nd remix.mp3"]
    assert r["group"] == NEW and "Kaya Bloom - Night Drive.mp3" in r["another_version"], r


@pytest.mark.parametrize("title,shown", [("Night Drive (UK Garage)", "(UK Garage)"),
                                         ("Night Drive (Explicit)", "(Explicit)")])
def test_words_that_are_not_version_words_still_go_to_possible_duplicates(tmp_path, home, lib, live, title, shown):
    mp3(home / "Downloads" / "nd.mp3", 240, artist="Kaya Bloom", title=title)
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    r = _rows(_scan(client))["nd.mp3"]
    assert r["group"] == POSSIBLE and not r["ticked"] and shown in r["reason"], r
    assert r["library_match"].endswith("Kaya Bloom - Night Drive.mp3")


# --- N3d: a better copy is said, not filed ----------------------------------------------------------
def test_a_better_copy_of_a_track_he_has_is_named_and_not_filed(tmp_path, home, lib, live):
    wav(home / "Downloads" / "Kaya Bloom - Night Drive.wav", 240.0)
    client, _ = _client(tmp_path, library=lib, live=live, home=home)
    r = _rows(_scan(client))["Kaya Bloom - Night Drive.wav"]
    assert r["group"] == HAVE and not r["tickable"]
    assert "better than yours (lossless" in r["better"] and "not filed" in r["better"]


def test_better_by_bitrate_only_when_both_are_known():
    def fi(name, bitrate):
        return FileInfo(Path(f"/x/{name}"), "A", "S", bitrate=bitrate, length_s=200.0)
    assert newmusic._better(fi("a.mp3", 320), fi("b.mp3", 128)) == "320 kbps against 128 kbps"
    assert newmusic._better(fi("a.mp3", 320), fi("b.m4a", 0)) is None
    assert newmusic._better(fi("a.mp3", 128), fi("b.mp3", 320)) is None


# --- N4c: tags by their last part; the artist the rule counted -------------------------------------
@pytest.fixture
def dashed(tmp_path: Path, home: Path):
    root = tmp_path / "Music" / "Dashed"
    for folder in ("Dance - Tech House", "Rap - Hip Hop", "Old - Hip Hop", "House"):
        (root / folder).mkdir(parents=True)
    for i, t in enumerate(("Low Tide", "Paper Crowns", "Static Bloom")):
        mp3(root / "Rap - Hip Hop" / f"June Arc - {t}.mp3", 180 + i, artist="June Arc", title=t)
    db = build_db(tmp_path / "rb2", xml=True)
    dj_library(db, names=(("Dance - Tech House", "701"), ("Rap - Hip Hop", "702"), ("Old - Hip Hop", "703"),
                          ("House", "704"), ("Halloween Edits", "705")))
    return root, db


def test_tag_matches_the_last_part_of_one_genre_and_several_go_to_you_choose(tmp_path, home, dashed):
    root, db = dashed
    dl = home / "Downloads"
    mp3(dl / "a.mp3", 200, artist="Ana Sol", title="Roller", genre="Tech House")
    mp3(dl / "b.mp3", 200, artist="Ana Sol", title="Boom Bap", genre="Hip Hop")
    mp3(dl / "c.mp3", 200, artist="June Arc ft Zed Ono", title="New One")
    client, _ = _client(tmp_path, library=root, live=db, home=home)
    scan = _scan(client)
    assert scan["genres"]["names"] == ["Dance - Tech House", "Rap - Hip Hop", "Old - Hip Hop", "House"]
    assert scan["genres"]["others"] == ["Halloween Edits"]  # N4a: no folder, never offered
    rows = _rows(scan)
    assert (rows["a.mp3"]["genre"], rows["a.mp3"]["genre_rule"]) == ("Dance - Tech House", "tag")
    b = rows["b.mp3"]
    assert b["genre"] is None and b["genre_rule"] == "choose" and "fits several" in b["genre_why"]
    c = rows["c.mp3"]
    assert c["genre"] == "Rap - Hip Hop" and "3 of your 3 tracks by June Arc are in" in c["genre_why"]


# --- N5a: names --------------------------------------------------------------------------------
def test_an_artist_tag_with_no_letters_counts_as_missing_and_an_inner_extension_goes():
    assert dest_name(Path("/d/Ana Sol - Club Tool.mp3"), {"artist": ">>>>>", "title": "Club Tool"}) \
        == "Ana Sol - Club Tool.mp3"
    assert dest_name(Path("/d/Ana Sol - Old Song.wmv.mp3"), {}) == "Ana Sol - Old Song.mp3"
    assert dest_name(Path("/d/x.mp3"), {"artist": "Ana Sol", "title": "Song.mp4"}) == "Ana Sol - Song.mp3"
    assert dest_name(Path("/d/x.MP3"), {"artist": "Ana Sol", "title": "Song"}) == "Ana Sol - Song.mp3"

