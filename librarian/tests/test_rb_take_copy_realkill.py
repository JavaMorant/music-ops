"""Real kills (writer ruling W16, as added after the review of "nothing left behind"): beside
the in-process kill tests, a real child process (``realkill_child.py``, this same Python
with the same guarded environment) applies or undoes a run that holds an edit 10, edits 6
to 9, a HOLD and a COPY-IN, and is killed with SIGKILL just before or just after the first
file move, the swap onto master.db and the last journal write, for the apply and for the
undo. Then, in this process, the next commands settle the run and undo it until it says it
is already undone. Every time: the dead child's lock is free, no swap temp file is left, no
row points at a missing file, no playlist entry, My Tag or history row is lost or doubled,
no cue row changed, and every file is back where it was.

Made-up files and rows on the DDL-built test database (the in-process kill test's world).
The child kills only itself; each child gets its own temp folder under the test's."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_rb_take_copy import state
from test_rb_take_copy_kill import _apply, _check, _finish, _total, world

from librarian import rb_run

CHILD = Path(__file__).with_name("realkill_child.py")
POINTS = [(p, w) for p in ("move", "swap", "journal") for w in ("before", "after")]


def _child(root: Path, phase: str, point: str, when: str, nth: int) -> subprocess.CompletedProcess:
    tmp = root / "child-tmp"
    tmp.mkdir()
    env = {**os.environ, "TMPDIR": str(tmp)}  # the same guard, HOME and sources; its own temp folder
    return subprocess.run([sys.executable, str(CHILD), str(root), phase, point, when, str(nth)], env=env,
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("phase", ["apply", "undo"])
def test_a_real_child_killed_at_each_point_is_settled_and_undone_with_nothing_lost(tmp_path, monkeypatch, phase):
    started = time.monotonic()
    last = _total(tmp_path, monkeypatch, phase)  # the number of the last journal write
    for point, when in POINTS:
        label = (phase, point, when)
        w = world(tmp_path / f"{phase}-{point}-{when}")
        before = state(w["live"])
        if phase == "undo":
            _apply(w)
        r = _child(tmp_path / f"{phase}-{point}-{when}", phase, point, when, last)
        assert r.returncode == -signal.SIGKILL, (label, r.returncode, r.stdout[-500:], r.stderr[-2000:])
        assert r.stdout.strip().endswith(f"DYING {point} {when}"), (label, r.stdout[-500:])
        assert not rb_run.running_now(w["live"]), label  # the dead child's lock is free
        _finish(w)
        _check(w, before, label)
    assert time.monotonic() - started < 30, "the real kills of one phase take under half a minute"
