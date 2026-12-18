"""Play facts (P1) and folding entries into recordings (P2), on made-up data only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, build_db,
)
from rb_testplays import add_history, add_play_track

from librarian import rb_db
from librarian.window import playfacts as P
from librarian.window.playfacts import PlayEntry, fold
from librarian.window.rbfacts import RbFacts

LIB = "/Volumes/SSD/Music/Library"
DL = "/Users/someone/Downloads"


@pytest.fixture
def live(tmp_path: Path) -> Path:
    db = build_db(tmp_path / "rb")
    c = sqlite3.connect(db)
    add_play_track(db, "10", f"{LIB}/House/Alpha.mp3", title="Alpha", artist="Ann", genre="House", bpm=124.5,
                   key="Fm", length=301, plays=3, rating=4, cues=2, added="2026-06-21", file_date="2026-07-02",
                   conn=c)
    add_play_track(db, "11", f"{DL}/Alpha.mp3", title="ＡＬＰＨＡ", artist="Ann", genre=None, bpm=124.5,
                   key="Fm", length=300, plays=1, cues=1, conn=c)
    add_play_track(db, "12", f"{LIB}/House/Beta.mp3", title="Beta", artist="Bob", genre="House", bpm=0,
                   key=None, length=250, file_date=None, added="2026-08-01", conn=c)
    add_play_track(db, "13", f"{LIB}/House/Gone.mp3", title="Gone", artist="Bob", deleted=1, conn=c)
    add_play_track(db, "14", "/Users/someone/Beats/Mine.wav", title="Mine", conn=c)
    add_history(db, "900", "HISTORY 2026-12-03 (2)", "2026-12-03 18:03:23", ["10", "12", "11"], conn=c)
    add_history(db, "901", "HISTORY 2026-12-03 (10)", "2026-12-03 18:03:23", ["12", "13"], conn=c)
    add_history(db, "902", "HISTORY 2026-12-03", "2026-12-03 18:03:23", ["10"], conn=c)
    add_history(db, "903", "HISTORY 2025-07-31", "2025-07-31 10:00:00", [], conn=c)
    add_history(db, "904", "HISTORY 2026-12-12", "2026-12-12 21:56:59", ["14"], deleted=1, conn=c)
    add_history(db, "202612", "202612", "2026-12-01 00:00:00", [], folder=True, conn=c)
    c.commit()
    c.close()
    return db


def _load(db: Path) -> P.PlayFacts:
    with rb_db.snapshot(db) as snap:
        return P.load_play_facts(snap.query)


def test_entries_carry_what_both_pages_need(live):
    pf = _load(live)
    assert set(pf.entries) == {"10", "11", "12", "14"}  # the deleted row is left out
    a = pf.entries["10"]
    assert (a.title, a.artist, a.genre, a.tempo, a.key) == ("Alpha", "Ann", "House", 124.5, "Fm")
    assert (a.added, a.file_date, a.got, a.rating, a.plays, a.length, a.cues) == \
        ("2026-06-21", "2026-07-02", "2026-07-02", 4, 3, 301, 2)
    assert a.history == 2
    b = pf.entries["12"]
    assert b.tempo is None and b.key is None and b.got == "2026-08-01"  # no file date: the date added
    assert b.history == 2


def test_history_lists_in_order_without_deleted_rows_and_folders(live):
    pf = _load(live)
    assert [h.id for h in pf.lists] == ["903", "902", "900", "901"]  # by date, then the number in brackets
    assert [h.number for h in pf.lists] == [0, 0, 2, 10]
    by = {h.id: h for h in pf.lists}
    assert by["900"].items == ["10", "12", "11"] and by["900"].date == "2026-12-03"
    assert by["901"].items == ["12"]  # the deleted track's entry is left out
    assert by["903"].items == [] and pf.dropped == 1


def test_places_are_compared_as_text(live):
    pf = _load(live).locate(Path(LIB), [Path(DL)])
    assert [pf.entries[i].place for i in ("10", "11", "14")] == [P.LIBRARY, P.SOURCE, P.ELSEWHERE]
    # a folder whose name only starts like the library's is not inside it
    pf.locate(Path(LIB + "/Hou"), [])
    assert pf.entries["10"].place == P.ELSEWHERE


def test_loaded_in_the_same_snapshot_pass(live):
    facts = RbFacts(Path("/nonexistent-home"), live=live)
    f = facts.refresh()
    assert facts.reads == 1 and f.play is not None and f.play_problem is None
    assert f.play.entries["10"].cues == 2 and len(f.play.lists) == 4


def test_a_play_facts_failure_never_stops_the_other_facts(live):
    from librarian.window.rbfacts import load_facts

    class F:
        by_id = {}

    def q(sql, params=()):
        raise RuntimeError("no such table: djmdHistory")

    f = F()
    P.attach_play_facts(f, q)
    assert f.play is None and "djmdHistory" in f.play_problem
    with rb_db.snapshot(live) as snap:
        assert len(load_facts(snap.query).tracks) == 4


# --- P2 ------------------------------------------------------------------------------------------
def E(i, title="Song", artist="1", length=200, cues=0, plays=0, place=P.ELSEWHERE, history=0):
    return PlayEntry(id=str(i), path=f"/x/{i}.mp3", title=title, artist_id=artist, length=length, cues=cues,
                     plays=plays, place=place, history=history)


def test_fold_equal_titles_same_artist_within_two_seconds():
    f = fold([E(1, "Café", length=200), E(2, "CAFÉ ", length=202), E(3, "Café", length=201)])
    assert len(f.recordings) == 1 and f.folded_entries == 2
    assert f.of == {"1": "1", "2": "1", "3": "1"}


def test_fold_keeps_apart_other_artists_titles_and_lengths():
    f = fold([E(1), E(2, artist="2"), E(3, title="Song (Intro)"), E(4, length=203), E(5, artist=None),
              E(6, artist=None)])
    assert len(f.recordings) == 5  # 5 and 6 (no artist on either) are one; the rest stand alone
    assert f.of["5"] == f.of["6"]


def test_fold_never_chains_small_steps_into_a_long_group():
    f = fold([E(1, length=200), E(2, length=202), E(3, length=204), E(4, length=206)])
    assert sorted(len(r.entries) for r in f.recordings.values()) == [2, 2]


def test_fold_leaves_alone_entries_with_no_title_or_no_length():
    f = fold([E(1, title=None), E(2, title=None), E(3, length=0), E(4, length=0)])
    assert len(f.recordings) == 4 and f.folded_entries == 0


def test_the_shown_entry_more_cues_then_plays_then_library_then_lower_id():
    f = fold([E(5, cues=1, plays=9), E(6, cues=2)])
    assert list(f.recordings) == ["6"]
    f = fold([E(5, plays=1), E(6, plays=2, place=P.LIBRARY)])
    assert list(f.recordings) == ["6"]
    f = fold([E(5), E(6, place=P.LIBRARY)])
    assert list(f.recordings) == ["6"]
    f = fold([E(12), E(9)])
    assert list(f.recordings) == ["9"]  # 9 is lower than 12 as a number


def test_the_shown_entry_is_chosen_first_among_the_entries_in_the_library_or_a_source_folder():
    """P2a: an entry elsewhere wins only when no entry is in the library or a source folder,
    however many cues or plays it has; among those inside, P2's order holds."""
    f = fold([E(5, cues=4, plays=9), E(6, place=P.SOURCE), E(7, place=P.LIBRARY)])
    assert list(f.recordings) == ["7"] and f.recordings["7"].entries == ["7", "6", "5"]
    f = fold([E(5, cues=4, plays=9), E(6, cues=1, place=P.SOURCE), E(7, place=P.LIBRARY)])
    assert list(f.recordings) == ["6"]  # more cues, both inside
    f = fold([E(5, cues=4, plays=9), E(6, cues=1, place=P.SOURCE)])
    assert list(f.recordings) == ["6"]
    f = fold([E(5, cues=1), E(6, plays=1), E(4)])
    assert list(f.recordings) == ["5"]  # none inside: P2's order among the rest


