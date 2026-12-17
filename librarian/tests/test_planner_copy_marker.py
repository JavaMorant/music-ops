"""planner.build_plan's copy-marker rule (R11).

A file whose stem ends " (N)" is quarantined only when its original (same stem
without the marker, same extension) sits in the same folder AND has the identical
byte size. Otherwise the "(N)" file is left alone: it may be the only copy, or a
different edit that happens to carry a download counter. The planner stays
stat-only: it reads no tags and no audio.
"""

from __future__ import annotations

from pathlib import Path

from librarian.model import MOVE, QUARANTINE
from librarian.planner import build_plan


def _w(p: Path, data: bytes) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _by_src(plan):
    return {a.src: a for a in plan.actions}


def test_marker_with_identical_size_sibling_is_quarantined(tmp_path: Path):
    root = tmp_path / "lib"
    orig = _w(root / "House" / "Song (Intro Dirty).mp3", b"x" * 100)
    copy = _w(root / "House" / "Song (Intro Dirty) (1).mp3", b"y" * 100)
    acts = _by_src(build_plan(root))
    assert acts[copy.absolute()].kind == QUARANTINE
    assert orig.absolute() not in acts


def test_marker_with_no_sibling_is_untouched(tmp_path: Path):
    root = tmp_path / "lib"
    only = _w(root / "House" / "BabyChiefDoIt - WENT WEST (Intro Dirty) (1).mp3", b"x" * 100)
    assert only.absolute() not in _by_src(build_plan(root))


def test_marker_with_different_size_sibling_is_untouched(tmp_path: Path):
    root = tmp_path / "lib"
    _w(root / "House" / "Song.mp3", b"x" * 100)
    copy = _w(root / "House" / "Song (1).mp3", b"x" * 101)
    assert copy.absolute() not in _by_src(build_plan(root))


def test_sibling_must_be_in_the_same_folder(tmp_path: Path):
    root = tmp_path / "lib"
    _w(root / "House" / "Song.mp3", b"x" * 100)
    copy = _w(root / "Garage" / "Song (1).mp3", b"x" * 100)
    assert copy.absolute() not in _by_src(build_plan(root))


def test_sibling_must_have_the_same_extension(tmp_path: Path):
    root = tmp_path / "lib"
    _w(root / "House" / "Song.wav", b"x" * 100)
    copy = _w(root / "House" / "Song (1).mp3", b"x" * 100)
    assert copy.absolute() not in _by_src(build_plan(root))


def test_untouched_marker_file_gets_no_rename_either(tmp_path: Path):
    # "Otherwise no action": not even a junk-strip rename.
    root = tmp_path / "lib"
    copy = _w(root / "Song_spotdown.org (1).mp3", b"x" * 100)
    assert copy.absolute() not in _by_src(build_plan(root))


def test_a_folder_of_copies_keeps_the_original(tmp_path: Path):
    root = tmp_path / "lib"
    orig = _w(root / "Song.mp3", b"a" * 50)
    c1 = _w(root / "Song (1).mp3", b"b" * 50)
    c2 = _w(root / "Song (2).mp3", b"c" * 50)
    c3 = _w(root / "Song (3).mp3", b"d" * 51)  # different size: a different file
    acts = _by_src(build_plan(root))
    assert {p for p, a in acts.items() if a.kind == QUARANTINE} == {c1.absolute(), c2.absolute()}
    assert orig.absolute() not in acts and c3.absolute() not in acts


def test_junk_names_still_normalise(tmp_path: Path):
    root = tmp_path / "lib"
    junk = _w(root / "Chammak Challo_spotdown.org.mp3", b"x")
    act = _by_src(build_plan(root))[junk.absolute()]
    assert act.kind == MOVE and act.dest.name == "Chammak Challo.mp3"
