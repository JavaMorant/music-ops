"""The Sets page's pool (S1, S2) and the engine by entry ID (S5), on made-up facts only."""

from __future__ import annotations

from pathlib import Path

import pytest

from librarian.setplan.search import build_set
from librarian.setplan.spec import GigSpec
from librarian.window import setpool as SP
from librarian.window.playfacts import HistoryList, PlayEntry, PlayFacts
from librarian.window.rbfacts import Facts, Playlist

LIB = Path("/Volumes/SSD/Music/Library")
DL = Path("/Users/someone/Downloads")


def _e(i, path, title, artist="Ann", aid=None, *, tempo=124.0, key="Am", length=240, plays=0, cues=0,
       genre=None) -> PlayEntry:
    return PlayEntry(id=str(i), path=str(path), title=title, artist=artist, artist_id=aid or artist,
                     genre=genre, tempo=tempo, key=key, length=length, plays=plays, cues=cues)


def _pf(entries, sessions=()) -> PlayFacts:
    pf = PlayFacts(entries={e.id: e for e in entries})
    for n, items in enumerate(sessions):
        h = HistoryList(id=f"h{n}", name=f"HISTORY ({n})", date="2026-12-03", number=n, items=list(items))
        pf.lists.append(h)
        for i in items:
            pf.entries[i].history += 1
    return pf


def _facts(playlists=(), entries=None) -> Facts:
    f = Facts()
    for p in playlists:
        f.playlists[p.id] = p
    f.entries = dict(entries or {})
    return f


GENRE_TREE = [Playlist("500", "DJ Library", "root", True, 1), Playlist("501", "House", "500", False, 1),
              Playlist("502", "Amapiano", "500", False, 2), Playlist("503", "Warm-up ideas", "500", False, 3)]


def test_one_candidate_per_recording_through_its_shown_entry():
    lib_copy = _e(1, LIB / "House" / "Alpha.mp3", "Alpha", plays=1)
    dl_copy = _e(2, DL / "Alpha.mp3", "ALPHA", length=241, plays=3, cues=1)  # the one he uses
    other = _e(3, LIB / "House" / "Beta.mp3", "Beta")
    pool = SP.build_pool(_pf([lib_copy, dl_copy, other]), _facts(), library=LIB, sources=[DL])
    assert len(pool.candidates) == 2 and pool.recordings == 2
    alpha = pool.candidate("1")
    assert alpha is pool.candidate("2") and alpha.entry_id == "2"  # more cues: the Downloads entry
    assert alpha.plays == 4 and set(alpha.entries) == {"1", "2"} and alpha.place == "source"
    assert alpha.bpm == 124.0 and alpha.key_name == "Am" and alpha.camelot == (8, "A")
    assert not pool.left_out


def test_left_out_with_a_count_per_reason_and_a_must_play_kept_for_its_length():
    es = [
        _e(1, LIB / "a.mp3", "No tempo", tempo=None),
        _e(2, LIB / "b.mp3", "No key", key=None),
        _e(3, LIB / "c.mp3", "Skit", length=45),
        _e(4, LIB / "d.mp3", "Mix", length=3600),
        _e(5, LIB / "e.mp3", "Short must", length=60),
        _e(6, Path("/Users/someone/Music/beats/f.mp3"), "Elsewhere"),
        _e(7, LIB / "g.mp3", "Twice", artist="X"),
        _e(8, LIB / "g.mp3", "Twice again", artist="Y"),  # another recording on the same file
        _e(9, LIB / "h.mp3", "Kept"),
        _e(10, LIB / "i.mp3", "Must no key", key=None),
    ]
    pool = SP.build_pool(_pf(es), _facts(), library=LIB, sources=[DL], must=["5", "10", "99"])
    assert {c.entry_id for c in pool.candidates} == {"5", "9"}
    assert pool.left_out == {SP.NO_TEMPO_KEY: 3, SP.LENGTH: 2, SP.PLACE: 1, SP.TWO_ENTRIES: 2}
    assert pool.must_missing == {"10": SP.NO_TEMPO_KEY, "99": SP.GONE}
    rows = pool.left_out_rows()
    assert [r["reason"] for r in rows] == list(SP.REASONS) and all(r["words"] for r in rows)
    for word in ("harmonic", "freshness", "journey", "anchor"):
        assert all(word not in r["words"] for r in rows)


