"""Nothing he made in Rekordbox is left behind: the facts the pages need (window ruling L6)
and the keeper order's cue count (D2a). Made-up rows in a test database from the schema
fixture only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    HOUSE_GENRE, _remove_scratch_folders, add_track, build_db, fake_probes, ins,
)

from librarian.window.rbfacts import Cue, RbFacts, cues_lacking


def _rows(db: Path, table: str, **vals) -> None:
    c = sqlite3.connect(db)
    ins(c, table, **vals)
    c.commit()
    c.close()


def test_facts_carry_each_entrys_cues_my_tags_history_and_genre(tmp_path):
    db = build_db(tmp_path / "rb")
    add_track(db, "1", "/Volumes/SSD/lib/House/a.mp3", genre=HOUSE_GENRE)
    add_track(db, "2", "/Volumes/SSD/lib/House/b.mp3")
    # a hot cue A, a memory cue with a 4-second loop, and a cue Rekordbox has marked deleted
    _rows(db, "djmdCue", ID="q1", ContentID="1", InMsec=1000, OutMsec=-1, Kind=1, Comment="1.1Bars", UUID="u1")
    _rows(db, "djmdCue", ID="q2", ContentID="1", InMsec=30500, OutMsec=34500, Kind=0, UUID="u2")
    _rows(db, "djmdCue", ID="q3", ContentID="1", InMsec=5000, Kind=2, rb_local_deleted=1, UUID="u3")
    _rows(db, "djmdSongMyTag", ID="m1", MyTagID="901", ContentID="1", UUID="um1")
    _rows(db, "djmdSongMyTag", ID="m2", MyTagID="900", ContentID="1", UUID="um2")
    _rows(db, "djmdSongHistory", ID="h1", HistoryID="800", ContentID="1", TrackNo=1, UUID="uh1")
    _rows(db, "djmdSongHistory", ID="h2", HistoryID="801", ContentID="1", TrackNo=4, UUID="uh2")
    # two entries on one file
    add_track(db, "3", "/Volumes/SSD/lib/House/twice.mp3")
    add_track(db, "4", "/Volumes/SSD/lib/house/TWICE.mp3")
    facts = RbFacts(Path("/nonexistent-home"), live=db, probes=fake_probes()).refresh()
    a = facts.find("/Volumes/SSD/lib/House/a.mp3")
    assert a.cue_list == [Cue(1, 1000, 0, "1.1Bars"), Cue(0, 30500, 4000, "")]
    assert a.cues == 2 and a.mytags == ["900", "901"] and a.history == 2 and a.genre == "House"
    b = facts.find("/Volumes/SSD/lib/House/b.mp3")
    assert (b.cue_list, b.cues, b.mytags, b.history, b.genre) == ([], 0, [], 0, None)
    assert [t.id for t in facts.find_all("/Volumes/SSD/lib/House/twice.mp3")] == ["3", "4"]
    assert [t.id for t in facts.find_all("/Volumes/SSD/lib/House/a.mp3")] == ["1"]
    assert facts.find_all("/Volumes/SSD/lib/House/none.mp3") == []


def test_a_cue_the_other_lacks_by_kind_place_loop_and_comment():
    """L3: a cue with no cue of the same kind within two seconds, with the same loop length
    and the same comment, on the other entry."""
    a = [Cue(1, 1000, 0, "1.1Bars")]
    assert cues_lacking(a, []) == a
    assert cues_lacking(a, [Cue(1, 2900, 0, "1.1Bars")]) == []           # within two seconds
    assert cues_lacking(a, [Cue(1, 3001, 0, "1.1Bars")]) == a            # too far
    assert cues_lacking(a, [Cue(2, 1000, 0, "1.1Bars")]) == a            # another hot cue letter
    assert cues_lacking(a, [Cue(0, 1000, 0, "1.1Bars")]) == a            # a memory cue is another kind
    assert cues_lacking(a, [Cue(1, 1000, 0, "Drop")]) == a               # another comment
    assert cues_lacking([Cue(0, 500, 4000, "")], [Cue(0, 500, 8000, "")]) == [Cue(0, 500, 4000, "")]  # loop
    assert cues_lacking([Cue(0, 500, 4000, "")], [Cue(0, 600, 4000, "")]) == []
    assert cues_lacking([], a) == []
