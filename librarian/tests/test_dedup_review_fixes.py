"""Review fixes on step 1 (duplicate rules): the reviewer's exact inputs.

Each test here failed on f779cf0 and pins one finding of the step-1 review.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from librarian import organise
from librarian import versions as V
from librarian.dedup_v2 import FileInfo, plan_groups
from librarian.identity import Identity

from test_dedup_version_safe import drops, fi, reviews, wav


# ------------------------------------------- must-fix 1: the MBID never widens

@pytest.mark.parametrize("a,b", [
    (("Song Amapiano Edit", "A"), ("Song Afro Edit", "A")),
    (("Song Jersey Club", "A"), ("Song", "A")),
    (("Song Remix Jersey", "A"), ("Song Remix", "A")),
    (("Song A x Song B", "A"), ("Song A", "A")),
    (("Song", "A"), ("Song", "Cover Band")),
])
def test_one_mbid_never_merges_different_core_titles_or_artists(a, b):
    x = fi(a[0], a[1], name="x", mbid="mbid-1")
    y = fi(b[0], b[1], name="y", mbid="mbid-1")
    groups = plan_groups([x, y])
    assert drops(groups) == [] and reviews(groups) == []


def test_one_mbid_never_merges_untagged_files_with_different_names():
    x = FileInfo(Path("/l/A - Song Acoustic.mp3"), "A", "Song", mbid="mbid-1",
                 length_s=200.0, size=10, title_source="acoustid")
    y = FileInfo(Path("/l/A - Song.mp3"), "A", "Song", mbid="mbid-1",
                 length_s=200.0, size=10, title_source="acoustid")
    assert drops(plan_groups([x, y])) == []


def test_acoustid_junk_name_and_tagged_name_are_not_merged_by_the_mbid(tmp_path):
    """The old T7: 'Promiscuous' and 'track 07' shared an MBID and one was
    dropped on the fingerprint alone. The files' own titles differ."""
    ident = Identity("Nelly Furtado", "Promiscuous", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "Promiscuous.mp3", 240.0)
    b = wav(tmp_path / "b" / "track 07.mp3", 240.5)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert drops(groups) == []


def test_acoustid_artist_does_not_replace_the_files_own_artist(tmp_path):
    """With a lookup, FileInfo.artist is the canonical artist for both files;
    the dedup identity still uses each file's own (filename) artist."""
    ident = Identity("A", "Song", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "A - Song.mp3", 200.0)
    b = wav(tmp_path / "b" / "Cover Band - Song.mp3", 200.0)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert drops(groups) == [] and reviews(groups) == []


def test_one_mbid_and_the_same_own_title_and_artist_is_still_one_drop(tmp_path):
    ident = Identity("Nelly Furtado", "Promiscuous", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "Nelly Furtado - Promiscuous.mp3", 240.0)
    b = wav(tmp_path / "b" / "Nelly Furtado - Promiscuous.mp3", 240.5)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert len(drops(groups)) == 1


def test_two_different_mbids_are_never_same():
    """An MBID may only split: two files the fingerprint calls different
    recordings are at most review, even with equal titles and lengths."""
    groups = plan_groups([fi("Song", name="x", mbid="M1"), fi("Song", name="y", mbid="M2")])
    assert drops(groups) == [] and len(reviews(groups)) == 1