@pytest.mark.parametrize("a, b, same", [
    (("Ann", "Gold (Intro Clean)"), ("Ann", "Gold (Extended Mix)"), True),
    (("Ann", "Gold"), ("Ann", "Gold (Remix)"), True),
    (("Ann", "Gold"), ("Bea", "Gold"), False),
    (("Ann", "Gold"), ("Ann", "Silver"), False),
])
def test_one_song_across_versions(a, b, same):
    x, y = _e(1, LIB / "x.mp3", a[1], a[0]), _e(2, LIB / "y.mp3", b[1], b[0])
    assert (SP.song_of(x) == SP.song_of(y)) is same and SP.song_of(x) is not None


def test_a_song_needs_a_title_and_an_artist_the_file_name_can_give():
    assert SP.song_of(_e(1, LIB / "Intro.mp3", "Intro")) is None
    assert SP.song_of(_e(2, LIB / "x.mp3", None)) is None
    named = _e(3, LIB / "Cee - Rain (Dirty).mp3", "Rain (Dirty)", artist=None, aid=None)
    assert SP.song_of(named) == SP.song_of(_e(4, LIB / "y.mp3", "Rain", artist="Cee"))
    assert SP.song_of(_e(5, LIB / "Rain.mp3", "Rain", artist=None, aid=None)) is None


def test_played_straight_after_from_his_sessions_counted_by_recording():
    es = [_e(1, LIB / "a.mp3", "A"), _e(2, DL / "a.mp3", "A", cues=1), _e(3, LIB / "b.mp3", "B"),
          _e(4, LIB / "c.mp3", "C")]
    pool = SP.build_pool(_pf(es, sessions=[["1", "3", "4"], ["2", "3"], ["3", "3"]]), _facts(),
                         library=LIB, sources=[DL])
    a = pool.candidate("1").norm_key
    b, c = pool.candidate("3").norm_key, pool.candidate("4").norm_key
    assert pool.follows[a][b] == 2 and pool.follows[b][c] == 1 and b not in pool.follows.get(b, {})


def test_his_genres_from_rekordbox_with_the_drive_away_and_membership_three_ways():
    es = [_e(1, LIB / "House" / "a.mp3", "A"),                     # by its folder
          _e(2, DL / "b.mp3", "B"),                                # by the playlist
          _e(3, DL / "c.mp3", "C", genre="amapiano"),              # by Rekordbox's Genre
          _e(4, LIB / "Amapiano" / "d.mp3", "D"),
          _e(5, LIB / "Warm-up" / "e.mp3", "E")]
    facts = _facts(GENRE_TREE, {"501": ["2"]})
    genres, note = SP.his_set_genres(facts, "DJ Library", LIB, [e.path for e in es])
    assert [g.name for g in genres] == ["House", "Amapiano"] and note is None  # "Warm-up ideas" is no genre
    assert (genres[0].playlist, genres[0].folder) == ("501", "House")
    pool = SP.build_pool(_pf(es), facts, library=LIB, sources=[DL], genres=genres)
    got = {c.entry_id: set(c.genres) for c in pool.candidates}
    assert got == {"1": {"House"}, "2": {"House"}, "3": {"Amapiano"}, "4": {"Amapiano"}, "5": set()}
    assert pool.candidate("2").genre == "House"


def test_without_the_genre_folder_the_library_folders_are_the_genres():
    paths = [str(LIB / "House" / "a.mp3"), str(LIB / "Gqom" / "b.mp3"), str(DL / "c.mp3")]
    genres, note = SP.his_set_genres(_facts(), "DJ Library", LIB, paths)
    assert [g.name for g in genres] == ["Gqom", "House"] and "folders" in note


