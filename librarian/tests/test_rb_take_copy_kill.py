"""The kill harness for edit 10 (writer rulings W16 as added, W10, W13): one run holds an
edit 10 (a cleared Downloads copy whose entry takes the library copy), edits 6 to 9 for
that pair, the HOLD itself and one COPY-IN of another file Rekordbox knows. The process
"dies" just before, or just after, each journal write of the apply and of the undo; once
dead it writes nothing more. Then the next commands settle the run and undo it until it
says it is already undone. Every time: no row points at a missing file, no playlist
entry, My Tag or history row is lost or doubled, no cue row changed, and every file is
where the undo's report says (here: all back where they were).

Made-up files and rows on the DDL-built test database; the proof is made by hand."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, GENRES_FOLDER, HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_track, build_db,
    fake_probes, ins, make_file,
)
from test_rb_take_copy import AUDIO, NAME, proof_of, state

from librarian import engine, rb_db, rb_run
from librarian.engine import EngineError, apply_plan, undo_run
from librarian.journal import UNDONE, load_journal
from librarian.model import COPY_IN, HOLD, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import MergeStats, MoveHistory, MoveMyTags, MovePlaces, edit_to_dict

RID = "20261218-130000-c0ffee"
OTHER = "Kaya - Two.mp3"
OTHER_AUDIO = b"another song" * 70


class Killed(BaseException):
    """The process died: no handler in the engine catches it."""


def paths(root: Path) -> dict:
    """Where everything of the run lives under ``root`` (also for the real-kill test's child)."""
    lib, dl = root / "SSD" / "Library", root / "home" / "Downloads"
    return {"lib": lib, "dl": dl, "holding": root / "home" / "Music" / "Librarian holding",
            "live": root / "rb" / "master.db", "runs": db_runs_dir(lib),
            "files": {str(dl / NAME): AUDIO, str(lib / "House" / NAME): AUDIO, str(dl / OTHER): OTHER_AUDIO}}


def plan_of(w: dict) -> Plan:
    """The run: the HOLD with its edit 10 (the proof made by hand), edits 6 to 9, a COPY-IN."""
    lib, dl, holding = w["lib"], w["dl"], w["holding"]
    a, b, d, h = dl / NAME, lib / "House" / NAME, dl / OTHER, holding / RID / NAME
    hold = Action(HOLD, a, h, "you already have it", holding=holding, library_copy=b, proof=proof_of(a, b))
    copy = Action(COPY_IN, d, lib / "Amapiano" / OTHER, "new music: Amapiano", holding=holding)
    edits = [MovePlaces(str(h), str(b)), MergeStats([str(h)], str(b)), MoveMyTags(str(h), str(b)),
             MoveHistory(str(h), str(b))]
    return Plan(library_root=lib, actions=[hold, copy], rekordbox_db=True, rb_edits=[edit_to_dict(e) for e in edits])


def world(root: Path) -> dict:
    w = paths(root)
    lib, dl = w["lib"], w["dl"]
    b = make_file(lib / "House" / NAME, AUDIO)
    make_file(lib / "House" / "Rio - Other.mp3", b"other" * 50)
    (lib / "Amapiano").mkdir()
    a = make_file(dl / NAME, AUDIO)
    d = make_file(dl / OTHER, OTHER_AUDIO)
    live = build_db(root / "rb", xml=True)
    assert live == w["live"]
    add_track(live, "1", str(b), genre=HOUSE_GENRE, plays=2, rating=1)
    add_track(live, "2", str(a), plays=3, rating=4)
    add_track(live, "3", str(lib / "House" / "Rio - Other.mp3"), genre=HOUSE_GENRE)
    add_track(live, "4", str(d), plays=1)
    c = sqlite3.connect(live)
    ins(c, "djmdPlaylist", ID="610", Seq=2, Name="Fresh", Attribute=0, ParentID=GENRES_FOLDER, UUID="u-610",
        rb_local_usn=6)
    for cid in ("2", "4"):
        ins(c, "djmdCue", ID=f"cue-{cid}", ContentID=cid, InMsec=1200, Kind=1, UUID=f"u-q{cid}", rb_local_usn=70)
    ins(c, "djmdSongMyTag", ID="mt-1", MyTagID="900", ContentID="1", TrackNo=1, UUID="u-mt1", rb_local_usn=71)
    ins(c, "djmdSongMyTag", ID="mt-4", MyTagID="900", ContentID="4", TrackNo=2, UUID="u-mt4", rb_local_usn=71)
    ins(c, "djmdSongHistory", ID="h-1", HistoryID="800", ContentID="1", TrackNo=1, UUID="u-h1", rb_local_usn=72)
    ins(c, "djmdSongHistory", ID="h-2", HistoryID="801", ContentID="2", TrackNo=1, UUID="u-h2", rb_local_usn=72)
    c.commit()
    c.close()
    for pid, cid, no in ((HOUSE_PLAYLIST, "1", 1), (HOUSE_PLAYLIST, "2", 2), (HOUSE_PLAYLIST, "3", 3),
                         ("610", "2", 1), ("610", "4", 2)):
        add_entry(live, pid, cid, no)
    w["plan"] = plan_of(w)
    return w


def _apply(w: dict):
    return apply_plan(w["plan"], w["runs"], rb_live=w["live"], rb_probes=fake_probes(), run_id=RID)


def _undo(w: dict):
    return undo_run(RID, w["runs"], library_root=w["lib"], rb_live=w["live"], rb_probes=fake_probes())


def _dying(monkeypatch, n: int, when: str) -> dict:
    """write_journal that kills the process at its n-th call (before or after writing);
    a dead process writes nothing more."""
    real, count = engine.write_journal, {"n": 0}

    def dying(journal):
        count["n"] += 1
        if count["n"] > n or (count["n"] == n and when == "before"):
            raise Killed()
        real(journal)
        if count["n"] == n:
            raise Killed()

    monkeypatch.setattr(engine, "write_journal", dying)
    monkeypatch.setattr(rb_run, "write_journal", dying)
    return count


def _counting(monkeypatch) -> dict:
    real, count = engine.write_journal, {"n": 0}

    def counting(journal):
        count["n"] += 1
        real(journal)

    monkeypatch.setattr(engine, "write_journal", counting)
    monkeypatch.setattr(rb_run, "write_journal", counting)
    return count


def _finish(w: dict) -> None:
    """The next commands: settle and undo until it says already undone."""
    for _ in range(4):
        try:
            _undo(w)
        except EngineError as exc:
            if "already been undone" in str(exc) or "no run found" in str(exc):
                return
            raise
    raise AssertionError("the undo never said it was finished")


def _check(w: dict, before: dict, label) -> None:
    st = state(w["live"])
    assert st == before, label  # every row, entry, My Tag, history row and cue as before: none lost or doubled
    assert not [r for r in st["rows"] if not os.path.exists(r[1])], label  # no row at a missing file
    for path, data in w["files"].items():
        assert Path(path).read_bytes() == data, (label, path)
    assert not (w["holding"] / RID / NAME).exists() and not (w["lib"] / "Amapiano" / OTHER).exists(), label
    assert not [n for n in os.listdir(w["live"].parent) if n.startswith(rb_db.SWAP_TMP_PREFIX)], label
    if (w["runs"] / RID / "journal.json").exists():
        j = load_journal(w["runs"] / RID)
        assert j.status == UNDONE, label
        report = j.undo_report
        for f in report["files"]:  # every file is where the report says
            assert f["back"] and Path(f["src"]).exists() and not Path(f["dest"]).exists(), (label, f)
            if f["kind"] == COPY_IN and f.get("undone"):
                assert Path(f["undone"]).read_bytes() == OTHER_AUDIO, (label, f)


def _total(tmp_path: Path, monkeypatch, phase: str) -> int:
    w = world(tmp_path / f"count-{phase}")
    if phase == "undo":
        _apply(w)
    count = _counting(monkeypatch)
    _apply(w) if phase == "apply" else _undo(w)
    monkeypatch.undo()
    return count["n"]


@pytest.mark.parametrize("phase", ["apply", "undo"])
def test_a_kill_at_every_journal_write_is_settled_and_undone_with_nothing_lost(tmp_path, monkeypatch, phase):
    total = _total(tmp_path, monkeypatch, phase)
    assert total >= (6 if phase == "apply" else 4)
    for n in range(1, total + 1):
        for when in ("before", "after"):
            label = (phase, when, n)
            w = world(tmp_path / f"{phase}-{when}-{n}")
            before = state(w["live"])
            if phase == "undo":
                _apply(w)
            _dying(monkeypatch, n, when)
            with pytest.raises((Killed, engine.DbSwapError)):  # (a death inside the swap is its own error)
                _apply(w) if phase == "apply" else _undo(w)
            monkeypatch.undo()
            _finish(w)
            _check(w, before, label)
