"""An unencrypted Rekordbox test database built from the real schema's DDL (ruling W16).

The DDL (tests/fixtures/rekordbox-schema-ddl.sql) is structure only: 328 CREATE
statements, no rows, no names or paths. The few rows pyrekordbox needs are seeded
here with made-up values.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from pathlib import Path

import pytest

from librarian.rb_probes import Probes

DDL = Path(__file__).parent / "fixtures" / "rekordbox-schema-ddl.sql"
NOW = "2026-12-17 10:00:00.000 +00:00"
GENRES_FOLDER, HOUSE_PLAYLIST, HOUSE_GENRE = "500", "501", "11"
XML = ('<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<MASTER_PLAYLIST Version="3.0.0" AutomaticSync="0">\r\n'
       '  <PRODUCT Name="rekordbox" Version="7.0.9" Company="Pioneer DJ"/>\r\n  <PLAYLISTS>\r\n'
       '    <NODE Id="1F4" ParentId="0" Attribute="1" Timestamp="1797501600000" Lib_Type="0" CheckType="0"/>\r\n'
       '  </PLAYLISTS>\r\n</MASTER_PLAYLIST>\r\n')


def ins(c, table: str, **vals) -> None:
    for _cid, name, typ, notnull, _dflt, _pk in c.execute(f'PRAGMA table_info("{table}")').fetchall():
        if name not in vals and notnull:
            vals[name] = 0 if any(t in typ.upper() for t in ("INT", "FLOAT", "REAL")) else ""
    vals.setdefault("created_at", NOW)
    vals.setdefault("updated_at", NOW)
    keys = list(vals)
    c.execute(f'INSERT INTO "{table}" ({",".join(keys)}) VALUES ({",".join("?" * len(keys))})',
              [vals[k] for k in keys])


def build_db(folder: Path, *, xml: bool = False) -> Path:
    """master.db in ``folder``, WAL mode, seeded; plus a playlist XML when ``xml``."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "master.db"
    c = sqlite3.connect(path)
    c.executescript(DDL.read_text())
    c.execute("PRAGMA journal_mode=WAL")
    ins(c, "agentRegistry", registry_id="localUpdateCount", int_1=100)
    ins(c, "djmdMenuItems", ID="4", Class=1, Name="TRACK", UUID="u-menu", rb_local_usn=13)
    ins(c, "djmdDevice", ID="dev-1", MasterDBID="1234", Name="test-mac", UUID="u-dev", rb_local_usn=1)
    ins(c, "djmdGenre", ID=HOUSE_GENRE, Name="House", UUID="u-g", rb_local_usn=2)
    ins(c, "djmdPlaylist", ID=GENRES_FOLDER, Seq=1, Name="Genres", Attribute=1, ParentID="root",
        UUID="u-f", rb_local_usn=3)
    ins(c, "djmdPlaylist", ID=HOUSE_PLAYLIST, Seq=1, Name="House", Attribute=0,
        ParentID=GENRES_FOLDER, UUID="u-p", rb_local_usn=4)
    c.commit()
    c.close()
    if xml:
        (folder / "masterPlaylists6.xml").write_bytes(XML.encode())
    return path


def sql(path: Path, statement: str, params=()) -> list:
    c = sqlite3.connect(path)
    try:
        rows = c.execute(statement, params).fetchall()
        c.commit()
        return rows
    finally:
        c.close()


def add_track(path: Path, cid: str, folder_path: str, *, size: int = 1000, genre: str | None = None,
              plays: int = 0, rating: int = 0) -> None:
    c = sqlite3.connect(path)
    ins(c, "djmdContent", ID=cid, FolderPath=folder_path, FileNameL=folder_path.rsplit("/", 1)[-1],
        FileSize=size, GenreID=genre, DJPlayCount=plays, Rating=rating, UUID=f"u-c{cid}",
        rb_local_usn=50, rb_local_synced=0, ContentLink=14)
    c.commit()
    c.close()


def add_entry(path: Path, playlist: str, cid: str, track_no: int, entry_id: str | None = None) -> None:
    c = sqlite3.connect(path)
    ins(c, "djmdSongPlaylist", ID=entry_id or f"e-{playlist}-{cid}", PlaylistID=playlist, ContentID=cid,
        TrackNo=track_no, UUID=f"u-e{cid}-{playlist}", rb_local_usn=60)
    c.commit()
    c.close()


