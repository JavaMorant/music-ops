"""One door (ruling W1): nothing outside ``rb_db`` opens a Rekordbox or stick database,
apart from a short named allow-list; the readers that moved onto copies read copies.

The source test is written against calls that open a database (``Rekordbox6Database(``,
sqlite3/sqlcipher3 ``connect``, and rekordcrate or sqlcipher commands run through
subprocess), so harmless mentions of file names do not trip it.
"""

from __future__ import annotations

import ast
import contextlib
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
_COMMANDS = ("rekordcrate", "sqlcipher", "sqlite3", "RC", "SQLCIPHER")
_RUNNERS = {"subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call",
            "subprocess.check_output", "subprocess.getoutput", "subprocess.getstatusoutput",
            "os.system", "os.popen"}


def _aliases(tree) -> tuple[dict, dict]:
    """What each imported name stands for, so an alias (``import sqlite3 as sq``,
    ``from sqlite3 import connect``, ``... Rekordbox6Database as DB``) is seen too."""
    mods, names = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module.split('.')[0]}.{a.name}"
    return mods, names


def _qualified(f, mods: dict, names: dict) -> str:
    if isinstance(f, ast.Name):
        return names.get(f.id, f.id)
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        return f"{mods.get(f.value.id, names.get(f.value.id, f.value.id))}.{f.attr}"
    return f.attr if isinstance(f, ast.Attribute) else ""


def _opens_database(call: ast.Call, mods: dict | None = None, names: dict | None = None) -> bool:
    q = _qualified(call.func, mods or {}, names or {})
    last = q.rsplit(".", 1)[-1]
    if last in ("Rekordbox6Database", "create_engine"):
        return True
    if q in ("sqlite3.connect", "sqlcipher3.connect"):
        return True
    if q in _RUNNERS:
        text = " ".join(ast.unparse(a) for a in call.args)
        return any(tok in text for tok in _COMMANDS)
    return False


def database_opens(source: str, filename: str) -> list[tuple[str, str, int]]:
    """(file, enclosing function, line) of every call that opens a database."""
    found = []
    tree = ast.parse(source)
    mods, names = _aliases(tree)

    def walk(node, func: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            if isinstance(child, ast.Call) and _opens_database(child, mods, names):
                found.append((filename, func, child.lineno))
            walk(child, inner)

    walk(tree, "<module>")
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


@pytest.mark.parametrize("src", [
    "import sqlite3 as sq\ndef f():\n    sq.connect('x')\n",
    "from sqlite3 import connect\ndef f():\n    connect('x')\n",
    "from sqlcipher3 import connect as c\ndef f():\n    c('x')\n",
    "from pyrekordbox import Rekordbox6Database as DB\ndef f():\n    DB()\n",
    "from sqlalchemy import create_engine\ndef f():\n    create_engine('sqlite:///x')\n",
    "import sqlalchemy\ndef f():\n    sqlalchemy.create_engine('sqlite:///x')\n",
    "import subprocess\ndef f():\n    subprocess.run(['sqlite3', p])\n",
    "from subprocess import run\ndef f():\n    run([RC, 'dump-pdb', p])\n",
    "import subprocess as sp\ndef f():\n    sp.check_output([SQLCIPHER, p])\n",
    "import os\ndef f():\n    os.system('rekordcrate dump-pdb ' + p)\n",
])
def test_the_detector_sees_aliased_and_indirect_opens(src):
    assert [f for _, f, _ in database_opens(src, "x.py")] == ["f"]


def test_plain_sql_readers_refuse_anything_but_a_copy(tmp_path, monkeypatch):
    """rb_db's own SQL openers (reader, _connect, Snapshot) only open copies: a file in
    the temp folder or a run's verified backup, never the live library; and a Snapshot
    only ever removes its own temp folder."""
    live = build_db(tmp_path / "Pioneer" / "rekordbox", xml=True)
    monkeypatch.setattr(rb_db.tempfile, "gettempdir", lambda: str(tmp_path / "private-tmp"))
    before = _unchanged(live)
    with pytest.raises(rb_db.RbError, match="only reads copies"):
        with rb_db.reader(live):
            pass
    with pytest.raises(rb_db.RbError, match="only reads copies"):
        rb_db._connect(live)
    with pytest.raises(rb_db.RbError, match="only reads copies"):
        rb_db.Snapshot(live.parent, live)
    assert live.parent.is_dir() and _unchanged(live) == before
    backup = tmp_path / "runs" / "20261218-000000-abcdef" / "rekordbox-db"
    backup.mkdir(parents=True)
    rb_db._copy_plain(live, backup / "master.db")
    with rb_db.reader(backup / "master.db") as q:  # a run's backup is a copy
        assert q("PRAGMA integrity_check")[0][0] == "ok"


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


def test_web_pulse_is_closed_and_takes_no_snapshot(live, monkeypatch):
    """P3: the old /api/pulse is closed in the window; the History page replaces it."""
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
    assert r.status_code == 410 and "History page" in r.json()["detail"]
    assert seen == [] and _unchanged(live) == before


def test_rekordbox_sync_guard_is_the_writers_guard(live):
    """Gate must-fix 3: the old writers' guard refuses every write, whatever the probes
    see (Rekordbox running, the file held, side files, or nothing at all)."""
    retired = "Direct writes to Rekordbox are retired"
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match=retired):
        rekordbox_sync._guard(False, None, live_db=live, probes=fake_probes(processes=["rekordboxAgent"]))
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match=retired):
        rekordbox_sync._guard(False, None, live_db=live, probes=fake_probes(holders=["python (1)"]))
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match=retired):
        rekordbox_sync._guard(False, None, live_db=live, probes=fake_probes())  # all clear: still refused
    make_file(live.with_name("master.db-wal"))
    with pytest.raises(rekordbox_sync.RekordboxOpenError, match=retired):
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


