"""dedup_v2.pair_verdict: the duplicate rules for two files, answered by plan_groups itself."""

from __future__ import annotations

import dataclasses
import itertools
from pathlib import Path

import pytest

from librarian.dedup_v2 import DIFFERENT, REVIEW, SAME, FileInfo, dedup_key, pair_verdict, plan_groups


def fi(name, folder="lib", **kw):
    return FileInfo(path=Path(f"/{folder}/{name}.mp3"), artist=kw.get("artist", "X"),
                    title=kw.get("title", name), mbid=kw.get("mbid"), bitrate=kw.get("bitrate", 320),
                    size=kw.get("size", 1000), rating=kw.get("rating", 0),
                    length_s=kw.get("length_s", 200.0), tag_title=kw.get("tag_title"),
                    title_source=kw.get("title_source", "tags"))


def _from_plan_groups(a: FileInfo, b: FileInfo) -> str:
    """An independent reading of plan_groups on the pair (the test's oracle)."""
    groups = plan_groups([a, b])
    if any(g.drops for g in groups):
        return SAME
    if any(g.review for g in groups):
        return REVIEW
    return DIFFERENT


SPREAD = [
    fi("Song", title="Song"),
    fi("Song copy", folder="dl", title="Song"),                                   # same
    fi("Song 1s", folder="dl", title="Song", length_s=201.0),                     # same (within 2 s)
    fi("Song 6s", folder="dl", title="Song", length_s=206.0),                     # review (length)
    fi("Song 60s", folder="dl", title="Song", length_s=260.0),                    # different (length)
    fi("Song unknown", folder="dl", title="Song", length_s=None),                 # review (unknown)
    fi("Song (Extended Mix)", folder="dl", title="Song (Extended Mix)"),         # another version
    fi("Song (Intro)", folder="dl", title="Song (Intro)", length_s=203.0),        # another version
    fi("Song (Original Mix)", folder="dl", title="Song (Original Mix)"),         # review (soft)
    fi("Song (Official Video)", folder="dl", title="Song (Official Video)"),     # same (source words)
    fi("Song feat Y", folder="dl", title="Song (feat. Y)"),                       # review (credit)
    fi("Other", folder="dl", title="Other Song"),                                 # different song
    fi("Song by Z", folder="dl", title="Song", artist="Z"),                       # different artist
    fi("Song mbid", folder="dl", title="Song", mbid="REC1"),                      # review (mbid)
]


def test_agrees_with_plan_groups_on_a_spread_of_pairs():
    seen = set()
    for a, b in itertools.permutations(SPREAD, 2):
        verdict, reason = pair_verdict(a, b)
        assert verdict == _from_plan_groups(a, b), (a.path, b.path, verdict, reason)
        assert pair_verdict(b, a)[0] == verdict  # the order of the two never matters
        assert reason and isinstance(reason, str)
        seen.add(verdict)
    assert seen == {SAME, REVIEW, DIFFERENT}


@pytest.mark.parametrize("name,verdict,words", [
    ("Song copy", SAME, "same recording"),
    ("Song 1s", SAME, "same recording"),
    ("Song (Official Video)", SAME, "same recording"),
    ("Song 6s", REVIEW, "length differs by 6.0s"),
    ("Song unknown", REVIEW, "length unknown"),
    ("Song (Original Mix)", REVIEW, "original-mix"),
    ("Song feat Y", REVIEW, "credit"),
    ("Song mbid", REVIEW, "AcoustID"),
    ("Song 60s", DIFFERENT, "another version of the same song"),
    ("Song (Extended Mix)", DIFFERENT, "another version of the same song"),
    ("Song (Intro)", DIFFERENT, "another version of the same song"),
    ("Other", DIFFERENT, "a different song"),
    ("Song by Z", DIFFERENT, "a different song"),
])
def test_each_verdict_with_its_plain_reason(name, verdict, words):
    lib = SPREAD[0]
    other = next(f for f in SPREAD if f.path.stem == name)
    got, reason = pair_verdict(other, lib)
    assert got == verdict and words in reason, (got, reason)


def song(f: FileInfo):
    k = dedup_key(dataclasses.replace(f, mbid=None))  # an MBID only splits, never joins
    return k[1:3] if k[0] == "vt" else k


def test_files_in_different_dedup_buckets_are_always_different():
    """An index may compare a file only with the files of its (artist, core title)
    bucket from dedup_key: files in different buckets are always "different", and
    "another version of the same song" shares the bucket."""
    for a, b in itertools.permutations(SPREAD, 2):
        if song(a) != song(b):
            assert pair_verdict(a, b)[0] == DIFFERENT
        elif "another version" in pair_verdict(a, b)[1]:
            assert song(a) == song(b)
    assert song(SPREAD[0]) == song(fi("Song (Intro)", title="Song (Intro)"))
    assert song(SPREAD[0]) != song(fi("Other", title="Other Song"))


def test_one_file_against_itself_is_refused():
    with pytest.raises(ValueError):
        pair_verdict(SPREAD[0], SPREAD[0])