# --- the engine by entry ID ---------------------------------------------------------------------------
def _pool_for_engine():
    es = [_e(i, LIB / "House" / f"t{i}.mp3", f"Track {i}", artist=f"A{i}", tempo=118.0 + i,
             key=["Am", "Em", "C", "G"][i % 4]) for i in range(1, 25)]
    es += [_e(31, LIB / "House" / "gold1.mp3", "Gold (Intro Clean)", artist="Gee", tempo=122.0, plays=9),
           _e(32, LIB / "House" / "gold2.mp3", "Gold (Extended)", artist="Gee", tempo=122.0, plays=9, length=300)]
    return SP.build_pool(_pf(es), _facts(GENRE_TREE), library=LIB, sources=[DL],
                         genres=SP.his_set_genres(_facts(GENRE_TREE), "DJ Library", LIB, [e.path for e in es])[0])


def _ids(plan):
    return [s.candidate.entry_id for s in plan.slots]


def test_never_two_versions_of_one_song_in_a_proposal():
    pool = _pool_for_engine()
    for seed in range(6):
        plan = build_set(pool.candidates, GigSpec(minutes=60, seed=seed, freshness=0.0), pool.follows,
                         beam_width=4)
        ids = _ids(plan)
        assert len(ids) == 20 and len(set(ids)) == 20
        assert not {"31", "32"} <= set(ids)


def test_two_must_plays_of_one_song_are_both_played():
    pool = _pool_for_engine()
    plan = build_set(pool.candidates, GigSpec(minutes=30), pool.follows, must=["31", "32"])
    assert {"31", "32"} <= set(_ids(plan)) and not plan.unmatched
    assert [s.kind for s in plan.slots if s.candidate.entry_id in ("31", "32")] == ["must-play", "must-play"]


def test_locks_and_must_plays_by_entry_id_and_what_did_not_fit_is_told_by_id():
    pool = _pool_for_engine()
    plan = build_set(pool.candidates, GigSpec(minutes=9), pool.follows, pinned={1: "7"},
                     must=["5", "9", "11", "404"])
    assert _ids(plan)[1] == "7" and plan.slots[1].kind == "locked"
    assert len(plan.slots) == 3
    assert "404" in plan.unmatched and sum(m in plan.unmatched for m in ("5", "9", "11")) == 1


def test_a_genre_block_holds_only_his_genre():
    es = [_e(i, LIB / ("House" if i % 2 else "Amapiano") / f"t{i}.mp3", f"T{i}", artist=f"A{i}")
          for i in range(1, 21)]
    facts = _facts(GENRE_TREE)
    genres = SP.his_set_genres(facts, "DJ Library", LIB, [e.path for e in es])[0]
    pool = SP.build_pool(_pf(es), facts, library=LIB, genres=genres)
    plan = build_set(pool.candidates, GigSpec(minutes=12, journey=[("Amapiano", 0.5), ("House", 0.5)]),
                     pool.follows)
    got = [next(iter(s.candidate.genres)) for s in plan.slots]
    assert got == ["Amapiano", "Amapiano", "House", "House"]


def test_each_place_is_a_cancel_point():
    pool = _pool_for_engine()
    seen = []

    class Stop(Exception):
        pass

    def step(done, total):
        seen.append((done, total))
        if done == 5:
            raise Stop()

    with pytest.raises(Stop):
        build_set(pool.candidates, GigSpec(minutes=30), pool.follows, step=step)
    assert seen[0] == (0, 10) and seen[-1] == (5, 10)