# --- gate step 2, must-fix 3: the old direct writers are retired (W1) ---------------------------
RETIRED = "Direct writes to Rekordbox are retired: Rekordbox is updated only through a librarian run."


class _Watched:
    """Stands in front of a pyrekordbox database and records every use of it."""

    def __init__(self, db) -> None:
        object.__setattr__(self, "_db", db)
        object.__setattr__(self, "used", [])

    def __getattr__(self, name):
        self.used.append(name)
        return getattr(self._db, name)


@pytest.mark.parametrize("call", ["auto_rate", "stamp_comments", "sync_playlists", "colour_by_status",
                                  "build_analytics_crates"])
def test_the_old_direct_writers_refuse_every_write(tmp_path, monkeypatch, call):
    """Gate must-fix 3: with the guard's probes seeing nothing running (as on his Mac with
    Rekordbox closed), a non-dry call opened through pyrekordbox as run_rb_sync.py does
    must raise before the database is used, and no byte of it may change."""
    import collections

    from pyrekordbox import Rekordbox6Database

    from librarian import rb_probes

    db_path = build_db(tmp_path / "rb")  # no playlist XML beside it
    add_track(db_path, "1", "/Volumes/SSD/lib/a.mp3", genre=HOUSE_GENRE)
    (tmp_path / "m3u").mkdir()
    (tmp_path / "m3u" / "House.m3u").write_text("/Volumes/SSD/lib/a.mp3\n")
    monkeypatch.setattr(rb_db, "locate_db", lambda home: db_path)
    monkeypatch.setattr(rb_probes, "real_probes", lambda: fake_probes())
    stats = (collections.Counter({"a": 3}), collections.Counter({"a": 6}), set())
    monkeypatch.setattr(rekordbox_sync, "usb_track_stats", lambda *a, **k: stats)  # never a stick
    monkeypatch.setattr(rekordbox_sync, "usb_play_counts", lambda: collections.Counter())
    before = rb_db.sha256_file(db_path)
    real = Rekordbox6Database(path=db_path, unlock=False)
    db = _Watched(real)
    calls = {
        "auto_rate": lambda: rekordbox_sync.auto_rate(db, dry_run=False, plays=collections.Counter(),
                                                      backup_to=tmp_path / "bk"),
        "stamp_comments": lambda: rekordbox_sync.stamp_comments(db, dry_run=False, backup_to=tmp_path / "bk"),
        "sync_playlists": lambda: rekordbox_sync.sync_playlists(db, tmp_path / "m3u", dry_run=False,
                                                                backup_to=tmp_path / "bk"),
        "colour_by_status": lambda: rekordbox_sync.colour_by_status(db, dry_run=False, backup_to=tmp_path / "bk"),
        "build_analytics_crates": lambda: rekordbox_sync.build_analytics_crates(
            db, dry_run=False, backup_to=tmp_path / "bk"),
    }
    try:
        with pytest.raises(rekordbox_sync.RekordboxOpenError) as exc:
            calls[call]()
        assert str(exc.value) == RETIRED
        assert db.used == []  # refused before the database was used at all
        dry_calls = {
            "auto_rate": lambda: rekordbox_sync.auto_rate(real, plays=collections.Counter()),
            "stamp_comments": lambda: rekordbox_sync.stamp_comments(real),
            "sync_playlists": lambda: rekordbox_sync.sync_playlists(real, tmp_path / "m3u"),
            "colour_by_status": lambda: rekordbox_sync.colour_by_status(real),
            "build_analytics_crates": lambda: rekordbox_sync.build_analytics_crates(real),
        }
        assert dry_calls[call]() is not None  # a dry run still works: it reads and plans
        real.rollback()
    finally:
        with contextlib.suppress(Exception):
            real.rollback()
        real.close()
        real.engine.dispose()
    assert rb_db.sha256_file(db_path) == before
    assert not (tmp_path / "bk").exists()