def test_a_recordings_genre_is_its_library_entrys_genre_else_the_shown_entrys():
    """P2c: the Genre of its entry inside the library that has one (the lowest id when
    several), else the shown entry's."""
    def G(i, genre, place, cues=0):
        e = E(i, cues=cues, place=place)
        e.genre = genre
        return e

    r = next(iter(fold([G(2, "Afro", P.SOURCE, cues=3), G(9, "House", P.LIBRARY), G(12, "Amapiano", P.LIBRARY),
                        G(4, None, P.LIBRARY), G(1, "Gqom", P.ELSEWHERE)]).recordings.values()))
    assert r.entry.id == "2" and r.genre == "House"  # 9 is lower than 12 as a number
    r = next(iter(fold([G(2, "Afro", P.SOURCE, cues=3), G(4, None, P.LIBRARY)]).recordings.values()))
    assert r.genre == "Afro"
    r = next(iter(fold([G(2, None, P.SOURCE, cues=3), G(4, None, P.LIBRARY), G(1, "Gqom", P.ELSEWHERE)])
                  .recordings.values()))
    assert r.genre is None


def test_plays_and_history_are_summed_over_the_entries():
    r = next(iter(fold([E(1, plays=3, history=2, cues=1), E(2, plays=1, history=1)]).recordings.values()))
    assert (r.id, r.entries, r.plays, r.history) == ("1", ["1", "2"], 4, 3)


def test_folded_facts_use_the_places(live):
    pf = _load(live).locate(Path(LIB), [Path(DL)])
    f = pf.folded()
    rec = f.recording("11")
    assert rec.id == "10" and rec.entries == ["10", "11"] and rec.plays == 4 and rec.history == 3
    assert pf.folded() is f  # worked out once
    pf.locate(Path("/elsewhere"), [])
    assert pf.folded() is not f  # the places changed
