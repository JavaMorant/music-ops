"""One file-type list and one track-file test, used by every scanner (R8).

Every scanner that decides "is this a track?" must agree: .opus and .mp4 are
tracks; .m4v/.mov are video and are not; a macOS "._" AppleDouble sidecar, a
dot-file, anything under a hidden folder and anything under ``_quarantine`` is
never a track. The SSD library holds thousands of "._" files, so a scanner that
treats one as a track would plan moves (or quarantines) for sidecars.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from librarian import paths as P


@pytest.fixture(autouse=True)
def _first_run_latch_on(first_run_home):
    """The test home's settings switch the first-run latch on (window ruling G14)."""


# Relative layout every directory scanner sees. Only the first three are tracks.
LAYOUT = [
    "Crate/a.opus",
    "Crate/b.mp4",
    "Crate/c.mp3",
    "Crate/d.m4v",
    "Crate/e.mov",
    "Crate/._f.mp3",
    "Crate/.g.mp3",
    ".hidden/h.mp3",
    "Crate/.sub/i.mp3",
    "_quarantine/j.mp3",
    "Crate/k.txt",
]
EXPECTED = {"a.opus", "b.mp4", "c.mp3"}


def _make(root: Path, rels: list[str], *, rename=lambda n: n) -> None:
    for i, rel in enumerate(rels):
        p = root / rel
        p = p.with_name(rename(p.name))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"bytes-{i}-{rel}".encode())


def _scan_audio_files(tmp_path: Path, monkeypatch) -> set[str]:
    root = tmp_path / "lib"
    _make(root, LAYOUT)
    return {p.name for p in P.audio_files(root)}


_JUNK = "_spotdown.org"


def _with_junk(name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    return f"{stem}{_JUNK}.{ext}" if dot else name


def _scan_planner(tmp_path: Path, monkeypatch) -> set[str]:
    # The planner only emits actions, so give every file a junk suffix: each
    # file it scans as a track gets a "normalise filename" MOVE.
    from librarian.planner import build_plan

    root = tmp_path / "lib"
    _make(root, LAYOUT, rename=_with_junk)
    return {a.src.name.replace(_JUNK, "") for a in build_plan(root).actions}


def _scan_ingest(tmp_path: Path, monkeypatch) -> set[str]:
    from librarian import ingest

    drop = tmp_path / "drop"
    _make(drop, LAYOUT)
    return {p.name for p in ingest.scan(drop)}


def _scan_inbox(tmp_path: Path, monkeypatch) -> set[str]:
    from librarian import inbox as inbox_mod
    from librarian.metadata import TrackMeta

    root = tmp_path / "lib"
    inbox = root / "Inbox"
    _make(inbox, LAYOUT)
    monkeypatch.setattr(
        inbox_mod, "read_meta",
        lambda p: TrackMeta(path=p, artist="A", title=p.stem, genre="House"),
    )
    plan, report = inbox_mod.build_inbox_plan(root, inbox)
    found = {a.src.name for a in plan.actions}
    assert report.total_files == len(found)
    return found


def _scan_quarantine(tmp_path: Path, monkeypatch) -> set[str]:
    # quarantine.scan lists the quarantine folder itself (not recursive), so the
    # layout's "Crate/" files sit directly inside it.
    from librarian import quarantine

    qdir = tmp_path / "_quarantine"
    _make(qdir, [r.removeprefix("Crate/") for r in LAYOUT])
    return {it.path.name for it in quarantine.scan(qdir)}


def _scan_upload(tmp_path: Path, monkeypatch) -> set[str]:
    # An upload carries a bare file name (client folders are never honoured), so
    # only the name rules apply here.
    from fastapi.testclient import TestClient

    from librarian.webapp.app import create_app
    from librarian.webapp.state import AppConfig

    root = tmp_path / "lib"
    root.mkdir()
    client = TestClient(
        create_app(AppConfig(library_root=root, runs_dir=tmp_path / "runs")),
        base_url="http://127.0.0.1",
    )
    names = [r.split("/", 1)[1] for r in LAYOUT if r.startswith("Crate/") and r.count("/") == 1]
    files = [("files", (n, f"bytes-{n}".encode(), "application/octet-stream")) for n in names]
    r = client.post("/api/inbox/upload", files=files).json()
    saved = {s["name"] for s in r["saved"]}
    assert {x["name"] for x in r["rejected"]} == set(names) - saved
    return saved


SCANNERS = {
    "paths.audio_files": _scan_audio_files,
    "planner.build_plan": _scan_planner,
    "ingest.scan": _scan_ingest,
    "inbox.build_inbox_plan": _scan_inbox,
    "quarantine.scan": _scan_quarantine,
    "webapp upload": _scan_upload,
}


@pytest.mark.parametrize("scanner", sorted(SCANNERS))
def test_every_scanner_agrees_on_what_a_track_is(scanner, tmp_path: Path, monkeypatch):
    assert SCANNERS[scanner](tmp_path, monkeypatch) == EXPECTED


def test_the_one_extension_list():
    assert P.AUDIO_EXTS == frozenset(
        {".mp3", ".wav", ".aiff", ".aif", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".mp4"}
    )
    for video in (".m4v", ".mov", ".mkv", ".webm"):
        assert video not in P.AUDIO_EXTS


def test_ingest_has_no_list_of_its_own():
    from librarian import ingest

    assert not hasattr(ingest, "AUDIO")


def test_inbox_kind_labels_cover_exactly_the_list():
    from librarian.inbox import _KIND

    assert set(_KIND) == set(P.AUDIO_EXTS)


@pytest.mark.parametrize(
    "rel, ok",
    [
        ("a.MP3", True),
        ("Crate/b.Opus", True),
        ("Crate/b.mp4", True),
        ("Crate/b.m4v", False),
        ("Crate/._b.mp3", False),
        ("Crate/.b.mp3", False),
        (".hidden/b.mp3", False),
        ("Crate/.librarian/runs/b.mp3", False),
        ("_quarantine/b.mp3", False),
        ("Crate/_quarantine/b.mp3", False),
        ("Crate/b", False),
    ],
)
def test_is_track_file(rel: str, ok: bool, tmp_path: Path):
    assert P.is_track_file(tmp_path / rel, tmp_path) is ok


def test_is_track_file_checks_only_below_the_root(tmp_path: Path):
    # A library that itself lives under a hidden or quarantine folder is still
    # scanned: only the folders between the root and the file count.
    root = tmp_path / ".cache" / "_quarantine"
    assert P.is_track_file(root / "Crate" / "a.mp3", root)
    assert not P.is_track_file(tmp_path / "elsewhere" / "a.mp3", root)
    # Without a root only the name rules apply.
    assert P.is_track_file(Path("/x/.hidden/a.mp3"))
    assert not P.is_track_file(Path("/x/._a.mp3"))
