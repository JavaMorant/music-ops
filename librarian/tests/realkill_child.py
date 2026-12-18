"""One child process of the real-kill test (writer ruling W16): it applies, or undoes, the
kill test's made-up run (an edit 10, edits 6 to 9, a HOLD and a COPY-IN; built by the
parent under ROOT) and kills itself with SIGKILL at the point it is given.

Usage: realkill_child.py ROOT PHASE POINT WHEN [N]
  PHASE  apply | undo
  POINT  move: the first file move; swap: the swap onto master.db; journal: the N-th
         journal write (the parent passes the last one's number)
  WHEN   before | after

Just before it dies it prints "DYING <point> <when>" so the parent knows the point was
reached. Not a test module (no test_ prefix): the parent runs it with this Python."""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_rb_take_copy_kill import RID, paths, plan_of  # noqa: E402

from librarian import engine, rb_run  # noqa: E402
from librarian.engine import apply_plan, undo_run  # noqa: E402
from rb_testdb import fake_probes  # noqa: E402

root, phase, point, when = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
nth = int(sys.argv[5]) if len(sys.argv) > 5 else 0
w = paths(root)


def die() -> None:
    print(f"DYING {point} {when}", flush=True)
    os.kill(os.getpid(), signal.SIGKILL)


def at(hit) -> None:
    if hit and when == "before":
        die()


def done(hit) -> None:
    if hit and when == "after":
        die()


if point == "move":  # the run's (or the undo's) first file move
    real_move, moves = engine._safe_move, {"n": 0}

    def moving(src, dest):
        moves["n"] += 1
        at(moves["n"] == 1)
        real_move(src, dest)
        done(moves["n"] == 1)

    engine._safe_move = moving
elif point == "swap":  # the rename of the finished copy onto master.db
    real_replace = os.replace

    def replacing(src, dst, *a, **k):
        hit = Path(dst).name == "master.db"
        at(hit)
        real_replace(src, dst, *a, **k)
        done(hit)

    os.replace = replacing
elif point == "journal":  # the N-th journal write
    real_write, writes = engine.write_journal, {"n": 0}

    def writing(journal):
        writes["n"] += 1
        at(writes["n"] == nth)
        real_write(journal)
        done(writes["n"] == nth)

    engine.write_journal = writing
    rb_run.write_journal = writing
else:
    raise SystemExit(f"unknown point {point}")

if phase == "apply":
    apply_plan(plan_of(w), w["runs"], rb_live=w["live"], rb_probes=fake_probes(), run_id=RID)
else:
    undo_run(RID, w["runs"], library_root=w["lib"], rb_live=w["live"], rb_probes=fake_probes())
print("FINISHED without reaching the point", flush=True)
