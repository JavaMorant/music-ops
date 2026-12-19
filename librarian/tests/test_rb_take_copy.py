"""Writer edit 10 (W14.10): a cleared copy's entry takes the library copy, with edits 6 to 9
for that pair, its proof, its inverse whole and partial, on the DDL-built test database
through the engine, as the New music page's "clear from Downloads" uses it (window L2).

The Downloads copy A has the entry he uses (row 2: a hot cue, his playlist "Fresh", a
history entry, blank Genre). His library copy B has a bare entry (row 1: a My Tag, his
filing Genre, its genre playlist House, a history entry). Same bytes, same size. Made-up
files and rows only; the proofs are made by hand, as the next builder's audio check would."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, GENRES_FOLDER, HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_track, build_db,
    fake_probes, ins, make_file, sql,
)

from librarian import rb_db, rb_run
from librarian.cli import _describe_edit
from librarian.engine import EngineError, PartialApplyError, apply_plan, undo_run
from librarian.journal import APPLIED, UNDONE, list_runs, new_run_id
from librarian.model import HOLD, PROOF_FILES, QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MoveHistory, MoveMyTags, MovePlaces, RbError, TakeLibraryCopy, edit_to_dict

NAME = "Ana Sol - Glow.mp3"


def frames(n: int, fill: int = 0) -> bytes:
    """Bare MPEG audio (MPEG-2.5 Layer III, 8 kbps, 8 kHz: 72-byte frames), so the engine's own
    audio check finds the audio is the whole file."""
    return (bytes([0xFF, 0xE3, 0x18, 0xC4]) + bytes([fill]) * 68) * n


AUDIO = frames(15)  # 1080 bytes
OTHER_SAME_SIZE = frames(15, fill=1)  # other audio, the same size
FRESH = "610"


def proof_of(first: Path, second: Path, **over) -> dict:
    """By hand: what the audio check gives for two files whose audio is all of them."""
    out = {}
    for key, p in zip(PROOF_FILES, (first, second)):
        st = os.stat(p)
        out[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "audio_start": 0, "audio_length": st.st_size,
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    for key, fields in over.items():
        out[key].update(fields)
    return out


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "SSD" / "Library"
    make_file(root / "House" / NAME, AUDIO)
    make_file(root / "House" / "Rio - Other.mp3", b"other" * 50)
    return root


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    d = tmp_path / "home" / "Downloads"
    make_file(d / NAME, AUDIO)
    return d


@pytest.fixture
def holding(tmp_path: Path) -> Path:
    return tmp_path / "home" / "Music" / "Librarian holding"


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


@pytest.fixture
def live(tmp_path: Path, lib: Path, dl: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", str(lib / "House" / NAME), genre=HOUSE_GENRE, plays=2, rating=1)   # B: the library copy
    add_track(db, "2", str(dl / NAME), plays=3, rating=4)                                 # A: the one he uses
    add_track(db, "3", str(lib / "House" / "Rio - Other.mp3"), genre=HOUSE_GENRE)
    c = sqlite3.connect(db)
    ins(c, "djmdPlaylist", ID=FRESH, Seq=2, Name="Fresh", Attribute=0, ParentID=GENRES_FOLDER, UUID="u-610",
        rb_local_usn=6)
    ins(c, "djmdCue", ID="cue-2", ContentID="2", InMsec=1200, Kind=1, Comment="1.1Bars", UUID="u-q2", rb_local_usn=70)
    ins(c, "djmdSongMyTag", ID="mt-1", MyTagID="900", ContentID="1", TrackNo=1, UUID="u-mt1", rb_local_usn=71)
    ins(c, "djmdSongHistory", ID="h-1", HistoryID="800", ContentID="1", TrackNo=1, UUID="u-h1", rb_local_usn=72)
    ins(c, "djmdSongHistory", ID="h-2", HistoryID="801", ContentID="2", TrackNo=1, UUID="u-h2", rb_local_usn=72)
    c.commit()
    c.close()
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    add_entry(db, HOUSE_PLAYLIST, "2", 2)
    add_entry(db, HOUSE_PLAYLIST, "3", 3)
    add_entry(db, FRESH, "2", 1)
    return db


def _hold(dl: Path, lib: Path, holding: Path, rid: str, **proof) -> Action:
    a, b = dl / NAME, lib / "House" / NAME
    return Action(HOLD, a, holding / rid / NAME, "you already have it", holding=holding, library_copy=b,
                  proof=proof_of(a, b, **proof))


def _plan(dl, lib, holding, rid, *, edits=True, **proof) -> Plan:
    a = _hold(dl, lib, holding, rid, **proof)
    keep, h = str(a.library_copy), str(a.dest)
    six_to_nine = [MovePlaces(h, keep), MergeStats([h], keep), MoveMyTags(h, keep), MoveHistory(h, keep)]
    return Plan(library_root=lib, actions=[a], rekordbox_db=True,
                rb_edits=[edit_to_dict(e) for e in six_to_nine] if edits else None)


def _apply(plan, runs, live, rid, **kw):
    return apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes(), run_id=rid, **kw)


def _undo(rid, runs, live, lib):
    return undo_run(rid, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())


def state(live: Path) -> dict:
    """Everything the tests compare, from one snapshot."""
    with rb_db.snapshot(live) as snap:
        q = lambda s: sorted(tuple(r) for r in snap.query(s))  # noqa: E731
        return {"rows": q("SELECT ID, FolderPath, FileNameL, GenreID, DJPlayCount, Rating FROM djmdContent"),
                "entries": q("SELECT ID, PlaylistID, ContentID, TrackNo FROM djmdSongPlaylist"),
                "tags": q("SELECT ID, MyTagID, ContentID, TrackNo FROM djmdSongMyTag"),
                "history": q("SELECT ID, HistoryID, ContentID, TrackNo FROM djmdSongHistory"),
                "cues": q("SELECT * FROM djmdCue")}


def _row(st: dict, cid: str) -> tuple:
    return next(r for r in st["rows"] if r[0] == cid)


def _dead(live: Path) -> list:
    return [r for r in state(live)["rows"] if not os.path.exists(r[1])]


# --- applying ------------------------------------------------------------------------------------
def test_the_entry_he_uses_takes_the_library_copy_with_everything_on_it(lib, dl, holding, runs, live):
    rid = new_run_id()
    before = state(live)
    j = _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    assert j.status == APPLIED and j.rekordbox_db["outcome"] == "swapped"
    a, b, h = dl / NAME, lib / "House" / NAME, holding / rid / NAME
    assert not a.exists() and h.read_bytes() == AUDIO and b.read_bytes() == AUDIO  # the run never moves B
    st = state(live)
    assert _row(st, "2") == ("2", str(b), NAME, HOUSE_GENRE, 5, 4)  # on B, with B's Genre, plays 3 + 2, rating 4
    assert _row(st, "1")[:3] == ("1", str(h), NAME)                  # the spare entry follows the file to holding
    assert ("e-501-1", HOUSE_PLAYLIST, "1", 1) not in st["entries"]  # House held row 2 already: removed
    assert sorted(e[2:] for e in st["entries"] if e[1] == HOUSE_PLAYLIST) == [("2", 1), ("3", 2)]
    assert [e[2:] for e in st["entries"] if e[1] == FRESH] == [("2", 1)]
    assert st["tags"] == [("mt-1", "900", "2", 1)]
    assert st["history"] == [("h-1", "800", "2", 1), ("h-2", "801", "2", 1)]
    assert st["cues"] == before["cues"]  # the cue stays with its entry, and the entry changed file
    assert not _dead(live)
    types = [r["type"] for r in j.rekordbox_db["edits"]]
    assert types[0] == "take_library_copy" and "relink" not in types  # edit 10 IS the file's relink
    assert {"repoint", "merge_stats", "mytag_move", "history_move"} <= set(types)
    ten = j.rekordbox_db["edits"][0]
    assert (ten["moved_id"], ten["spare_ids"], ten["old_genre_id"], ten["new_genre_id"]) == ("2", ["1"], None, HOUSE_GENRE)
    assert (ten["old_path"], ten["new_path"], ten["library_copy"]) == (str(a), str(h), str(b))
    assert [(r["id"], r["old_folder_path"], r["new_folder_path"]) for r in ten["rows"]] == [
        ("2", str(a), str(b)), ("1", str(b), str(h))]
    assert all(r["keeper_id"] == "2" and r["dropped_id"] == "1" for r in j.rekordbox_db["edits"][1:])
    saved = json.loads((j.run_dir / "journal.json").read_text())["actions"][0]
    assert saved["library_copy"] == str(b) and saved["proof"]["src"]["sha256"] == hashlib.sha256(AUDIO).hexdigest()


def test_undo_straight_after_puts_all_of_it_back(lib, dl, holding, runs, live):
    rid = new_run_id()
    before = state(live)
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    u = _undo(rid, runs, live, lib)
    assert u.status == UNDONE and u.rekordbox_db["undos"][-1]["outcome"] == "swapped"
    assert (dl / NAME).read_bytes() == AUDIO and not (holding / rid / NAME).exists()
    assert state(live) == before
    rev = u.rekordbox_db["undos"][-1]["reversals"]
    relinks = [r for r in rev if r["type"] == "relink_rows"]
    assert len(relinks) == 1 and {r["id"] for r in relinks[0]["rows"]} == {"1", "2"}  # one reversal, whole
    f = u.undo_report["files"][0]
    assert f["back"] and f["library_copy"] == str(lib / "House" / NAME)
    with pytest.raises(EngineError, match="already been undone"):
        _undo(rid, runs, live, lib)


def test_with_no_entry_on_the_library_copy_the_entry_simply_moves_onto_it(lib, dl, holding, runs, live):
    sql(live, "DELETE FROM djmdContent WHERE ID = '1'")
    sql(live, "DELETE FROM djmdSongPlaylist WHERE ContentID = '1'")
    before = state(live)
    rid = new_run_id()
    j = _apply(_plan(dl, lib, holding, rid, edits=False), runs, live, rid)
    ten = j.rekordbox_db["edits"][0]
    assert ten["spare_ids"] == [] and ten["old_genre_id"] == ten["new_genre_id"] is None
    assert _row(state(live), "2")[1] == str(lib / "House" / NAME) and not _dead(live)
    _undo(rid, runs, live, lib)
    assert state(live) == before and (dl / NAME).exists()


# --- the inverse, partial ------------------------------------------------------------------------
@pytest.mark.parametrize("after", ["holding emptied", "old place taken"])
def test_a_cleared_file_not_coming_back_leaves_the_entry_he_uses_on_the_library_copy(lib, dl, holding, runs,
                                                                                    live, after):
    rid = new_run_id()
    j = _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    applied = state(live)
    if after == "holding emptied":
        (holding / rid / NAME).unlink()  # what the result tells him he may do
    else:
        make_file(dl / NAME, b"downloaded again")
    u = _undo(rid, runs, live, lib)
    assert u.status == UNDONE and state(live) == applied  # none of this file's edits 6 to 10 is reversed
    left = u.rekordbox_db["undos"][-1]["undo_plan"]["left_alone"]
    said = [line for line in left if "the Rekordbox entry you use stays on your library copy" in line]
    assert len(said) == 1 and not any("stay with your library copy" in line for line in left), left
    f = u.undo_report["files"][0]
    assert not f["back"] and f["entry_on_library_copy"] and f["rb_kept"] and f["reason"] in ("gone", "taken")
    assert _row(state(live), "2")[1] == str(lib / "House" / NAME) and os.path.exists(_row(state(live), "2")[1])
    with pytest.raises(EngineError, match="already been undone"):
        _undo(rid, runs, live, lib)


def test_a_spare_entry_deleted_since_does_not_stop_the_file_going_back(lib, dl, holding, runs, live):
    rid = new_run_id()
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    sql(live, "DELETE FROM djmdContent WHERE ID = '1'")
    u = _undo(rid, runs, live, lib)
    st = state(live)
    assert u.status == UNDONE and (dl / NAME).exists() and not (holding / rid / NAME).exists()
    assert _row(st, "2") == ("2", str(dl / NAME), NAME, None, 5, 4)  # back, genre back; row 1's plays stay (W13a)
    assert st["tags"] == [("mt-1", "900", "2", 1)] and ("h-1", "800", "2", 1) in st["history"]  # they stay
    notes = " ".join(u.undo_notes)
    assert 'The entry of "Ana Sol - Glow.mp3" was deleted in Rekordbox since the run' in notes
    assert not _dead(live)


def test_the_undo_notes_name_my_tags_and_history_lists_and_say_each_thing_once(lib, dl, holding, runs, live):
    """G10: a My Tag or a history entry is named by its tag or its history list, never by a
    database ID, and a sentence that would repeat (one per history entry) is said once."""
    import sqlite3

    c = sqlite3.connect(live)
    ins(c, "djmdMyTag", ID="900", Seq=1, Name="Peak time", Attribute=0, ParentID="root", UUID="u-t900",
        rb_local_usn=1)
    ins(c, "djmdHistory", ID="800", Seq=1, Name="Friday set", Attribute=0, ParentID="root", UUID="u-hl800",
        rb_local_usn=1)
    ins(c, "djmdSongHistory", ID="h-1c", HistoryID="801", ContentID="1", TrackNo=2, UUID="u-h1c", rb_local_usn=72)
    c.commit()
    c.close()
    rid = new_run_id()
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    sql(live, "DELETE FROM djmdSongMyTag WHERE ID = 'mt-1'")
    sql(live, "UPDATE djmdSongHistory SET ContentID = '3' WHERE ID = 'h-1'")
    notes = _undo(rid, runs, live, lib).undo_notes
    assert 'The My Tag "Peak time" that the run moved was removed in Rekordbox since the run.' in notes
    assert ('An entry of the history list "Friday set" that the run moved was changed in Rekordbox since the run.'
            in notes)
    assert not any(x in n for n in notes for x in ("mt-1", "h-1"))
    rid = new_run_id()  # again, and the spare entry (with two history entries) deleted since
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    sql(live, "DELETE FROM djmdContent WHERE ID = '1'")
    notes = _undo(rid, runs, live, lib).undo_notes
    said = [n for n in notes if "its history entry stays" in n or "its history entries stay" in n]
    assert len(said) == 1 and len(notes) == len(set(notes))


def test_the_moved_entry_deleted_since_does_not_stop_the_file_going_back(lib, dl, holding, runs, live):
    rid = new_run_id()
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    sql(live, "DELETE FROM djmdContent WHERE ID = '2'")
    u = _undo(rid, runs, live, lib)
    st = state(live)
    assert u.status == UNDONE and (dl / NAME).exists()
    assert _row(st, "1")[:2] == ("1", str(lib / "House" / NAME)) and not _dead(live)


def test_a_path_he_changed_since_keeps_the_file_and_all_of_its_edits(lib, dl, holding, runs, live):
    rid = new_run_id()
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    sql(live, "UPDATE djmdContent SET FolderPath = ? WHERE ID = '2'", (str(lib / "House" / "Rio - Other.mp3"),))
    applied = state(live)
    u = _undo(rid, runs, live, lib)
    assert u.status == UNDONE and state(live) == applied and (holding / rid / NAME).exists()
    left = " ".join(u.rekordbox_db["undos"][-1]["undo_plan"]["left_alone"])
    assert "now points at another file" in left and "the Rekordbox entry you use stays" in left


def test_a_genre_he_changed_since_is_left_alone_and_the_rest_goes_back(lib, dl, holding, runs, live):
    rid = new_run_id()
    before = state(live)
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    sql(live, "UPDATE djmdContent SET GenreID = '77' WHERE ID = '2'")
    u = _undo(rid, runs, live, lib)
    st = state(live)
    assert _row(st, "2") == ("2", str(dl / NAME), NAME, "77", 3, 4)
    assert st["entries"] == before["entries"] and st["tags"] == before["tags"]
    assert 'The genre of "Ana Sol - Glow.mp3" stays as it is' in " ".join(u.undo_notes)


def test_the_library_copy_gone_keeps_the_file_and_never_refuses_for_good(tmp_path, lib, dl, holding, runs, live):
    rid = new_run_id()
    _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    b = lib / "House" / NAME
    b.rename(tmp_path / "away.mp3")  # he removed his library copy
    applied = state(live)
    u = _undo(rid, runs, live, lib)
    assert u.status == UNDONE and state(live) == applied and (holding / rid / NAME).exists()
    assert u.rekordbox_db["undos"][-1]["undo_plan"]["kept_why"] == [[str(holding / rid / NAME), "library_copy_gone"]]
    assert u.undo_report["files"][0]["reason"] == "library_copy_gone"
    with pytest.raises(EngineError, match="already been undone"):
        _undo(rid, runs, live, lib)


# --- the proof, and what the writer refuses ----------------------------------------------------------
@pytest.mark.parametrize("how,match", [
    ("hash", "do not hold the same audio"),
    ("start", "do not hold the same audio"),
    ("length", "do not hold the same audio"),
    ("touched", "has changed since it was compared"),
    ("grown", "has changed since it was compared"),
    ("incomplete", "is incomplete"),
    ("unusable", "is not usable"),
    ("outside", "is not in your library"),
])
def test_a_refused_proof_changes_nothing(tmp_path, lib, dl, holding, runs, live, how, match):
    rid = new_run_id()
    b = lib / "House" / NAME
    over = {"hash": {"library_copy": {"sha256": "0" * 64}}, "start": {"src": {"audio_start": 4, "audio_length": 1076}},
            "length": {"library_copy": {"audio_length": 1000}}, "unusable": {"src": {"sha256": None}}}.get(how, {})
    plan = _plan(dl, lib, holding, rid, **over)
    a = plan.actions[0]
    if how == "touched":
        os.utime(b, ns=(1, 1))
    elif how == "grown":
        make_file(dl / NAME, AUDIO + b"more")
    elif how == "incomplete":
        a = Action(HOLD, a.src, a.dest, a.reason, holding=holding, library_copy=b, proof={"src": a.proof["src"]})
    elif how == "outside":
        other = make_file(tmp_path / "elsewhere" / NAME, AUDIO)
        a = Action(HOLD, a.src, a.dest, a.reason, holding=holding, library_copy=other, proof=proof_of(a.src, other))
    plan = Plan(library_root=lib, actions=[a], rekordbox_db=True, rb_edits=plan.rb_edits)
    before, files = rb_db.sha256_file(live), sorted(p.name for p in dl.iterdir())
    with pytest.raises(EngineError, match=match):
        _apply(plan, runs, live, rid)
    assert rb_db.sha256_file(live) == before and sorted(p.name for p in dl.iterdir()) == files
    assert list_runs(runs) == [] and not (runs / rid).exists()


def test_a_proof_that_lies_about_the_audio_is_refused_and_changes_nothing(lib, dl, holding, runs, live):
    """W14.10 and W14.10a: only the same audio at the same place. A plan made by hand
    (``librarian apply`` takes any plan file) whose proof gives the library copy A's hash,
    with its true size and time, while the library copy holds other audio of the same size
    (both are real MPEG audio the engine can read): the engine works the audio out itself
    and refuses, with nothing changed, no run folder and no backup left."""
    rid = new_run_id()
    b = make_file(lib / "House" / NAME, OTHER_SAME_SIZE)
    assert len(OTHER_SAME_SIZE) == len(AUDIO) and OTHER_SAME_SIZE != AUDIO
    plan = _plan(dl, lib, holding, rid)
    plan.actions[0].proof["library_copy"]["sha256"] = plan.actions[0].proof["src"]["sha256"]
    before, files = rb_db.sha256_file(live), sorted(p.name for p in dl.iterdir())
    with pytest.raises(EngineError, match=f"The audio of {NAME} in House is not the audio that was compared"):
        _apply(plan, runs, live, rid)
    assert rb_db.sha256_file(live) == before and sorted(p.name for p in dl.iterdir()) == files
    assert b.read_bytes() == OTHER_SAME_SIZE and list_runs(runs) == [] and not (runs / rid).exists()
    assert not runs.exists() or not list(runs.iterdir())  # no run folder, no backup of any kind
    assert not holding.exists()
    assert sorted(p.name for p in live.parent.iterdir()) == sorted(["master.db", "masterPlaylists6.xml"])


def test_the_engine_proves_the_audio_with_the_core_not_the_window():
    """W14.10a: ``audio_identity`` lives in the core; the window keeps a thin import of the
    very same function, and the engine imports nothing from the window package."""
    import inspect

    from librarian import audioid, engine
    from librarian.window import audioid as window_audioid

    assert window_audioid.audio_identity is audioid.audio_identity and window_audioid.same_audio is audioid.same_audio
    assert engine.audio_identity is audioid.audio_identity
    assert "window" not in "".join(line for line in inspect.getsource(engine).splitlines(True)
                                   if line.lstrip().startswith(("import ", "from ")))


def test_a_file_whose_audio_cannot_be_worked_out_is_refused(lib, dl, holding, runs, live):
    """A proof for a file the engine cannot read as audio is never trusted ("cannot tell")."""
    rid = new_run_id()
    junk = b"not audio at all" * 60
    make_file(lib / "House" / NAME, junk)
    make_file(dl / NAME, junk)
    before = rb_db.sha256_file(live)
    with pytest.raises(EngineError, match=f"The audio of {NAME} in Downloads cannot be worked out now"):
        _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    assert rb_db.sha256_file(live) == before and (dl / NAME).exists() and not (runs / rid).exists()


def test_a_library_copy_rewritten_after_the_proof_check_is_refused(monkeypatch, lib, dl, holding, runs, live):
    """The reviewer's case: another program rewrites the library copy (same size, other
    audio) just after the plan's proof is checked. The engine's own audio check comes after,
    under the lock, before anything is made."""
    from librarian import engine

    rid = new_run_id()
    b = lib / "House" / NAME
    real = engine._preflight_hold

    def late(action, root):
        real(action, root)
        b.write_bytes(OTHER_SAME_SIZE)

    monkeypatch.setattr(engine, "_preflight_hold", late)
    before = rb_db.sha256_file(live)
    with pytest.raises(EngineError, match="is not the audio that was compared"):
        _apply(_plan(dl, lib, holding, rid), runs, live, rid)
    assert rb_db.sha256_file(live) == before and (dl / NAME).exists() and not (runs / rid).exists()


def test_a_library_copy_rewritten_while_the_files_move_is_never_swapped(lib, dl, holding, runs, live):
    """A same-size rewrite after the engine's audio check, while the run's files move: the
    size and time of both files are checked against the proof again just before verify and
    the swap, so Rekordbox is not changed, and Undo puts the file back (W9)."""
    rid = new_run_id()
    b = lib / "House" / NAME
    plan = _plan(dl, lib, holding, rid)
    was = plan.actions[0].proof["library_copy"]["mtime_ns"]
    before = rb_db.sha256_file(live)

    def progress(done, total, label):
        b.write_bytes(OTHER_SAME_SIZE)
        os.utime(b, ns=(was, was + 1_000_000_000))

    with pytest.raises(PartialApplyError, match=f"{NAME} in House changed while the run was working"):
        _apply(plan, runs, live, rid, progress=progress)
    assert rb_db.sha256_file(live) == before and (holding / rid / NAME).exists()
    u = _undo(rid, runs, live, lib)
    assert u.status == UNDONE and (dl / NAME).read_bytes() == AUDIO and rb_db.sha256_file(live) == before


def test_the_writer_refuses_two_files_of_different_sizes_at_rehearsal(lib, dl, holding, live):
    make_file(lib / "House" / NAME, AUDIO + b"x")
    with pytest.raises(RbError, match="not the same size"):
        rb_db.rehearse(live, [TakeLibraryCopy(str(dl / NAME), str(holding / "r" / NAME), str(lib / "House" / NAME))])


def test_the_writer_refuses_two_entries_on_either_copy(lib, dl, holding, live):
    edit = TakeLibraryCopy(str(dl / NAME), str(holding / "r" / NAME), str(lib / "House" / NAME))
    add_track(live, "8", str(lib / "HOUSE" / NAME))
    with pytest.raises(RbError, match="has 2 Rekordbox entries; another entry can take it only when it has one"):
        rb_db.rehearse(live, [edit])
    sql(live, "DELETE FROM djmdContent WHERE ID = '8'")
    add_track(live, "9", str(dl).replace("Downloads", "DOWNLOADS") + "/" + NAME)
    with pytest.raises(RbError, match="has 2 Rekordbox entries; its entry can take your library copy only when"):
        rb_db.rehearse(live, [edit])
    sql(live, "DELETE FROM djmdContent WHERE ID IN ('9', '2')")
    with pytest.raises(RbError, match="has 0 Rekordbox entries"):
        rb_db.rehearse(live, [edit])


def test_what_a_plan_may_not_ask(tmp_path, lib, dl, holding, runs, live):
    rid = new_run_id()
    a = _hold(dl, lib, holding, rid)
    b = lib / "House" / NAME
    second = make_file(dl / "Sub" / NAME, AUDIO)
    two = Action(HOLD, second, holding / rid / f"{Path(NAME).stem} (2).mp3", "x", holding=holding, library_copy=b,
                 proof=proof_of(second, b))
    moved = Action(QUARANTINE, b, lib / "_quarantine" / NAME, "x")
    before = rb_db.sha256_file(live)
    for actions, match in (([a, two], "can take only one other copy's Rekordbox entry"),
                           ([a, moved], "is moved by this run")):
        with pytest.raises(EngineError, match=match):
            _apply(Plan(library_root=lib, actions=actions, rekordbox_db=True), runs, live, new_run_id())
    plan = Plan(library_root=lib, actions=[a], rekordbox_db=True,
                rb_edits=[edit_to_dict(TakeLibraryCopy(str(a.src), str(a.dest), str(b)))])
    with pytest.raises(EngineError, match="has type 'take_library_copy'"):
        _apply(plan, runs, live, new_run_id())
    assert rb_db.sha256_file(live) == before and (dl / NAME).exists()
    with pytest.raises(ValueError, match="only a hold names a library copy"):
        Action(QUARANTINE, b, lib / "x.mp3", "x", library_copy=b, proof={})
    with pytest.raises(ValueError, match="only a hold names a library copy"):
        Action(HOLD, a.src, a.dest, "x", holding=holding, library_copy=b)


def test_the_library_copy_vanishing_mid_run_fails_verify_and_changes_nothing(tmp_path, lib, dl, holding, runs, live):
    """W8, added: every row an edit 10 touched points at a file that exists, or no swap."""
    rid = new_run_id()
    b = lib / "House" / NAME
    before = rb_db.sha256_file(live)

    def progress(done, total, label):
        b.rename(tmp_path / "away.mp3")

    with pytest.raises(PartialApplyError, match="does not exist on disk"):
        _apply(_plan(dl, lib, holding, rid), runs, live, rid, progress=progress)
    assert rb_db.sha256_file(live) == before
    (tmp_path / "away.mp3").rename(b)
    u = _undo(rid, runs, live, lib)
    assert u.status == UNDONE and (dl / NAME).exists() and rb_db.sha256_file(live) == before


def test_the_rehearsal_and_the_edits_command_say_it_in_plain_words(lib, dl, holding, live):
    rid = new_run_id()
    recs = rb_run.preview(_plan(dl, lib, holding, rid), live)
    words = _describe_edit(recs[0])
    assert words.startswith(f"track 2 (at {dl / NAME}) moves onto your library copy {lib / 'House' / NAME}")
    assert f"its old entry 1 follows the cleared file to {holding / rid / NAME}" in words
    assert words.endswith("it takes the library copy's genre")
    assert (dl / NAME).exists() and not (holding / rid).exists()  # a rehearsal changes nothing
