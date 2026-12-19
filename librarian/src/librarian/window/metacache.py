"""The metadata cache (ruling G6), and the cloud-only file test (ruling G13).

Tags and length per (path, size, modified time) in a small SQLite file under
the app's own folder in Application Support. It is only a cache: deleting it
costs time, nothing else. It is never stored inside the library (or anywhere on
the library's drive).

A file with the dataless flag (an iCloud placeholder) is never read: the cache
returns it marked ``cloud`` ("in iCloud, not on this Mac") without opening it.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Callable

from ..metadata import read_meta
from ..paths import norm_key

CACHE_NAME = "metadata-cache.sqlite"
SF_DATALESS = 0x40000000  # macOS: the file's bytes are not on this Mac (iCloud placeholder)
CLOUD_ONLY = "in iCloud, not on this Mac"
IDENT = "ident_l7a"  # the audio identities (L7, L7a)
FIELDS = ("artist", "title", "genre", "bpm", "key", "bitrate_kbps", "lossless", "length_s")


def is_cloud_only(path: Path, st: os.stat_result | None = None) -> bool:
    """True for an iCloud placeholder. Looks at the folder entry only (lstat)."""
    st = st if st is not None else os.lstat(path)
    return bool(getattr(st, "st_flags", 0) & SF_DATALESS)


def _on_same_drive(a: Path, b: Path) -> bool:
    def dev(p: Path):
        p = Path(p)
        while not p.exists() and p != p.parent:
            p = p.parent
        return p.stat().st_dev

    try:
        return dev(a) == dev(b)
    except OSError:
        return False


class CacheRefused(ValueError):
    pass


class MetaCache:
    """Read-through cache: ``get(path)`` answers from the cache when the file's
    size and modified time match, else reads the tags and stores them."""

    def __init__(self, db_path: Path, *, library: Path | None = None,
                 reader: Callable[[Path], object] = read_meta, internal: Path | None = None) -> None:
        self.db_path = Path(db_path).absolute()
        if library is not None:
            lib = Path(library).absolute()
            if self.db_path == lib or lib in self.db_path.parents:
                raise CacheRefused("The metadata cache is never kept inside the library.")
            if internal is not None and lib.exists() and not _on_same_drive(lib, internal) \
                    and _on_same_drive(self.db_path, lib):
                raise CacheRefused("The metadata cache is never kept on the library's drive.")
        self.reader = reader
        self.hits = self.misses = self.cloud = 0
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._con.execute(
            "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, path TEXT, size INTEGER, "
            "mtime_ns INTEGER, artist TEXT, title TEXT, genre TEXT, bpm TEXT, key_ TEXT, "
            "bitrate_kbps INTEGER, lossless INTEGER, length_s REAL)")
        # L7: where the audio starts, its length and its SHA-256 (NULLs: "cannot tell"). Its own
        # table since L7a (the hash covers how the bytes play too): rows of the older table
        # "ident" are never read, so no answer worked out the old way is used again.
        self._con.execute(
            f"CREATE TABLE IF NOT EXISTS {IDENT} (key TEXT PRIMARY KEY, path TEXT, size INTEGER, "
            "mtime_ns INTEGER, start INTEGER, length INTEGER, sha256 TEXT)")
        self._con.commit()
        self.identified = 0  # how many files had their audio read (tests use it)

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None

    def get(self, path: Path) -> dict | None:
        """Tags and length for ``path``; None when the file is not there. A cloud-only
        file comes back as ``{"cloud": True, ...}`` and is never opened."""
        path = Path(path)
        try:
            st = os.lstat(path)
        except OSError:
            return None
        base = {"path": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns}
        if is_cloud_only(path, st):
            self.cloud += 1
            return {**base, "cloud": True, "note": CLOUD_ONLY}
        k = norm_key(path)
        with self._lock:
            row = self._con.execute(
                "SELECT size, mtime_ns, artist, title, genre, bpm, key_, bitrate_kbps, lossless, length_s "
                "FROM meta WHERE key = ?", (k,)).fetchone()
        if row is not None and row[0] == st.st_size and row[1] == st.st_mtime_ns:
            self.hits += 1
            vals = dict(zip(FIELDS, row[2:]))
            vals["lossless"] = bool(vals["lossless"])
            return {**base, **vals, "cloud": False, "cached": True}
        self.misses += 1
        m = self.reader(path)
        vals = {f: getattr(m, f, None) for f in FIELDS}
        vals["lossless"] = bool(vals["lossless"])
        with self._lock:
            self._con.execute(
                "INSERT OR REPLACE INTO meta VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (k, str(path), st.st_size, st.st_mtime_ns, vals["artist"], vals["title"], vals["genre"],
                 vals["bpm"], vals["key"], vals["bitrate_kbps"], int(vals["lossless"]), vals["length_s"]))
            self._con.commit()
        return {**base, **vals, "cloud": False, "cached": False}

    def identity(self, path: Path, *, identify: Callable | None = None):
        """``librarian.audioid.audio_identity`` of ``path`` through the cache (window ruling L7), by
        (path, size, modified time): a file whose size or time has changed is worked out
        again. None ("cannot tell") is kept too. A cloud-only file is never opened."""
        from ..audioid import Identity, audio_identity

        path = Path(path)
        try:
            st = os.lstat(path)
        except OSError:
            return None
        if is_cloud_only(path, st):
            return None
        k = norm_key(path)
        with self._lock:
            row = self._con.execute(f"SELECT size, mtime_ns, start, length, sha256 FROM {IDENT} WHERE key = ?",
                                    (k,)).fetchone()
        if row is not None and row[0] == st.st_size and row[1] == st.st_mtime_ns:
            return Identity(row[0], row[1], row[2], row[3], row[4]) if row[4] else None
        self.identified += 1
        got = (identify or audio_identity)(path)
        size, mtime = (got.size, got.mtime_ns) if got is not None else (st.st_size, st.st_mtime_ns)
        with self._lock:
            self._con.execute(f"INSERT OR REPLACE INTO {IDENT} VALUES (?,?,?,?,?,?,?)",
                              (k, str(path), size, mtime, got.audio_start if got else None,
                               got.audio_length if got else None, got.sha256 if got else None))
            self._con.commit()
        return got

    def count(self) -> int:
        with self._lock:
            return self._con.execute("SELECT count(*) FROM meta").fetchone()[0]
