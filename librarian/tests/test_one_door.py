"""One door (ruling W1): nothing outside ``rb_db`` opens a Rekordbox or stick database,
apart from a short named allow-list; the readers that moved onto copies read copies.

The source test is written against calls that open a database (``Rekordbox6Database(``,
sqlite3/sqlcipher3 ``connect``, and rekordcrate or sqlcipher commands run through
subprocess), so harmless mentions of file names do not trip it.
"""

from __future__ import annotations

import ast
import os
import subprocess
import tempfile
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_track, build_db, fake_probes, ins, make_file,
)

from librarian import dedupe, pulse, pulse_usb, rb_db, rekordbox_sync

ROOT = Path(__file__).resolve().parents[1]  # librarian/
PACKAGE = ROOT / "src" / "librarian"

# (file, function) pairs allowed to open a database, each for a stated reason.
ALLOW = {
    ("rb_db.py", "_connect"),             # plain SQL over copies: snapshot, backup, read-back
    ("rb_db.py", "_rb_open"),             # the one pyrekordbox open: scratch copies only
    ("pulse_usb.py", "rekordcrate_dump"),  # stick reader: refuses anything but a stick_copy
    ("pulse_usb.py", "_sqlcipher"),        # stick reader: refuses anything but a stick_copy
    ("metacache.py", "__init__"),          # the window's own tag cache under Application Support (G6),
                                           # never a Rekordbox or stick database
    # The one-off run_*.py drivers on the retire list (not part of the package or CLI).
    ("run_extend_crates.py", "main"),
    ("run_pulse.py", "main"),
    ("run_rb_sync.py", "main"),
    ("run_pulse_usb.py", "parse_pdb"),
}
_COMMANDS = ("rekordcrate", "sqlcipher", "RC", "SQLCIPHER")


def _opens_database(call: ast.Call) -> bool:
    f = call.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
    if name == "Rekordbox6Database":
        return True
    if (name == "connect" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
            and f.value.id in ("sqlite3", "sqlcipher3")):
        return True
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "subprocess":
        text = " ".join(ast.unparse(a) for a in call.args)
        return any(tok in text for tok in _COMMANDS)
    return False


def database_opens(source: str, filename: str) -> list[tuple[str, str, int]]:
    """(file, enclosing function, line) of every call that opens a database."""
    found = []

    def walk(node, func: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            if isinstance(child, ast.Call) and _opens_database(child):
                found.append((filename, func, child.lineno))
            walk(child, inner)

    walk(ast.parse(source), "<module>")
    return found


def _sources():
    for p in sorted(PACKAGE.rglob("*.py")):
        yield p
    yield from sorted(ROOT.glob("run_*.py"))


def test_the_detector_sees_each_kind_of_open():
    src = ("import sqlite3, sqlcipher3, subprocess\n"
           "def a():\n    Rekordbox6Database()\n"
           "def b():\n    sqlite3.connect('x')\n"
           "def c():\n    sqlcipher3.connect('x')\n"
           "def d():\n    subprocess.run([RC, 'dump-pdb', p])\n"
           "def e():\n    subprocess.run(['/opt/sqlcipher/bin/sqlcipher', p])\n"
           "def f():\n    print('master.db export.pdb exportLibrary.db')\n")
    assert [f for _, f, _ in database_opens(src, "x.py")] == ["a", "b", "c", "d", "e"]


def test_one_door_source_test():
    found = [hit for p in _sources() for hit in database_opens(p.read_text(encoding="utf-8"), p.name)]
    outside = [hit for hit in found if (hit[0], hit[1]) not in ALLOW]
    assert outside == [], f"database opened outside the one door: {outside}"
    assert {(f, fn) for f, fn, _ in found} == ALLOW, "the allow-list names only real openers"


# --- the readers moved onto copies ------------------------------------------------------------
@pytest.fixture
def live(tmp_path: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", "/Volumes/SSD/lib/a.mp3", genre=HOUSE_GENRE)
    add_track(db, "2", "/Volumes/SSD/lib/b.mp3", genre=HOUSE_GENRE)
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    return db


def _unchanged(live: Path):
    return rb_db.sha256_file(live), sorted(os.listdir(live.parent))


def test_dedupe_playlist_lookup_reads_a_snapshot(live):
    before = _unchanged(live)
    out = dedupe.rekordbox_playlists_by_path(live)
    assert out[dedupe.norm_key(Path("/Volumes/SSD/lib/a.mp3"))] == ["House"]
    assert out[dedupe.norm_key(Path("/Volumes/SSD/lib/b.mp3"))] == []
    assert _unchanged(live) == before


def test_pulse_reads_a_snapshot_with_plain_sql(live):
    import sqlite3

    c = sqlite3.connect(live)
    ins(c, "djmdArtist", ID="70", Name="Someone", UUID="u-a", rb_local_usn=80)
    c.execute("UPDATE djmdContent SET ArtistID = '70', Title = 'Song' WHERE ID = '1'")
    ins(c, "djmdHistory", ID="800", Name="HISTORY 2026-12-01", Attribute=0, ParentID="root",
        UUID="u-hh", rb_local_usn=81)
    ins(c, "djmdSongHistory", ID="h-1", HistoryID="800", ContentID="1", TrackNo=1, UUID="u-sh", rb_local_usn=82)
    c.commit()
    c.close()
    before = _unchanged(live)
    with rb_db.snapshot(live) as snap:
        data = pulse.pulse_json(snap, last_n=5)
    assert data["library"] == 2 and data["sessions"] == 1 and data["ever_played"] == 1
    assert data["staples"] == [{"label": "Someone - Song", "sets": 1}]
    assert data["genre_lean"] == [{"genre": "House", "count": 1}]
    assert data["window_from"] == "2026-12-01"
    assert _unchanged(live) == before


def test_web_pulse_uses_a_snapshot(live, monkeypatch):
    from fastapi.testclient import TestClient

    from librarian.webapp.app import create_app
    from librarian.webapp.state import AppConfig

    monkeypatch.setattr(rb_db, "locate_db", lambda home: live)
    seen = []
    real = rb_db.snapshot
    monkeypatch.setattr(rb_db, "snapshot", lambda p, **k: seen.append(p) or real(p, **k))
    before = _unchanged(live)
    app = create_app(AppConfig(library_root=live.parent, runs_dir=live.parent / "runs"))
    r = TestClient(app, base_url="http://127.0.0.1").get("/api/pulse")  # G3: Host is checked
    assert r.status_code == 200 and r.json()["library"] == 2
    assert seen == [live] and _unchanged(live) == before


def test_rekordbox_sync_guard_is_the_writers_guard(live):
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match="Quit Rekordbox"):
        rekordbox_sync._guard(False, None, live_db=live, probes=fake_probes(processes=["rekordboxAgent"]))
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match="has your Rekordbox library open"):
        rekordbox_sync._guard(False, None, live_db=live, probes=fake_probes(holders=["python (1)"]))
    make_file(live.with_name("master.db-wal"))
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match="not finished closing"):
        rekordbox_sync._guard(False, None, live_db=live, probes=fake_probes())
    rekordbox_sync._guard(True, None)  # a dry run checks nothing and writes nothing


