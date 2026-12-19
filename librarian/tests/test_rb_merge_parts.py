"""W13a (rb-writer rulings, version 5): edit 7 is reversed per copy.

Edit 7's journal record lists every going row it merged with that row's plays and rating
at the time ("parts"). An undo takes back from the row that stays only the plays of the
copies that come back; its rating goes back to the highest of its own old rating and the
ratings of the copies that stay aside, and only when he has not changed it since. A
record without "parts" (an older run) is reversed as before: all or nothing.

The numbers are the recheck's S4: the copy that stays has 2 plays and rating 1; the
copies set aside have 7, 1 and 4 plays. Made-up files and a test database."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, HOUSE_GENRE, add_track, build_db, fake_probes, make_file, sql,
)

from librarian import rb_db
from librarian.engine import apply_plan, undo_run
from librarian.journal import UNDONE
from librarian.model import QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, edit_to_dict

KEEP = "House/Ana - Song.mp3"
COPIES = {"A": ("Hip Hop/Ana - Song.mp3", "20", 7, 3), "B": ("Amapiano/Ana - Song.mp3", "30", 1, 5),
          "C": ("Gqom/Ana - Song.mp3", "40", 4, 0)}


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    lib = tmp_path / "SSD" / "Music"
    make_file(lib / KEEP, b"keep" * 30)
    for rel, *_ in COPIES.values():
        make_file(lib / rel, rel.encode() * 10)
    return lib


@pytest.fixture
def live(tmp_path: Path, lib: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "10", str(lib / KEEP), genre=HOUSE_GENRE, plays=2, rating=1)
    for rel, cid, plays, rating in COPIES.values():
        add_track(db, cid, str(lib / rel), plays=plays, rating=rating)
    return db


def _dest(lib: Path, key: str) -> Path:
    return lib / "_quarantine" / f"Ana - Song ({key}).mp3"


def _set_aside(lib: Path, live: Path, keys=("A", "B", "C")):
    acts = [Action(QUARANTINE, lib / COPIES[k][0], _dest(lib, k), "a true copy") for k in keys]
    plan = Plan(library_root=lib, actions=acts, rekordbox_db=True,
                rb_edits=[edit_to_dict(MergeStats([str(_dest(lib, k)) for k in keys], str(lib / KEEP)))])
    return apply_plan(plan, db_runs_dir(lib), rb_live=live, rb_probes=fake_probes())


def _undo(j, lib: Path, live: Path):
    return undo_run(j.run_id, db_runs_dir(lib), library_root=lib, rb_live=live, rb_probes=fake_probes())


def _stats(live: Path, cid: str = "10") -> tuple:
    with rb_db.snapshot(live) as snap:
        return tuple(snap.query("SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = ?", (cid,))[0])


def _stays_aside(lib: Path, key: str, how: str = "old place taken") -> None:
    if how == "old place taken":
        make_file(lib / COPIES[key][0], b"another file now here")
    else:
        _dest(lib, key).unlink()


def test_edit_7_records_each_going_rows_part(lib, live):
    j = _set_aside(lib, live)
    merge = next(r for r in j.rekordbox_db["edits"] if r["type"] == "merge_stats")
    assert merge["parts"] == [{"id": "20", "plays": 7, "rating": 3}, {"id": "30", "plays": 1, "rating": 5},
                              {"id": "40", "plays": 4, "rating": 0}]
    assert (merge["plays_added"], merge["old_plays"], merge["old_rating"], merge["merged_rating"]) == (12, 2, 1, 5)
    assert _stats(live) == (14, 5)


def test_every_copy_back_takes_back_every_play_and_the_rating(lib, live):
    j = _set_aside(lib, live)
    u = _undo(j, lib, live)
    assert u.status == UNDONE and _stats(live) == (2, 1)
    assert [_stats(live, COPIES[k][1]) for k in "ABC"] == [(7, 3), (1, 5), (4, 0)]


@pytest.mark.parametrize("stuck,expect", [
    ("B", (2 + 1, 5)),   # the copy rated 5 stays aside: its play and its rating stay with the copy that stays
    ("A", (2 + 7, 3)),   # the copy rated 3 stays aside: the rating goes back to 3, not to 1 nor 5
    ("C", (2 + 4, 1)),   # the copy rated 0 stays aside: the rating goes back to his own 1
])
def test_one_copy_that_cannot_come_back_keeps_only_its_own_part_on_the_copy_that_stays(lib, live, stuck, expect):
    j = _set_aside(lib, live)
    _stays_aside(lib, stuck)
    u = _undo(j, lib, live)
    assert u.status == UNDONE and _stats(live) == expect, u.undo_notes
    back = [k for k in "ABC" if k != stuck]
    assert all((lib / COPIES[k][0]).read_bytes() == COPIES[k][0].encode() * 10 for k in back)
    assert _dest(lib, stuck).exists()


def test_the_recheck_s4_layout_two_rows_on_the_copy_that_cannot_come_back(tmp_path, lib):
    """Copy (1) has one row (7 plays, rating 3); copy (2) has two rows (1 play rating 5, 4 plays
    rating 0). A file appears at copy (2)'s old place: copy (1) comes back and takes its 7 plays
    with it; copy (2)'s two rows leave 5 plays and their rating 5 on the copy that stays."""
    db = build_db(tmp_path / "rb2", xml=True)
    add_track(db, "1", str(lib / KEEP), genre=HOUSE_GENRE, plays=2, rating=1)
    add_track(db, "2", str(lib / COPIES["A"][0]), plays=7, rating=3)
    add_track(db, "3", str(lib / COPIES["B"][0]), plays=1, rating=5)
    add_track(db, "4", str(lib / COPIES["B"][0]).replace("Amapiano", "AMAPIANO"), plays=4, rating=0)
    j = _set_aside(lib, db, keys=("A", "B"))
    assert _stats(db, "1") == (14, 5)
    _stays_aside(lib, "B")
    u = _undo(j, lib, db)
    assert u.status == UNDONE and _stats(db, "1") == (2 + 1 + 4, 5)
    assert not any("stay with your library copy" in n and "Hip Hop" in n for n in u.undo_notes)


