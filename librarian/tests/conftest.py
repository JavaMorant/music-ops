"""Shared fixtures + helpers for the engine tests."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

# The real testbed copy the brief insists we prove against. Tests that use it
# skip cleanly if it isn't present, so the suite stays portable.
SAMPLE_LIBRARY = Path.home() / "dev" / "librarian-testbed" / "sample-library"


def tree_digest(root: Path, *, ignore: set[str] = frozenset()) -> dict[str, str]:
    """Map every file under ``root`` (by relative path) to its sha256.

    Directories named in ``ignore`` are skipped wholesale — used to exclude the
    run/journal directory from a library round-trip comparison.
    """
    digest: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ignore]
        for name in filenames:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            digest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return digest


def make_library(root: Path, names: list[str]) -> dict[str, bytes]:
    """Create ``names`` under ``root`` with distinct, recognisable contents."""
    root.mkdir(parents=True, exist_ok=True)
    contents: dict[str, bytes] = {}
    for i, name in enumerate(names):
        data = f"audio-bytes-for-{name}-{i}".encode()
        (root / name).write_bytes(data)
        contents[name] = data
    return contents


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A small synthetic library with junk names + a duplicate copy marker."""
    root = tmp_path / "lib"
    make_library(
        root,
        [
            "Chammak Challo_spotdown.org.mp3",
            "Avicii - The Nights (Clean Extended).mp3",
            "Burna Boy ft Travis Scott - TaTaTa (Intro Dirty).mp3",
            "BabyChiefDoIt - WENT WEST (Intro Dirty) (1).mp3",
        ],
    )
    # The copy marker's original, same byte size (different bytes), so the
    # planner can prove "(1)" is a copy and quarantine it (R11).
    copy = root / "BabyChiefDoIt - WENT WEST (Intro Dirty) (1).mp3"
    size = copy.stat().st_size
    (root / "BabyChiefDoIt - WENT WEST (Intro Dirty).mp3").write_bytes(
        b"original-copy-of-went-west".ljust(size, b"-")[:size]
    )
    return root


@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    """Journals live OUTSIDE the library so they never pollute a round-trip."""
    return tmp_path / "runs"


@pytest.fixture
def first_run_home(tmp_path: Path, monkeypatch) -> Path:
    """A home folder whose settings file says the supervised first run has been done
    (window ruling G14: the latch is on, as the lead writes it by hand), set as HOME for the
    test: the old pages (``create_app`` with no window) read the latch from it."""
    home = tmp_path / "first-run-home"
    path = home / "Library" / "Application Support" / "Librarian" / "config.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"first_run_passed": true}\n', encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    return home


# --- tests never depend on his drives (after the gate's fix round) -------------------------------
# A test that copies his real database (rb_testdb.his_db_copy) runs, from the copy on, with the
# functions that look at a path refusing a path of his: anything under /Volumes, or inside his real
# home folder outside its dev folder (where the build, the checkouts, the venv and the temp folders
# live). A refused look answers "no such file", as if the drive were away, and the test fails at its
# end: so such a test passes the same whether his drives are plugged in or not.
import builtins  # noqa: E402
import errno  # noqa: E402
import io  # noqa: E402
import pwd  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import rb_testdb  # noqa: E402

REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
OWN_DEV = REAL_HOME / "dev"
DRIVE_FOLDERS = ("/Volumes", "/System/Volumes/Data/Volumes")
LOOKS = ((os, "stat"), (os, "lstat"), (os, "access"), (os, "listdir"), (os, "scandir"), (os, "open"),
         (builtins, "open"), (io, "open"))


def his_place(path) -> str | None:
    """"a drive" or "his home folder" when ``path`` is a place of his, else None. From the
    path alone (nothing is looked at)."""
    if path is None or isinstance(path, int):
        return None
    try:
        p = os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None
    if any(p == d or p.startswith(d + os.sep) for d in DRIVE_FOLDERS):
        return "a drive"
    home, own = str(REAL_HOME), str(OWN_DEV)
    if p.startswith(home + os.sep) and not (p == own or p.startswith(own + os.sep)):
        return "his home folder"
    return None


@pytest.fixture(autouse=True)
def his_paths_refused():
    """``.seen``: the refused looks of this test; ``.arm()`` turns the refusal on (his_db_copy
    does, once the copy is made)."""
    seen: list[str] = []
    saved: list = []

    def refusing(fn):
        def look(*args, **kw):
            path = args[0] if args else kw.get("path", kw.get("file"))
            where = his_place(path)
            if where:
                seen.append(where)
                raise FileNotFoundError(errno.ENOENT, f"a test never looks at a path of {where}")
            return fn(*args, **kw)
        return look

    def arm() -> None:
        if not saved:
            for mod, name in LOOKS:
                saved.append((mod, name, getattr(mod, name)))
                setattr(mod, name, refusing(getattr(mod, name)))

    rb_testdb.REFUSE_HIS_PATHS[:] = [arm]
    try:
        yield SimpleNamespace(seen=seen, arm=arm)
    finally:
        rb_testdb.REFUSE_HIS_PATHS[:] = []
        for mod, name, fn in reversed(saved):
            setattr(mod, name, fn)
    if seen:  # counts only: his paths never go into the output
        kinds = {k: seen.count(k) for k in sorted(set(seen))}
        pytest.fail(f"this test looked at {len(seen)} path(s) of his ({kinds}): it must point the rows it "
                    "uses at stand-in files of its own", pytrace=False)
