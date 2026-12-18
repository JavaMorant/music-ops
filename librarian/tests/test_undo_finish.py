"""U1 (window rulings, 18 Dec 2026): an interrupted undo is always finished by the next
one, with or without a Rekordbox library. "Recorded as done, the source is there and the
destination is gone: already put back" (W13) applies to file-only runs too.

Made-up files only; no Rekordbox library anywhere in this file."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from rb_testdb import make_file

from librarian import engine
from librarian.engine import EngineError, apply_plan, undo_run
from librarian.journal import DONE, REVERTED, UNDONE, load_journal
from librarian.model import HOLD, MOVE, QUARANTINE, Action, Plan
from librarian.paths import db_runs_dir

RID = "20261218-120000-abcdef"


class Killed(BaseException):
    """The process died: nothing after this point runs, no clean-up either."""


def _layout(tmp_path: Path, kind: str) -> dict:
    lib = tmp_path / "SSD" / "Music"
    make_file(lib / "House" / "Old Tune.mp3", b"old" * 40)
    dl = tmp_path / "home" / "Downloads"
    holding = tmp_path / "home" / "Music" / "Librarian holding"
    if kind == HOLD:
        srcs = [make_file(dl / "Lib Artist - Have It.mp3", b"have" * 50),
                make_file(dl / "New Artist - One.mp3", b"one" * 60),
                make_file(dl / "Sub" / "Kaya - Two.mp3", b"two" * 70)]
        acts = [Action(HOLD, s, holding / RID / s.name, "you already have it", holding=holding) for s in srcs]
    elif kind == QUARANTINE:
        srcs = [make_file(lib / "House" / "Ana - Song (1).mp3", b"s1" * 80),
                make_file(lib / "Hip Hop" / "Ana - Song.mp3", b"s2" * 90),
                make_file(lib / "Amapiano" / "Ana - Song.mp3", b"s3" * 99)]
        acts = [Action(QUARANTINE, s, lib / "_quarantine" / f"Ana - Song ({i}).mp3", "a true copy")
                for i, s in enumerate(srcs, 1)]
    else:
        srcs = [make_file(lib / "a.mp3", b"a" * 30), make_file(lib / "b.mp3", b"b" * 31)]
        acts = [Action(MOVE, s, lib / "moved" / s.name, "file it") for s in srcs]
    return {"lib": lib, "runs": db_runs_dir(lib), "srcs": srcs, "acts": acts,
            "data": {str(s): s.read_bytes() for s in srcs}}


def _apply(L: dict):
    j = apply_plan(Plan(library_root=L["lib"], actions=L["acts"], rekordbox_db=False), L["runs"], run_id=RID)
    assert j.rekordbox_db is None and all(a.status == DONE for a in j.actions)
    return j


def _all_back(L: dict) -> bool:
    return all(Path(p).is_file() and Path(p).read_bytes() == d for p, d in L["data"].items())


@pytest.mark.parametrize("kind", [HOLD, QUARANTINE, MOVE])
def test_an_undo_that_died_after_moving_a_file_back_is_finished_by_the_next(tmp_path, kind):
    """The recheck's probe S9: the undo moved the last file back (undo goes in reverse)
    and died before the journal said so. The next undo finishes; the one after that says
    it is already undone. Every original is back, byte for byte."""
    L = _layout(tmp_path, kind)
    _apply(L)
    last = L["acts"][-1]
    os.replace(last.dest, last.src)  # the dead undo's one move
    first = undo_run(RID, L["runs"], library_root=L["lib"])
    assert first.status == UNDONE and all(a.status == REVERTED for a in first.actions)
    assert first.undo_notes == []  # nothing stayed: no sentence about a file that cannot go back
    with pytest.raises(EngineError, match="already been undone"):
        undo_run(RID, L["runs"], library_root=L["lib"])
    assert _all_back(L)


def _count_writes(tmp_path: Path, kind: str, monkeypatch) -> int:
    L = _layout(tmp_path / "count", kind)
    _apply(L)
    n = {"n": 0}
    real = engine.write_journal

    def counting(journal):
        n["n"] += 1
        real(journal)

    monkeypatch.setattr(engine, "write_journal", counting)
    undo_run(RID, L["runs"], library_root=L["lib"])
    monkeypatch.undo()
    return n["n"]


@pytest.mark.parametrize("kind", [HOLD, QUARANTINE])
def test_a_kill_at_every_journal_write_of_a_file_only_undo_is_finished_by_the_next(tmp_path, kind, monkeypatch):
    """Kill the undo just before and just after each of its journal writes; then undo
    twice more. Every time it ends "already undone" with every file back."""
    total = _count_writes(tmp_path, kind, monkeypatch)
    assert total >= len(_layout(tmp_path / "probe", kind)["acts"]) + 1
    for n in range(1, total + 1):
        for when in ("before", "after"):
            L = _layout(tmp_path / f"{when}-{n}", kind)
            _apply(L)
            real = engine.write_journal
            count = {"n": 0}

            def dying(journal, n=n, when=when):
                count["n"] += 1
                if when == "before" and count["n"] == n:
                    raise Killed()
                real(journal)
                if when == "after" and count["n"] == n:
                    raise Killed()

            monkeypatch.setattr(engine, "write_journal", dying)
            with pytest.raises(Killed):
                undo_run(RID, L["runs"], library_root=L["lib"])
            monkeypatch.undo()
            try:  # finishes it, or it had been recorded as finished just before the kill
                undo_run(RID, L["runs"], library_root=L["lib"])
            except EngineError as exc:
                assert "already been undone" in str(exc), (kind, when, n, str(exc))
            with pytest.raises(EngineError, match="already been undone"):
                undo_run(RID, L["runs"], library_root=L["lib"])
            j = load_journal(L["runs"] / RID)
            assert j.status == UNDONE and all(a.status == REVERTED for a in j.actions), (kind, when, n)
            assert _all_back(L), (kind, when, n)