def test_a_genre_that_runs_out_leaves_its_places_out_and_the_rest_still_comes():
    es = [_e(i, LIB / "Amapiano" / f"a{i}.mp3", f"A{i}", artist=f"A{i}") for i in range(1, 3)]
    es += [_e(i, LIB / "House" / f"h{i}.mp3", f"H{i}", artist=f"H{i}") for i in range(3, 13)]
    facts = _facts(GENRE_TREE)
    genres = SP.his_set_genres(facts, "DJ Library", LIB, [e.path for e in es])[0]
    pool = SP.build_pool(_pf(es), facts, library=LIB, genres=genres)
    plan = build_set(pool.candidates, GigSpec(minutes=24, journey=[("Amapiano", 0.5), ("House", 0.5)]),
                     pool.follows, must=["12"])
    got = [next(iter(s.candidate.genres)) for s in plan.slots]
    assert got == ["Amapiano", "Amapiano", "House", "House", "House", "House"] and not plan.unmatched
    assert "12" in _ids(plan)


# --- set-aside copies (Duplicates' <library>/_quarantine) count as outside the library -------------------
def test_a_set_aside_copy_is_never_proposed_and_never_shown_over_the_kept_copy():
    """A copy in the library's set-aside folder is not in the library (the scanners' own rule,
    ``paths.is_track_file``): it never wins the shown-entry tie over the kept copy, and a lone
    set-aside copy is left out of the pool for its place. Hidden folders the same."""
    aside = _e(50, LIB / "_quarantine" / "Pair - Song.mp3", "Song", "Pair", cues=1)
    kept = _e(90, LIB / "House" / "Pair - Song.mp3", "Song", "Pair", cues=1)
    lone = _e(66, LIB / "_quarantine" / "Solo - Gone.mp3", "Gone", "Solo")
    hidden = _e(67, LIB / ".librarian" / "runs" / "x" / "Hid - Den.mp3", "Den", "Hid")
    pool = SP.build_pool(_pf([aside, kept, lone, hidden]), _facts(), library=LIB, sources=[DL])
    song = pool.candidate("50")
    assert song is pool.candidate("90") and song.entry_id == "90" and song.place == "library"
    assert pool.candidate("66") is None and pool.candidate("67") is None
    assert pool.left_out == {SP.PLACE: 2}
    assert aside.place == "elsewhere" and kept.place == "library"


def test_a_recording_is_kept_when_any_of_its_entries_is_in_the_library_or_a_source_folder():
    """P2b: the pool keeps a recording through its entry inside, even when an entry elsewhere
    has more cues; a recording with no entry inside is left out for its place."""
    away = Path("/Users/someone/Music/old")
    inside = _e(1, LIB / "House" / "Pair - Tune.mp3", "Tune", "Pair")
    outside = _e(2, away / "Pair - Tune.mp3", "Tune", "Pair", cues=3, plays=2)
    src = _e(3, DL / "Solo - Fresh.mp3", "Fresh", "Solo")
    src_out = _e(4, away / "Solo - Fresh.mp3", "Fresh", "Solo", cues=2)
    lone = _e(5, away / "Lone - Gone.mp3", "Gone", "Lone", cues=1)
    pool = SP.build_pool(_pf([inside, outside, src, src_out, lone]), _facts(), library=LIB, sources=[DL])
    tune, fresh = pool.candidate("2"), pool.candidate("4")
    assert tune is pool.candidate("1") and tune.entry_id == "1" and tune.plays == 2
    assert fresh is pool.candidate("3") and fresh.entry_id == "3" and fresh.place == "source"
    assert pool.candidate("5") is None and pool.left_out == {SP.PLACE: 1}


def test_a_candidates_genre_outside_his_genres_is_its_library_entrys():
    """P2c: with no genre of his matching, the candidate shows the recording's genre (its library
    entry's Genre), not the shown Downloads entry's."""
    lib_copy = _e(1, LIB / "Misc" / "Pair - Tune.mp3", "Tune", "Pair", genre="Afro House")
    dl_copy = _e(2, DL / "Pair - Tune.mp3", "Tune", "Pair", cues=2, genre="Electronic")
    pool = SP.build_pool(_pf([lib_copy, dl_copy]), _facts(), library=LIB, sources=[DL])
    c = pool.candidate("1")
    assert c.entry_id == "2" and c.genre == "Afro House"