@pytest.fixture
def stick(tmp_path: Path) -> Path:
    rb = tmp_path / "Volumes" / "STICK" / "PIONEER" / "rekordbox"
    make_file(rb / "export.pdb", b"pdb bytes")
    make_file(rb / "exportLibrary.db", b"dl+ bytes")
    make_file(rb / "exportLibrary.db-wal", b"wal bytes")
    return tmp_path / "Volumes" / "STICK"


def _listing(p: Path):
    return sorted((str(x.relative_to(p)), x.stat().st_mtime_ns) for x in p.rglob("*"))


def test_stick_reads_run_on_copies(stick, monkeypatch):
    calls = []

    def fake_run(args, input=None, **kw):
        target = Path(args[-1] if args[0] == pulse_usb.RC else args[1])
        calls.append((args[0], target, sorted(os.listdir(target.parent)), target.read_bytes()))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(pulse_usb.subprocess, "run", fake_run)
    monkeypatch.setattr(pulse_usb, "dlplus_available", lambda: True)
    monkeypatch.setattr(pulse_usb.Path, "home", classmethod(lambda cls: stick.parent / "home"))
    from librarian import history_archive

    monkeypatch.setattr(history_archive, "DIR", stick.parent / "archive")
    before = _listing(stick)
    pulse_usb.read_stick(stick)
    pulse_usb._loaded_count(stick)
    from librarian.organise import read_usb_ratings

    monkeypatch.setattr(pulse_usb, "available", lambda: True)
    read_usb_ratings(stick)
    tmp = os.path.realpath(tempfile.gettempdir())
    assert calls and all(os.path.realpath(t).startswith(tmp) and stick not in t.parents
                         for _, t, _, _ in calls)
    dl_plus = [c for c in calls if c[0] == pulse_usb.SQLCIPHER]
    assert dl_plus and all(c[2] == ["exportLibrary.db", "exportLibrary.db-wal"] for c in dl_plus)
    assert {c[3] for c in calls} == {b"pdb bytes", b"dl+ bytes"}
    assert all(not t.exists() for _, t, _, _ in calls)  # copies removed afterwards
    assert _listing(stick) == before  # nothing on the stick changed or appeared


def test_stick_readers_refuse_a_file_that_is_not_a_copy(stick, tmp_path, monkeypatch):
    monkeypatch.setattr(pulse_usb.tempfile, "gettempdir", lambda: str(tmp_path / "private-tmp"))
    with pytest.raises(RuntimeError, match="copied before it is read"):
        pulse_usb.rekordcrate_dump(stick / "PIONEER" / "rekordbox" / "export.pdb")
    with pytest.raises(RuntimeError, match="copied before it is read"):
        pulse_usb._sqlcipher(stick / "PIONEER" / "rekordbox" / "exportLibrary.db", "SELECT 1;")
