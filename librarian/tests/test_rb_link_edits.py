"""Writer edits 8 (My Tags follow, W14.8) and 9 (history follows, W14.9), their inverses,
and W8's side check as amended for them, on the DDL-built test database through the
engine, as the Duplicates and New music pages use them.

A set-aside copy (two rows: 20, and 21 with its folder spelled in another case) gives the
copy that stays (row 10) its My Tags and history entries. Made-up files and rows only. A
"Rekordbox session" is simulated by writing to the stand-in live file with plain SQL."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, HOUSE_GENRE, add_track, build_db, fake_probes, ins, make_file, sql,
)

from librarian import rb_db
from librarian.cli import _describe_edit
from librarian.engine import EngineError, apply_plan, undo_run
from librarian.journal import APPLIED, UNDONE, Journal, JournalAction, load_journal, write_journal
from librarian.model import HOLD, QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MoveHistory, MoveMyTags, MovePlaces, RbNotSwapped, edit_to_dict

ASIDE = "_quarantine/copy.mp3"
KEEP = "House/keep.mp3"
COPY = "Downloads copy/copy.mp3"


def _tag(db: Path, rid: str, cid: str, tag: str, no: int) -> None:
    c = sqlite3.connect(db)
    ins(c, "djmdSongMyTag", ID=rid, MyTagID=tag, ContentID=cid, TrackNo=no, UUID=f"u-{rid}", rb_local_usn=71)
    c.commit()
    c.close()


def _hist(db: Path, rid: str, cid: str, history: str, no: int) -> None:
    c = sqlite3.connect(db)
    ins(c, "djmdSongHistory", ID=rid, HistoryID=history, ContentID=cid, TrackNo=no, UUID=f"u-{rid}",
        rb_local_usn=72)
    c.commit()
    c.close()


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    lib = tmp_path / "lib"
    make_file(lib / KEEP, b"keep" * 40)
    make_file(lib / COPY, b"copy" * 40)
    make_file(lib / "House/other.mp3", b"other" * 40)
    return lib


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    """K (10) stays and has tag 900. The set-aside copy: row 20 has tags 900 and 901 and two
    history entries; row 21 (the same file, folder spelled in capitals) has tags 901 and
    902 and one history entry. Track 30 is another track with tag 901. One cue on 10 and 20."""
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "10", str(lib / KEEP), genre=HOUSE_GENRE, plays=3, rating=2)
    add_track(db, "20", str(lib / COPY), plays=4, rating=5)
    add_track(db, "21", str(lib / COPY.upper().replace(".MP3", ".mp3")), plays=1)
    add_track(db, "30", str(lib / "House/other.mp3"))
    _tag(db, "m1", "10", "900", 1)
    _tag(db, "m2", "20", "900", 2)
    _tag(db, "m3", "20", "901", 1)
    _tag(db, "m4", "21", "901", 2)
    _tag(db, "m5", "21", "902", 1)
    _tag(db, "m6", "30", "901", 3)
    _hist(db, "h1", "20", "800", 1)
    _hist(db, "h2", "20", "801", 4)
    _hist(db, "h3", "21", "800", 2)
    _hist(db, "h4", "30", "800", 3)
    c = sqlite3.connect(db)
    for cid in ("10", "20"):
        ins(c, "djmdCue", ID=f"cue-{cid}", ContentID=cid, InMsec=1000, Kind=1, UUID=f"u-q{cid}", rb_local_usn=70)
    c.commit()
    c.close()
    return db


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


def _plan(lib: Path, kinds=("places", "stats", "tags", "history")) -> Plan:
    dest, keep = str(lib / ASIDE), str(lib / KEEP)
    make = {"places": MovePlaces(dest, keep), "stats": MergeStats([dest], keep), "tags": MoveMyTags(dest, keep),
            "history": MoveHistory(dest, keep)}
    return Plan(library_root=lib, actions=[Action(QUARANTINE, lib / COPY, lib / ASIDE, "a true copy of keep.mp3")],
                rekordbox_db=True, rb_edits=[edit_to_dict(make[k]) for k in kinds])


def _apply(plan, runs, live):
    return apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())


def _undo(j, runs, live, lib):
    return undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())


def _q(live: Path, statement: str, params=()) -> list:
    with rb_db.snapshot(live) as snap:
        return [tuple(r) for r in snap.query(statement, params)]


def _tags(live: Path) -> dict:
    return {rid: (cid, tag, no) for rid, cid, tag, no in _q(live, "SELECT ID, ContentID, MyTagID, TrackNo FROM djmdSongMyTag")}


def _history(live: Path) -> dict:
    return {rid: (cid, h, no) for rid, cid, h, no in _q(live, "SELECT ID, ContentID, HistoryID, TrackNo FROM djmdSongHistory")}


def _rows(live: Path, table: str) -> dict:
    with rb_db.snapshot(live) as snap:
        cols = [c[1] for c in snap.query(f'PRAGMA table_info("{table}")')]
        return {r[0]: dict(zip(cols, r)) for r in snap.query(f'SELECT * FROM "{table}"')}


# --- applying ----------------------------------------------------------------------------------
def test_my_tags_and_history_follow_to_the_copy_that_stays(lib, live, runs):
    tags0, hist0, cues0 = _rows(live, "djmdSongMyTag"), _rows(live, "djmdSongHistory"), _rows(live, "djmdCue")
    j = _apply(_plan(lib), runs, live)
    assert j.status == APPLIED and j.rekordbox_db["outcome"] == "swapped"
    tags = _tags(live)
    assert tags["m2"] == ("20", "900", 2)  # the copy that stays has tag 900: this one stays where it is
    assert tags["m3"] == ("10", "901", 1)  # moved in place, its place in the tag's list kept
    assert tags["m4"] == ("21", "901", 2)  # the second going row with 901: the copy that stays has it now
    assert tags["m5"] == ("10", "902", 1)
    assert tags["m1"] == ("10", "900", 1) and tags["m6"] == ("30", "901", 3)  # other rows untouched
    assert sum(1 for cid, tag, _ in tags.values() if cid == "10" and tag == "901") == 1  # given once
    assert _history(live) == {"h1": ("10", "800", 1), "h2": ("10", "801", 4), "h3": ("10", "800", 2),
                              "h4": ("30", "800", 3)}  # every entry moved, nothing renumbered
    # W8 as amended: a moved row differs only in ContentID and the bookkeeping columns
    for table, before in (("djmdSongMyTag", tags0), ("djmdSongHistory", hist0)):
        for rid, row in _rows(live, table).items():
            diff = {k for k in row if row[k] != before[rid][k]}
            assert diff <= {"ContentID", "rb_local_usn", "updated_at"}, (table, rid, diff)
    assert _rows(live, "djmdCue") == cues0
    recs = [r for r in j.rekordbox_db["edits"] if r["type"] in ("mytag_move", "history_move")]
    assert {(r["type"], r["row_id"]) for r in recs} == {("mytag_move", "m3"), ("mytag_move", "m5"),
                                                         ("history_move", "h1"), ("history_move", "h2"),
                                                         ("history_move", "h3")}
    m3 = next(r for r in recs if r["row_id"] == "m3")
    assert m3 == {"type": "mytag_move", "row_id": "m3", "tag_id": "901", "dropped_id": "20", "keeper_id": "10"}
    h2 = next(r for r in recs if r["row_id"] == "h2")
    assert h2 == {"type": "history_move", "row_id": "h2", "history_id": "801", "dropped_id": "20", "keeper_id": "10"}


def test_undo_straight_after_puts_every_tag_and_history_entry_back(lib, live, runs):
    tags, hist, cues = _tags(live), _history(live), _rows(live, "djmdCue")
    j = _apply(_plan(lib), runs, live)
    u = _undo(j, runs, live, lib)
    assert u.status == UNDONE and (lib / COPY).exists() and not (lib / ASIDE).exists()
    assert _tags(live) == tags and _history(live) == hist and _rows(live, "djmdCue") == cues
    rev = {r["type"] for r in u.rekordbox_db["undos"][-1]["reversals"]}
    assert {"mytag_back", "history_back"} <= rev
    assert u.undo_report["rekordbox"]["reversed"] is True


@pytest.mark.parametrize("after", ["set-aside folder emptied", "old place taken"])
def test_tags_and_history_stay_with_the_copy_that_stays_when_the_going_copy_is_not_coming_back(
        lib, live, runs, after):
    j = _apply(_plan(lib), runs, live)
    tags, hist = _tags(live), _history(live)
    if after == "set-aside folder emptied":
        (lib / ASIDE).unlink()
    else:
        make_file(lib / COPY, b"another file now here")
    u = _undo(j, runs, live, lib)
    assert u.status == UNDONE and _tags(live) == tags and _history(live) == hist
    left = u.rekordbox_db["undos"][-1]["undo_plan"]["left_alone"]
    said = [line for line in left if "stay with your library copy" in line]
    assert len(said) == 1 and "My Tags and history" in said[0], left


def test_undo_after_a_rekordbox_session_reverses_only_what_is_untouched(lib, live, runs):
    j = _apply(_plan(lib), runs, live)
    sql(live, "DELETE FROM djmdSongMyTag WHERE ID = 'm3'")              # he took tag 901 off the copy that stays
    sql(live, "UPDATE djmdSongHistory SET ContentID = '30' WHERE ID = 'h2'")  # an entry now on another track
    _tag(live, "m9", "21", "902", 5)                                    # row 21 has tag 902 again
    u = _undo(j, runs, live, lib)
    assert u.status == UNDONE
    tags, hist = _tags(live), _history(live)
    assert "m3" not in tags and tags["m5"] == ("10", "902", 1)  # left alone: 21 has that tag again
    assert hist["h1"] == ("20", "800", 1) and hist["h3"] == ("21", "800", 2)  # back
    assert hist["h2"] == ("30", "801", 4)  # left alone
    notes = " ".join(u.undo_notes)
    assert "A My Tag that the run moved was removed in Rekordbox since the run." in notes  # (no tag row named here)
    assert "A history entry that the run moved was changed in Rekordbox since the run." in notes
    assert "m3" not in notes and "h2" not in notes  # never a database ID (G10)
    assert 'The entry of "COPY.mp3" has a My Tag again since the run' in notes


def test_a_going_row_deleted_since_leaves_its_tags_and_history_with_the_copy_that_stays(lib, live, runs):
    j = _apply(_plan(lib), runs, live)
    sql(live, "DELETE FROM djmdContent WHERE ID = '21'")
    u = _undo(j, runs, live, lib)
    tags, hist = _tags(live), _history(live)
    assert tags["m3"] == ("20", "901", 1)  # 20 still exists: back
    assert tags["m5"] == ("10", "902", 1) and hist["h3"] == ("10", "800", 2)  # 21 was deleted: they stay
    assert hist["h1"][0] == hist["h2"][0] == "20"
    assert 'The entry of "COPY.mp3" was deleted in Rekordbox since the run' in " ".join(u.undo_notes)


def test_tags_only_and_history_only(lib, live, runs):
    for kinds in (("tags",), ("history",)):
        tags, hist = _tags(live), _history(live)
        j = _apply(_plan(lib, kinds), runs, live)
        assert (_tags(live) != tags) == (kinds == ("tags",)) and (_history(live) != hist) == (kinds == ("history",))
        _undo(j, runs, live, lib)
        assert _tags(live) == tags and _history(live) == hist


def test_a_copy_with_nothing_to_give_makes_no_records(lib, live, runs):
    sql(live, "DELETE FROM djmdSongMyTag WHERE ContentID IN ('20', '21')")
    sql(live, "DELETE FROM djmdSongHistory WHERE ContentID IN ('20', '21')")
    j = _apply(_plan(lib), runs, live)
    assert not [r for r in j.rekordbox_db["edits"] if r["type"] in ("mytag_move", "history_move")]


# --- W8 as amended ---------------------------------------------------------------------------------
@pytest.mark.parametrize("change,table", [
    ("UPDATE djmdSongMyTag SET TrackNo = 7 WHERE ID = 'm6'", "djmdSongMyTag"),          # a row not listed
    ("UPDATE djmdSongMyTag SET TrackNo = 9 WHERE ID = 'm3'", "djmdSongMyTag"),          # a listed row, another column
    ("UPDATE djmdSongHistory SET HistoryID = '809' WHERE ID = 'h1'", "djmdSongHistory"),
    ("UPDATE djmdCue SET InMsec = 5 WHERE ContentID = '10'", "djmdCue"),
])
def test_verify_lets_only_the_listed_rows_differ_and_only_in_contentid(lib, live, runs, monkeypatch, change, table):
    real = rb_db.run_edits

    def sneaky(path, items, *, commit):
        out = real(path, items, commit=commit)
        if commit:
            with rb_db._rb_open(path) as db:
                db.session.execute(rb_db._text(change))
                db.session.commit()
        return out

    monkeypatch.setattr(rb_db, "run_edits", sneaky)
    before = rb_db.sha256_file(live)
    with pytest.raises(EngineError) as exc:
        _apply(_plan(lib), runs, live)
    assert isinstance(exc.value.__cause__, RbNotSwapped) and f"rows of {table} changed" in str(exc.value)
    assert rb_db.sha256_file(live) == before


def test_side_problems_unit():
    cols = ["ID", "MyTagID", "ContentID", "TrackNo", "rb_local_usn", "updated_at"]
    before = {"djmdSongMyTag": (cols, [("a", "9", "1", 1, 5, "t"), ("b", "9", "2", 1, 5, "t")])}
    moved = {"djmdSongMyTag": (cols, [("b", "9", "2", 1, 5, "t"), ("a", "9", "3", 1, 6, "u")])}
    listed = [{"type": "mytag_move", "row_id": "a"}]
    assert rb_db.side_problems(before, moved, listed) == []
    assert rb_db.side_problems(before, moved, []) != []  # not listed: must be identical
    gone = {"djmdSongMyTag": (cols, [("a", "9", "3", 1, 6, "u")])}
    assert rb_db.side_problems(before, gone, listed) != []  # never removed
    other = {"djmdSongMyTag": (cols, [("a", "8", "3", 1, 6, "u"), ("b", "9", "2", 1, 5, "t")])}
    assert rb_db.side_problems(before, other, listed) != []  # a listed row's tag never changes
    dup = {"djmdSongMyTag": (cols, [(None, "9", "1", 1, 5, "t"), (None, "9", "2", 1, 5, "t")])}
    dup2 = {"djmdSongMyTag": (cols, [(None, "9", "1", 1, 5, "t"), (None, "9", "7", 1, 5, "t")])}
    assert rb_db.side_problems(dup, dup2, listed) != []  # rows with no ID are compared too


# --- what a plan may ask ------------------------------------------------------------------------------
def test_tags_and_history_move_only_from_a_copy_this_run_sets_aside(lib, live, runs):
    keep = str(lib / KEEP)
    before = rb_db.sha256_file(live)
    for edit in (MoveMyTags(str(lib / "House/other.mp3"), keep), MoveHistory(str(lib / "House/other.mp3"), keep)):
        plan = Plan(library_root=lib, actions=[], rekordbox_db=True, rb_edits=[edit_to_dict(edit)])
        with pytest.raises(EngineError, match="only from a copy this run sets aside"):
            _apply(plan, runs, live)
    plan = _plan(lib)
    plan.rb_edits.append(edit_to_dict(MoveMyTags(str(lib / ASIDE), str(lib / "nothing.mp3"))))
    with pytest.raises(EngineError, match="must be a file in your library"):
        _apply(plan, runs, live)
    assert rb_db.sha256_file(live) == before and (lib / COPY).exists()


def test_rehearsal_names_the_copy_that_stays_as_edit_6_does(lib, live):
    """With two rows on the copy that stays, edits 8 and 9 use the one edit 6 would (cues first)."""
    add_track(live, "11", str(lib / "HOUSE/keep.mp3"))
    sql(live, "UPDATE djmdCue SET ContentID = '11' WHERE ContentID = '10'")
    recs = rb_db.rehearse(live, [MoveMyTags(str(lib / COPY), str(lib / KEEP)),
                                 MoveHistory(str(lib / COPY), str(lib / KEEP))])
    assert recs and {r["keeper_id"] for r in recs} == {"11"}
    assert all("entry 11 was used: it has cues" in r["keeper_choice"] for r in recs)
    # row 11 has no tags: 900 (m2), 901 (m3) and 902 (m5) move; 901 of 21 (m4) stays
    assert sorted(r["row_id"] for r in recs if r["type"] == "mytag_move") == ["m2", "m3", "m5"]


# --- journal and words -------------------------------------------------------------------------------
def test_the_journal_round_trips_the_new_records(tmp_path, lib, live, runs):
    j = _apply(_plan(lib), runs, live)
    again = load_journal(j.run_dir)
    assert again.rekordbox_db["edits"] == j.rekordbox_db["edits"]
    u = _undo(j, runs, live, lib)
    assert load_journal(u.run_dir).rekordbox_db["undos"][-1]["reversals"] == u.rekordbox_db["undos"][-1]["reversals"]
    hold = Action(HOLD, tmp_path / "dl" / "a.mp3", tmp_path / "h" / "r" / "a.mp3", "x", holding=tmp_path / "h",
                  library_copy=lib / KEEP, proof={"src": {"size": 1}, "library_copy": {"size": 1}})
    jj = Journal(run_id="r", library_root=lib, actions=[JournalAction(hold)], run_dir=tmp_path / "jr",
                 rekordbox_db={"edits": j.rekordbox_db["edits"]})
    write_journal(jj)
    back = load_journal(tmp_path / "jr")
    assert back.actions[0].action == hold and back.actions[0].action.proof == hold.proof
    assert json.loads((tmp_path / "jr" / "journal.json").read_text())["actions"][0]["library_copy"] == str(lib / KEEP)


def test_the_edits_command_says_each_new_edit_in_plain_words(lib, live):
    recs = rb_db.rehearse(live, [MoveMyTags(str(lib / COPY), str(lib / KEEP)),
                                 MoveHistory(str(lib / COPY), str(lib / KEEP))])
    words = [_describe_edit(r) for r in recs]
    assert "My Tag 901: from track 20 to track 10" in words
    assert "history entry (list 801): from track 20 to track 10" in words
    assert _describe_edit({"type": "repoint", "playlist_id": "7", "track_no": 2, "dropped_id": "20",
                           "keeper_id": "10", "mode": "removed"}).startswith("playlist 7, place 2: track 20 -> track 10")
    assert "add the plays of tracks 20, 21 (5) to track 10" in _describe_edit(
        {"type": "merge_stats", "dropped_ids": ["20", "21"], "plays_added": 5, "keeper_id": "10", "old_rating": 2,
         "merged_rating": 5})
