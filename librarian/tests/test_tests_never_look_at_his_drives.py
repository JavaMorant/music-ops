"""Tests never depend on his drives (after the gate's fix round, FINAL).

A test that takes paths from the copy of his real database (LIBRARIAN_RB_FIXTURE) behaves the same
whether his drives are mounted or not: the copy's track rows are pointed at stand-in places under the
test's own temp folder (rb_testdb.his_db_copy), and from the copy on the test runs with the functions
that look at a path refusing a path of his (conftest.his_paths_refused): one look fails that test.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from conftest import REAL_HOME, his_place
from rb_testdb import _remove_scratch_folders, his_db_copy  # noqa: F401

FIXTURE = Path(os.environ.get("LIBRARIAN_RB_FIXTURE", "/nonexistent"))
HERE = Path(__file__).parent


def test_a_look_at_a_place_of_his_fails_the_test_and_tells_nothing(his_paths_refused, tmp_path):
    seen = his_paths_refused.seen
    his_paths_refused.arm()  # as his_db_copy does once the copy is made
    with pytest.raises(FileNotFoundError):
        os.stat("/Volumes/Librarian test drive/Music/x.mp3")
    assert not Path(REAL_HOME / "Music" / "x.mp3").exists()
    with pytest.raises(FileNotFoundError):
        open(REAL_HOME / "Downloads" / "x.mp3", "rb")
    assert not os.path.isdir("/Volumes")
    assert seen == ["a drive", "his home folder", "his home folder", "a drive"]
    seen.clear()  # else this test fails at its end, as any test that looked would
    (tmp_path / "a.mp3").write_bytes(b"x")  # its own temp folder, the checkout and the home's ancestors pass
    assert (tmp_path / "a.mp3").exists() and Path(__file__).is_file() and os.path.realpath(tmp_path)
    assert seen == []
    assert his_place(REAL_HOME) is None and his_place(REAL_HOME / "dev" / "x") is None


def test_no_test_copies_his_database_but_through_the_stand_in_copy():
    """A module that uses his database copies it only through ``his_db_copy``."""
    using = [p for p in sorted(HERE.glob("test_*.py")) if "LIBRARIAN_RB_FIXTURE" in p.read_text(encoding="utf-8")]
    assert len(using) >= 6
    raw = [p.name for p in using if re.search(r"copy\w*\(\s*FIXTURE\b", p.read_text(encoding="utf-8"))]
    assert raw == []


@pytest.mark.skipif(not FIXTURE.is_file(), reason="LIBRARIAN_RB_FIXTURE not set")
def test_the_stand_in_copy_names_no_place_of_his_and_turns_the_refusal_on(tmp_path, his_paths_refused):
    from librarian import rb_db

    db = his_db_copy(tmp_path / "rb", FIXTURE)
    assert not os.path.exists("/Volumes") and his_paths_refused.seen == ["a drive"]
    his_paths_refused.seen.clear()
    with rb_db.snapshot(db) as snap:
        paths = [fp for (fp,) in snap.query("SELECT FolderPath FROM djmdContent WHERE FolderPath IS NOT NULL")]
    assert len(paths) > 1000
    assert [p for p in paths if his_place(p) or not p.startswith(str(tmp_path / "rb" / "his") + "/")] == []