def add_side_rows(path: Path, cid: str) -> None:
    """One cue, one My Tag assignment and one history entry for track ``cid``."""
    c = sqlite3.connect(path)
    ins(c, "djmdCue", ID=f"cue-{cid}", ContentID=cid, InMsec=1000, Kind=1, UUID=f"u-q{cid}", rb_local_usn=70)
    ins(c, "djmdSongMyTag", ID=f"mt-{cid}", MyTagID="900", ContentID=cid, UUID=f"u-m{cid}", rb_local_usn=71)
    ins(c, "djmdSongHistory", ID=f"h-{cid}", HistoryID="800", ContentID=cid, TrackNo=1, UUID=f"u-h{cid}",
        rb_local_usn=72)
    c.commit()
    c.close()


def table_rows(path: Path, table: str) -> list:
    return sorted(sql(path, f'SELECT * FROM "{table}"'), key=repr)


def fake_probes(*, processes=(), holders=(), side=None, free=1 << 50) -> Probes:
    """Probes that see nothing running; ``side`` None means the real folder listing."""
    from librarian.rb_probes import side_files

    return Probes(
        processes=lambda: list(processes),
        holders=lambda paths: list(holders),
        side_files=(lambda db: list(side)) if side is not None else side_files,
        free_bytes=lambda p: free if not callable(free) else free(p),
        app_version=lambda: "7.2.14-test",
    )


def make_file(path: Path, data: bytes = b"audio") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def nfd(s: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFD", s)


def listdir(p: Path) -> list[str]:
    return sorted(os.listdir(p))


class JsonJournal:
    """Stands in for the engine's journal: the section, written durably on every record()."""

    def __init__(self, path: Path) -> None:
        self.path, self.writes = path, 0

    def __call__(self, section: dict) -> None:
        from librarian.rb_db import write_json_durable

        write_json_durable(self.path, {"rekordbox_db": section})
        self.writes += 1

    def load(self) -> dict:
        import json

        return json.loads(self.path.read_text())["rekordbox_db"]


@contextlib.contextmanager
def scratch_cleanup():
    """Scratch copies made in this process while inside are removed on exit. Only
    those: other processes (a real run, another agent's suite) share the temp folder."""
    import shutil

    from librarian import rb_db

    made, real = [], rb_db.make_scratch

    def tracked(*a, **k):
        path = real(*a, **k)
        made.append(path.parent)
        return path

    rb_db.make_scratch = tracked
    try:
        yield made
    finally:
        rb_db.make_scratch = real
        for d in made:
            shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(autouse=True)
def _remove_scratch_folders():
    """Scratch copies a test leaves (runs it never closes) are removed after it."""
    with scratch_cleanup():
        yield


# --- the copy of his real database, pointed at stand-ins (after the gate's fix round) ------------
REFUSE_HIS_PATHS: list = []  # conftest.his_paths_refused puts the running test's arm() here


def his_db_copy(folder: Path, fixture: Path) -> Path:
    """A copy of the read-only master ``fixture`` in ``folder`` (its playlist XML beside it) with
    every track row pointed at a stand-in place: the same path under ``folder/his`` (doubled rows
    stay doubled, nothing there exists until the test makes it). No row names a place of his, so the
    test behaves the same whether his drives are plugged in or not; from here on the test's looks at
    a place of his are refused (conftest.his_paths_refused)."""
    import shutil

    from librarian import rb_db

    folder.mkdir(parents=True, exist_ok=True)
    db = folder / "master.db"
    shutil.copyfile(fixture, db)
    os.chmod(db, 0o644)
    xml = fixture.with_name("masterPlaylists6.xml")
    if xml.exists():
        shutil.copyfile(xml, folder / xml.name)
    import sqlcipher3

    con = sqlcipher3.connect(str(db))
    con.execute(f"PRAGMA key = '{rb_db._key()}'")
    try:
        con.execute("UPDATE djmdContent SET FolderPath = ? || CASE WHEN substr(FolderPath, 1, 1) = '/' "
                    "THEN '' ELSE '/' END || FolderPath WHERE FolderPath IS NOT NULL", (str(folder / "his"),))
        con.commit()
    finally:
        con.close()
    for arm in REFUSE_HIS_PATHS:
        arm()
    return db
