"""A version label in the filename's " - X" tail counts, like a filename bracket.

Found on the real library (E1, 17 Dec 2026): the Rekordbox title of both files
was "Gold Dust", but one file is "DJ Fresh - Gold Dust - Radio Edit.mp3" and the
other "DJ Fresh - Gold Dust.mp3". The signature read filename brackets but not a
filename's trailing " - Radio Edit", so the two came out "same" and one would
have been quarantined. Radio vs album cuts are distinct versions (his rule).
"""

from __future__ import annotations

from pathlib import Path

from librarian import dedup_v2 as D
from librarian import versions as V


def fi(name: str, title: str, artist: str = "DJ Fresh", length: float = 200.0, size: int = 1000):
    return D.FileInfo(path=Path("/lib/House") / name, artist=artist, title=title,
                      bitrate=320, size=size, length_s=length, tag_title=title)


def _verdict(a: D.FileInfo, b: D.FileInfo) -> str:
    groups = D.plan_groups([a, b])
    if any(g.drops for g in groups):
        return "same"
    if any(g.review for g in groups):
        return "review"
    return "different"


def test_radio_edit_in_filename_tail_is_not_same_as_unlabelled():
    a = fi("DJ Fresh - Gold Dust - Radio Edit.mp3", "Gold Dust")
    b = fi("DJ Fresh - Gold Dust.mp3", "Gold Dust", length=200.5)
    assert _verdict(a, b) == "different"


def test_remaster_label_in_filename_tail_is_not_same():
    a = fi("Queen - We Will Rock You - Remastered 2011.mp3", "We Will Rock You", artist="Queen")
    b = fi("Queen - We Will Rock You.mp3", "We Will Rock You", artist="Queen", length=200.4)
    assert _verdict(a, b) == "different"


def test_original_mix_in_filename_tail_is_review():
    a = fi("Peggy Gou - Starry Night - Original Mix.mp3", "Starry Night", artist="Peggy Gou")
    b = fi("Peggy Gou - Starry Night.mp3", "Starry Night", artist="Peggy Gou", length=200.3)
    assert _verdict(a, b) == "review"


def test_same_tail_on_both_still_collapses():
    a = fi("DJ Fresh - Gold Dust - Radio Edit.mp3", "Gold Dust")
    b = fi("DJ Fresh - Gold Dust - Radio Edit (1).mp3", "Gold Dust", length=200.5)
    assert _verdict(a, b) == "same"


def test_tail_already_in_tag_title_is_not_counted_twice():
    a = fi("DJ Fresh - Gold Dust - Radio Edit.mp3", "Gold Dust - Radio Edit")
    b = fi("Gold Dust (Radio Edit).mp3", "Gold Dust (Radio Edit)", length=200.5)
    assert _verdict(a, b) == "same"


def test_a_non_version_tail_is_not_mined():
    # "Label - Artist - Title": the last " - " segment has no version word, so it
    # is the title, not a qualifier, and does not split true copies.
    a = fi("Deadline Records - Massagio - NRG.mp3", "NRG", artist="Massagio")
    b = fi("Massagio - NRG.mp3", "NRG", artist="Massagio", length=200.5)
    assert _verdict(a, b) == "same"


def test_artist_title_separator_is_not_read_as_a_tail():
    # Only the title part of an "Artist - Title" stem is searched for a tail.
    s = V.signature("Song Remix", "DJ - Song Remix")
    assert s == V.signature("Song Remix", "Song Remix")