# --- gate step 2, should-fix 4: the copy-only locks decide by identity too --------------------------
def _genre_back():
    return [{"type": "genre_back", "track_id": "1", "genre": "x", "old_genre_id": None, "new_genre_id": "11"}]


def _both_refuse(path: Path, live: Path) -> None:
    before = _unchanged(live)
    with pytest.raises(rb_db.RbError, match="only reads copies"):
        with rb_db.reader(path):
            pass
    with pytest.raises(rb_db.RbError, match="internal"):
        rb_db.run_edits(path, _genre_back(), commit=True)
    assert _unchanged(live) == before


def _bare_live(tmp_path: Path) -> Path:
    live = build_db(tmp_path / "Pioneer" / "rekordbox")  # no playlist XML beside it
    add_track(live, "1", "/Volumes/SSD/lib/a.mp3", genre=HOUSE_GENRE)
    return live


def test_a_hard_link_to_the_live_file_in_a_tool_named_temp_folder_is_refused(tmp_path):
    live = _bare_live(tmp_path)
    folder = Path(tempfile.mkdtemp(prefix=rb_db.SCRATCH_PREFIX))
    try:
        os.link(live, folder / "master.db")
        _both_refuse(folder / "master.db", live)
    finally:
        import shutil

        shutil.rmtree(folder, ignore_errors=True)


def test_a_symlink_to_the_live_file_in_a_folder_named_like_a_backup_is_refused(tmp_path):
    live = _bare_live(tmp_path)
    fake = tmp_path / "x" / rb_db.BACKUP_DIR
    fake.mkdir(parents=True)
    os.symlink(live, fake / "master.db")
    _both_refuse(fake / "master.db", live)


@pytest.mark.parametrize("where", ["rekordbox-folder", "its-parent"])
def test_a_temp_folder_set_to_rekordboxs_folder_does_not_open_the_live_file(tmp_path, monkeypatch, where):
    live = _bare_live(tmp_path)
    tmp = live.parent if where == "rekordbox-folder" else live.parent.parent
    monkeypatch.setattr(rb_db.tempfile, "gettempdir", lambda: str(tmp))
    _both_refuse(live, live)
    monkeypatch.setattr(rb_db, "locate_db", lambda home: live)  # and once it is located, by identity
    _both_refuse(live, live)


def test_the_located_live_database_is_refused_by_identity(tmp_path, monkeypatch):
    """Even inside a folder that looks tool-made, the located live database is refused."""
    folder = Path(tempfile.mkdtemp(prefix=rb_db.SCRATCH_PREFIX))
    try:
        live = build_db(folder)
        add_track(live, "1", "/Volumes/SSD/lib/a.mp3", genre=HOUSE_GENRE)
        with rb_db.reader(live) as q:  # a tool-made copy: opens
            assert q("SELECT count(*) FROM djmdContent")[0][0] == 1
        monkeypatch.setattr(rb_db, "locate_db", lambda home: live)
        _both_refuse(live, live)
    finally:
        import shutil

        shutil.rmtree(folder, ignore_errors=True)