@pytest.mark.parametrize("how", ["old place taken", "set-aside folder emptied"])
def test_no_copy_back_leaves_every_part_with_the_copy_that_stays(lib, live, how):
    j = _set_aside(lib, live)
    for k in "ABC":
        _stays_aside(lib, k, how)
    u = _undo(j, lib, live)
    assert u.status == UNDONE and _stats(live) == (14, 5)


def test_a_rekordbox_session_since_plays_added_and_rating_kept(lib, live):
    """He played the copy that stays six more times: the plays of the copies that come back
    are still taken off (20 - 7 - 4 = 9), and the rating, untouched, goes back to 5."""
    j = _set_aside(lib, live)
    sql(live, "UPDATE djmdContent SET DJPlayCount = 20 WHERE ID = '10'")
    _stays_aside(lib, "B")
    _undo(j, lib, live)
    assert _stats(live) == (9, 5)


def test_a_rekordbox_session_since_rating_changed_and_plays_lowered_are_left_alone(lib, live):
    """Copy A (rating 3) stays aside, B and C come back: 1 + 4 plays would be taken off and the
    rating would go back to 3. He lowered the plays to 3 and rated it 4: both are left alone."""
    j = _set_aside(lib, live)
    sql(live, "UPDATE djmdContent SET DJPlayCount = 3, Rating = 4 WHERE ID = '10'")
    _stays_aside(lib, "A")
    u = _undo(j, lib, live)
    assert _stats(live) == (3, 4)
    notes = " ".join(u.undo_notes)
    assert "The play count of" in notes and "The rating of" in notes and "track 10" not in notes


def test_a_going_row_deleted_in_rekordbox_since_leaves_its_plays_with_the_row_that_stays(lib, live):
    """W13a as amended (18 Dec 09:44): every copy comes back, but he deleted copy B's entry
    (1 play, rating 5) in Rekordbox meanwhile. Its play stays with the row that stays
    (it no longer vanishes): only A's 7 and C's 4 are taken off, 14 - 11 = 3; the rating
    stays 5, the highest of his own 1 and the part that stays."""
    j = _set_aside(lib, live)
    sql(live, "DELETE FROM djmdContent WHERE ID = '30'")
    u = _undo(j, lib, live)
    assert u.status == UNDONE and _stats(live) == (3, 5)
    assert all((lib / COPIES[k][0]).exists() for k in "ABC")
    assert any("was deleted in Rekordbox since the run, so its plays stay with the copy that stays" in n
               and n.startswith('The entry of "') and "track" not in n.lower()
               for n in u.undo_notes), u.undo_notes


def _strip_parts(run_dir: Path) -> None:
    """An older run's journal: edit 7's record without "parts"."""
    p = run_dir / "journal.json"
    data = json.loads(p.read_text())
    for r in data["rekordbox_db"]["edits"]:
        r.pop("parts", None)
    p.write_text(json.dumps(data, indent=2))


@pytest.mark.parametrize("stuck,expect", [(None, (2, 1)), ("A", (14, 5))])
def test_a_record_without_parts_is_reversed_as_before(lib, live, stuck, expect):
    j = _set_aside(lib, live)
    _strip_parts(j.run_dir)
    if stuck:
        _stays_aside(lib, stuck)
    u = _undo(j, lib, live)
    assert u.status == UNDONE and _stats(live) == expect
