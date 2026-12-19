"""D2: which copy stays. The Rekordbox facts are optional fields on the duplicate-rules
record; with none of them set, today's order (rating, then the quality order) holds."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from librarian.dedup_v2 import FileInfo, plan_groups, quality_score


def fi(name, **kw):
    base = dict(path=Path(f"/lib/{name}.mp3"), artist="Ana Sol", title="Song", bitrate=320, size=1000,
                length_s=200.0)
    base.update(kw)
    return FileInfo(**base)


def keeper(*files):
    groups = plan_groups(list(files))
    true = [g for g in groups if g.drops]
    assert len(true) == 1 and len(true[0].drops) == len(files) - 1, groups
    return true[0].keep.path.stem


def test_the_new_fields_default_to_unknown():
    f = fi("a")
    assert (f.in_collection, f.cues, f.playlists, f.tagged) == (None, None, None, None)


def test_today_order_is_unchanged_without_the_new_fields():
    # rating first, then lossless, audio over video, bitrate, size, original name, not junk, path
    assert keeper(fi("low", bitrate=128, rating=0), fi("rated", bitrate=128, rating=5), fi("hi", bitrate=320)) == "rated"
    assert keeper(fi("mp3", bitrate=320), fi("wav", path=Path("/lib/wav.wav"), bitrate=0)) == "wav"
    assert keeper(fi("a128", bitrate=128), fi("b320", bitrate=320)) == "b320"
    assert keeper(fi("small", size=10), fi("big", size=20)) == "big"
    assert keeper(fi("Song (1)", size=20), fi("Song", size=20)) == "Song"
    assert keeper(fi("b"), fi("a")) == "a"  # the path last


def test_in_the_collection_wins_over_everything_after_it():
    a = fi("a", in_collection=False, cues=9, rating=5, playlists=9, tagged=True, path=Path("/lib/a.flac"))
    b = fi("b", in_collection=True, cues=0, rating=0, playlists=0, tagged=False, bitrate=128)
    assert keeper(a, b) == "b"


def test_more_cues_comes_next():
    a = fi("a", in_collection=True, cues=0, rating=5, playlists=9, tagged=True, path=Path("/lib/a.flac"))
    b = fi("b", in_collection=True, cues=1, rating=0, playlists=0, tagged=False, bitrate=128)
    assert keeper(a, b) == "b"
    # D2a: more cues stay (the count), before the rating
    c = fi("c", in_collection=True, cues=8, rating=1)
    d = fi("d", in_collection=True, cues=1, rating=3)
    assert keeper(c, d) == "c"
    # an unknown count is none
    e = fi("e", in_collection=True, cues=None, rating=5)
    g = fi("g", in_collection=True, cues=0, rating=4)
    assert keeper(e, g) == "e"  # equal on cues, so the rating decides
    assert quality_score(fi("x", cues=None)) == quality_score(fi("x", cues=0))


def test_then_the_higher_rating():
    a = fi("a", in_collection=True, cues=2, rating=2, playlists=9, tagged=True, path=Path("/lib/a.flac"))
    b = fi("b", in_collection=True, cues=2, rating=4, playlists=0, tagged=False, bitrate=128)
    assert keeper(a, b) == "b"


def test_then_more_playlists():
    a = fi("a", in_collection=True, cues=2, rating=3, playlists=1, tagged=True, path=Path("/lib/a.flac"))
    b = fi("b", in_collection=True, cues=2, rating=3, playlists=4, tagged=False, bitrate=128)
    assert keeper(a, b) == "b"


def test_then_artist_and_title_tags():
    a = fi("a", in_collection=True, cues=2, rating=3, playlists=4, tagged=False, path=Path("/lib/a.flac"))
    b = fi("b", in_collection=True, cues=2, rating=3, playlists=4, tagged=True, bitrate=128)
    assert keeper(a, b) == "b"


def test_then_the_quality_order():
    same = dict(in_collection=True, cues=2, rating=3, playlists=4, tagged=True)
    assert keeper(fi("mp3", **same), fi("flac", path=Path("/lib/flac.flac"), **same)) == "flac"
    assert keeper(fi("lo", bitrate=128, **same), fi("hi", bitrate=320, **same)) == "hi"


def test_unknown_counts_as_no():
    # A copy with facts beats one whose facts are unknown, field by field.
    assert keeper(fi("unknown"), fi("known", in_collection=True)) == "known"
    assert keeper(fi("unknown", rating=2), fi("cued", cues=3)) == "cued"


def test_the_order_never_changes_a_verdict():
    """Only the copy that stays changes: the same files are grouped and reviewed."""
    files = [fi("a", rating=1), fi("b", length_s=201.0), fi("c", length_s=208.0),
             fi("d", title="Song (Intro)"), fi("e", title="Song (Intro)", length_s=200.5)]
    plain = plan_groups(files)
    rich = plan_groups([dataclasses.replace(f, in_collection=f.path.stem == "b", cues=1 if f.path.stem == "e" else 0)
                        for f in files])

    def shape(groups):
        out = []
        for g in groups:
            members = sorted([g.keep.path.stem] + [d.path.stem for d in g.drops])
            reviews = sorted(r.file.path.stem for r in g.review)
            if len(members) > 1 or reviews:
                out.append((tuple(members), tuple(reviews)))
        return sorted(out)

    assert shape(plain) and shape(plain)[0][0] == ("a", "b")
    assert [m for m, _ in shape(plain)] == [m for m, _ in shape(rich)]
    assert {g.keep.path.stem for g in rich if g.drops} == {"b", "e"}


@pytest.mark.parametrize("field,value", [("in_collection", True), ("cues", 1), ("playlists", 2), ("tagged", True)])
def test_quality_score_grows_with_each_fact(field, value):
    assert quality_score(fi("x", **{field: value})) > quality_score(fi("x"))
