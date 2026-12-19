"""Real macOS probes for the Rekordbox writer's guard (rulings W4, W12).

Kept apart from ``rb_db`` so the writer's tests inject fakes and never look at
this Mac's processes. Nothing here opens a database: the probes only list
processes, their open files, folder entries and free space.

psutil sees the same holders as ``lsof`` on this Mac (rekordbox and
rekordboxAgent, every fd of master.db, -wal and -shm; skeptic live lens,
17 Dec 2026), so ``lsof`` is not run as a second check.
"""

from __future__ import annotations

import os
import plistlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PREFIX = "rekordbox"


class ProbeError(OSError):
    """The list of running programs could not be read: the guard refuses (never a pass)."""


def _programs():
    """The running programs, each as a ``psutil.Process``. The list itself is read once;
    when it cannot be read, ``ProbeError``. A program that quits, or whose details cannot
    be read at this moment, is skipped (here and by the callers): probes never crash."""
    import psutil

    try:
        pids = list(psutil.pids())
    except Exception as exc:  # noqa: BLE001  (any failure of the list itself refuses)
        raise ProbeError(f"the list of running programs could not be read ({exc})") from exc
    for pid in pids:
        try:
            proc = psutil.Process(pid)
        except Exception:  # noqa: BLE001  (it has just quit, or cannot be read now)
            continue
        yield proc


def rekordbox_processes() -> list[str]:
    """Names of running processes whose name starts with "rekordbox" (probe a)."""
    found = []
    for proc in _programs():
        try:
            name = (proc.name() or "").strip()
        except Exception:  # noqa: BLE001  (skipped like a program that has just quit)
            continue
        if name.lower().startswith(PREFIX):
            found.append(name)
    return sorted(found)


def holders(paths: list[Path]) -> list[str]:
    """Processes that hold any of ``paths`` open, as "name (pid)" (probe b)."""
    targets = {os.path.realpath(p) for p in paths}
    found = []
    for proc in _programs():
        try:
            files = proc.open_files()
        except Exception:  # noqa: BLE001  (skipped like a program that has just quit)
            continue
        if any(os.path.realpath(f.path) in targets for f in files):
            try:
                name = proc.name() or "?"
            except Exception:  # noqa: BLE001
                name = "?"
            found.append(f"{name} ({proc.pid})")
    return found


def side_files(db: Path) -> list[str]:
    """master.db-wal / master.db-shm beside ``db`` (probe c). AppleDouble "._" names
    are other files and never match."""
    try:
        names = set(os.listdir(db.parent))
    except OSError:
        return []
    return sorted(n for n in (db.name + "-wal", db.name + "-shm") if n in names)


def free_bytes(path: Path) -> int:
    """Free space on the volume holding ``path`` (or its nearest existing parent)."""
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def rekordbox_app_version() -> str | None:
    """The installed Rekordbox app's version, from its Info.plist; None if not found."""
    for app in sorted(Path("/Applications").glob("rekordbox*/rekordbox.app"), reverse=True):
        try:
            with open(app / "Contents" / "Info.plist", "rb") as f:
                return str(plistlib.load(f).get("CFBundleShortVersionString") or "") or None
        except (OSError, ValueError):
            continue
    return None


@dataclass
class Probes:
    """The guard's view of the Mac. Tests pass fakes; ``real_probes()`` is the default."""

    processes: Callable[[], list[str]]
    holders: Callable[[list[Path]], list[str]]
    side_files: Callable[[Path], list[str]]
    free_bytes: Callable[[Path], int]
    app_version: Callable[[], str | None]


def real_probes() -> Probes:
    return Probes(rekordbox_processes, holders, side_files, free_bytes, rekordbox_app_version)
