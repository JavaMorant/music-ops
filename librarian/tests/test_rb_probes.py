"""The guard's probes never crash and never pass by accident (ruling "Probes never crash",
after the review of "nothing left behind"): while looking for Rekordbox among the running
programs, a program whose details cannot be read at that moment is skipped like one that
has just quit; when the list of programs itself cannot be read, the guard refuses with a
sentence in its usual form. A stand-in process list only: no test looks at this Mac's
programs through these stand-ins, and nothing is killed."""

from __future__ import annotations

import psutil
import pytest
from rb_testdb import build_db, fake_probes

from librarian import rb_db, rb_probes
from librarian.rb_probes import ProbeError


class Program:
    """A stand-in for ``psutil.Process``: ``broken`` makes reading its details fail the way
    a busy Mac can (access refused, a zombie, a plain OS error)."""

    def __init__(self, pid: int, name: str, *, files=(), broken: BaseException | None = None) -> None:
        self.pid, self._name, self._files, self._broken = pid, name, list(files), broken

    def name(self) -> str:
        if self._broken is not None:
            raise self._broken
        return self._name

    def open_files(self):
        if self._broken is not None:
            raise self._broken
        return [type("F", (), {"path": f})() for f in self._files]


def _programs(monkeypatch, table: dict, *, list_fails: BaseException | None = None, gone=()) -> None:
    def pids():
        if list_fails is not None:
            raise list_fails
        return sorted(table) + list(gone)

    def process(pid):
        if pid in gone:
            raise psutil.NoSuchProcess(pid)  # it quit between the list and the look
        return table[pid]

    monkeypatch.setattr(psutil, "pids", pids)
    monkeypatch.setattr(psutil, "Process", process)
    monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: pytest.fail("the probes read the list once, by pids"))


@pytest.mark.parametrize("broken", [psutil.AccessDenied(3), psutil.ZombieProcess(3), OSError(22, "Invalid argument"),
                                    SystemError("sysctl failed")])
def test_a_program_whose_details_cannot_be_read_is_skipped_like_one_that_quit(monkeypatch, tmp_path, broken):
    db = tmp_path / "rb" / "master.db"
    db.parent.mkdir()
    db.write_bytes(b"x")
    table = {1: Program(1, "Finder"), 2: Program(2, "rekordbox", files=[str(db)]),
             3: Program(3, "busy helper", broken=broken), 4: Program(4, "rekordboxAgent")}
    _programs(monkeypatch, table, gone=[5])
    assert rb_probes.rekordbox_processes() == ["rekordbox", "rekordboxAgent"]
    assert rb_probes.holders([db]) == ["rekordbox (2)"]
    del table[2], table[4]
    assert rb_probes.rekordbox_processes() == [] and rb_probes.holders([db]) == []


@pytest.mark.parametrize("fails", [OSError(12, "Cannot allocate memory"), psutil.AccessDenied(), RuntimeError("x")])
def test_when_the_list_of_programs_cannot_be_read_the_probes_say_so(monkeypatch, tmp_path, fails):
    _programs(monkeypatch, {}, list_fails=fails)
    with pytest.raises(ProbeError):
        rb_probes.rekordbox_processes()
    with pytest.raises(ProbeError):
        rb_probes.holders([tmp_path / "master.db"])


def test_the_guard_refuses_when_the_list_of_programs_cannot_be_read(monkeypatch, tmp_path):
    """Never a pass by accident, never a crash: the guard refuses, in its usual form (a
    plain sentence that says what to do), with the real probes and a list that fails."""
    live = build_db(tmp_path / "rb")
    _programs(monkeypatch, {}, list_fails=OSError(12, "Cannot allocate memory"))
    found = rb_db.live_refusals(live, rb_probes.real_probes(), space=False)
    assert [r.code for r in found] == ["running", "held"]
    assert str(found[0]) == rb_db.PROGRAMS_UNREADABLE == (
        "The librarian could not see which programs are running just now, so it cannot tell whether Rekordbox is "
        "still running. Quit Rekordbox if it is open, wait a moment and try again.")
    assert str(found[1]) == rb_db.HOLDERS_UNREADABLE
    with pytest.raises(rb_db.RbRefused, match="could not see which programs are running"):
        rb_db.check_live(live, rb_probes.real_probes(), space=False)


def test_a_probe_that_raises_anything_is_a_refusal_never_a_crash(tmp_path):
    live = build_db(tmp_path / "rb")
    probes = fake_probes()

    def boom(*a):
        raise ValueError("a probe failed")

    probes.processes = boom
    probes.holders = boom
    found = rb_db.live_refusals(live, probes, space=False)
    assert [r.code for r in found] == ["running", "held"]
