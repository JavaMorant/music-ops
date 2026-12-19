"""Made-up play facts in a Rekordbox test database (the History and Sets pages).

Builds on ``rb_testdb`` (the real schema's DDL, no rows of his): tracks with a
title, artist, genre, tempo, key, dates and cues; history lists and their entries.
Every value here is invented.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from rb_testdb import ins


def _named(c, table: str, column: str, name: str | None, prefix: str) -> str | None:
    if not name:
        return None
    row = c.execute(f'SELECT ID FROM "{table}" WHERE "{column}" = ?', (name,)).fetchone()
    if row:
        return row[0]
    n = c.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    rid = f"{prefix}{n + 1}"
    ins(c, table, ID=rid, **{column: name}, UUID=f"u-{prefix}{n + 1}", rb_local_usn=5)
    return rid


def add_play_track(db: Path, cid: str, path: str, *, title: str | None = None, artist: str | None = None,
                   genre: str | None = None, bpm: float | None = None, key: str | None = None,
                   length: int = 200, plays: int = 0, rating: int = 0, cues: int = 0,
                   added: str | None = "2026-06-21", file_date: str | None = None,
                   deleted: int = 0, conn: sqlite3.Connection | None = None) -> None:
    c = conn or sqlite3.connect(db)
    ins(c, "djmdContent", ID=cid, FolderPath=path, FileNameL=path.rsplit("/", 1)[-1], Title=title,
        ArtistID=_named(c, "djmdArtist", "Name", artist, "ar"),
        GenreID=_named(c, "djmdGenre", "Name", genre, "gn"),
        KeyID=_named(c, "djmdKey", "ScaleName", key, "ky"),
        BPM=int(round(bpm * 100)) if bpm else 0, Length=length, DJPlayCount=plays, Rating=rating,
        StockDate=added, DateCreated=file_date, FileSize=1000, UUID=f"u-c{cid}", rb_local_usn=50,
        rb_local_synced=0, ContentLink=14, rb_local_deleted=deleted)
    for i in range(cues):
        ins(c, "djmdCue", ID=f"cue-{cid}-{i}", ContentID=cid, InMsec=1000 * i, Kind=1,
            UUID=f"u-q{cid}-{i}", rb_local_usn=70)
    if conn is None:
        c.commit()
        c.close()


def add_history(db: Path, hid: str, name: str, made: str, items: list[str], *, deleted: int = 0,
                folder: bool = False, conn: sqlite3.Connection | None = None) -> None:
    """A history list ``name`` made at ``made`` ("2026-12-03 18:03:23"), holding ``items`` in order."""
    c = conn or sqlite3.connect(db)
    ins(c, "djmdHistory", ID=hid, Name=name, Attribute=1 if folder else 0, ParentID="202612",
        DateCreated=made, UUID=f"u-h{hid}", rb_local_usn=80, rb_local_deleted=deleted,
        created_at=made + ".000 +00:00")
    for n, cid in enumerate(items, 1):
        ins(c, "djmdSongHistory", ID=f"sh-{hid}-{n}", HistoryID=hid, ContentID=cid, TrackNo=n,
            UUID=f"u-sh{hid}-{n}", rb_local_usn=81)
    if conn is None:
        c.commit()
        c.close()
