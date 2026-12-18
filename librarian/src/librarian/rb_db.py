"""rb_db: the one door to Rekordbox's database (rulings W1-W14, version 4, 17 Dec 2026).

Every write to master.db goes through this module, and the live file is never opened
with SQLite: readers get a ``snapshot()`` (a private copy), and writes are made on a
scratch copy of a verified backup, then swapped in by rename as the very last step.

A run, in the order W9 gives (the engine interleaves its file moves):

    run = DbRun(live_db, run_dir, record=...)   # record(section) makes the journal durable
    run.prepare()            # guard a,b,c,f -> backup + SHA-256 proof -> guard d,e on the
                             # backup -> scratch copy made from the backup (no XML)
    run.apply(edits)         # edits on scratch, read back, committed; journaled via record()
    ... engine moves files ...
    run.verify(moved)        # W8 first bullet
    warnings = run.swap()    # temp file + F_FULLFSYNC -> journal hashes -> final guard
                             # and re-hash -> os.replace -> probes again
    run.close()

``apply(edits, commit=False)`` is the rehearsal (flush, read back, roll back).
Recovery (W10) and logical undo (W13) decisions live in ``rb_undo``; the database work
they imply is done here.

Journal records (W12), one dict per edit, all IDs as strings:
  relink         old_path, new_path, rows: [{id, old_folder_path, old_file_name,
                 new_folder_path, new_file_name}]
  genre          track_id, genre, old_genre_id, new_genre_id, genre_created
  playlist_add   playlist_id, track_id, entry_id, track_no, skipped
  playlist_create playlist_id, parent_id, name, created
  track_add      path, track_id, title
  repoint (6)    one per playlist entry: entry_id, playlist_id, dropped_id, keeper_id,
                 mode "in_place" | "removed", track_no, removed_row (every column, mode
                 "removed" only), renumbered (mode "removed"), keeper_choice (when the
                 copy that stays has two rows)
  merge_stats (7) one per copy that stays: dropped_id (the first), dropped_ids, keeper_id,
                 plays_added, old_plays, old_rating, merged_rating, keeper_choice, parts
  mytag_move (8), history_move (9)  one per row moved: row_id, tag_id | history_id,
                 dropped_id, keeper_id, keeper_choice
  take_library_copy (10) old_path, new_path, library_copy, moved_id, spare_ids, rows (as
                 relink), old_genre_id, new_genre_id
Reversal records written by an undo: relink_rows (rows as relink), genre_back (as genre),
entry_remove {entry_id, playlist_id, track_no}, repoint_back {entry_id, from_id, to_id},
stats_back {track_id, plays_subtract, rating_from, rating_to}, entry_reinsert {row,
playlist_id, track_no; placed_at, appended, shifted once applied}, mytag_back and
history_back {row_id, from_id, to_id}.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import tempfile
from pathlib import Path
from typing import Callable
from uuid import uuid4

from . import __version__
from .rb_edits import (  # noqa: F401  (re-exported: the edit types live beside the door)
    ADD_DEFAULTS, ADD_SUFFIXES, EDIT_TYPES, AddToPlaylist, AddTrack, CreatePlaylist, MergeStats, MoveHistory,
    MoveMyTags, MovePlaces, PathIndex, RbError, Relink, SetGenre, TakeLibraryCopy, _Edits, _REVERSALS, _text,
    edit_from_dict, edit_to_dict, expected_counts, fold, holds, is_noop, nfc, place, same_place, side_problems,
    side_rows,
)
from .rb_probes import Probes, real_probes

KNOWN_FINGERPRINTS = {"2733b542f808b6a3": "Rekordbox 7.2.14 (47 tables, 752 columns), 17 Dec 2026"}
SWAP_TMP_PREFIX = ".librarian-swap-"  # no master.db* pattern matches it
SCRATCH_PREFIX = "librarian-rb-scratch-"
SNAP_PREFIX = "librarian-rb-snap-"
BACKUP_DIR = "rekordbox-db"  # a run's (or an undo's) backup folder
XML_NAME = "masterPlaylists6.xml"
OUT_SWAPPED, OUT_NOT_SWAPPED, OUT_UNDO_PARTIAL = "swapped", "not swapped", "undo-partial"
GB = 1 << 30
_SQLITE_HEADER = b"SQLite format 3\x00"
COUNT_TABLES = {"tracks": "djmdContent", "cues": "djmdCue", "entries": "djmdSongPlaylist",
                "mytags": "djmdSongMyTag", "history": "djmdSongHistory"}


POST_SWAP_WARNING = ("Rekordbox started while the library was being updated. Quit Rekordbox without "
                     "changing anything, then run  librarian rekordbox-status --library <your library>  : "
                     "it checks that the changes are in the library.")


PROGRAMS_UNREADABLE = ("The librarian could not see which programs are running just now, so it cannot tell whether "
                       "Rekordbox is still running. Quit Rekordbox if it is open, wait a moment and try again.")
HOLDERS_UNREADABLE = ("The librarian could not see which programs have files open just now, so it cannot tell "
                      "whether another program has your Rekordbox library open. Wait a moment and try again.")


class RbRefused(RbError):
    """A guard check refused the write before anything changed (W4)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class RbNotSwapped(RbError):
    """Failure before the swap: the live database has not changed (W9 partial apply)."""

    def __init__(self, problem: str) -> None:
        self.problem = problem
        super().__init__(
            f"{problem} Your Rekordbox library was not changed. Press Undo to put any moved "
            "files back, and do not use Relocate in Rekordbox meanwhile.")


class RbSwapError(RbError):
    """Failure at or after the swap. Never "run undo": it is settled by hashes (W10)."""


# --- durable files -------------------------------------------------------------
def fullfsync(fd: int) -> None:
    """F_FULLFSYNC: on macOS plain fsync does not flush the drive (W8)."""
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):
        os.fsync(fd)


def fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        fullfsync(fd)
    finally:
        os.close(fd)


def write_json_durable(path: Path, data) -> None:
    """Temp file, F_FULLFSYNC, rename, then flush the folder: for journals (W8, W12)."""
    path = Path(path)
    if path.suffix != ".json":  # a journal, never anything else (never-delete, R12)
        raise RbError(f"internal: write_json_durable writes only .json files, not {path.name}")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=2))
        f.flush()
        fullfsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_plain(src: Path, dst: Path, *, sync: bool = False) -> str:
    """Copy with plain reads (never SQLite), returning the SHA-256 of the bytes copied."""
    h = hashlib.sha256()
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        for chunk in iter(lambda: fi.read(1 << 20), b""):
            h.update(chunk)
            fo.write(chunk)
        fo.flush()
        if sync:
            fullfsync(fo.fileno())
    return h.hexdigest()


# --- locating and reading --------------------------------------------------------
def locate_db(home: Path) -> Path | None:
    """The library's master.db from Rekordbox's own options.json (W3).

    Only the ``db-path`` value is taken and nothing from the file is logged: it also
    holds key material. No options.json or no database: None (no Rekordbox library).
    """
    opt = Path(home) / "Library" / "Application Support" / "Pioneer" / "rekordboxAgent" / "storage" / "options.json"
    try:
        with open(opt, encoding="utf-8") as f:
            data = json.load(f)
        value = next((v for k, v in data.get("options", []) if k == "db-path"), None)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    return path if path.is_file() else None


def _is_encrypted(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(16) != _SQLITE_HEADER


def _key() -> str:
    with quiet_pyrekordbox():
        from pyrekordbox.db6.database import BLOB
        from pyrekordbox.utils import deobfuscate

        return deobfuscate(BLOB)


def _in_temp(path: Path) -> bool:
    return os.path.realpath(path).startswith(os.path.realpath(tempfile.gettempdir()) + os.sep)


_LIVE_SEEN: set[str] = set()  # live databases this process was given (snapshot, a run)


def _is_live(path: Path) -> bool:
    """The very file of a live library: the located one or one this process was given."""
    live = {*_LIVE_SEEN}
    with contextlib.suppress(Exception):
        found = locate_db(Path.home())
        if found is not None:
            live.add(str(found))
    for other in live:
        with contextlib.suppress(OSError):
            if os.path.samefile(path, other):
                return True
    return False


def _tool_copy(path: Path, *, prefixes: tuple[str, ...], backup_ok: bool) -> bool:
    """A copy by identity as well as by location (W1): not the live library's file, a
    single link to its bytes, and in a folder the tool made (a temp folder named with
    one of ``prefixes``, or, when ``backup_ok``, a run's ``rekordbox-db`` folder)."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    parent = Path(os.path.realpath(path)).parent
    made = (_in_temp(parent / "x") and parent.name.startswith(prefixes)) or (
        backup_ok and parent.name == BACKUP_DIR)
    return made and st.st_nlink == 1 and not _is_live(path)


def _assert_copy(path: Path) -> None:
    """Plain SQL opens only copies: a snapshot or scratch copy in the tool's own temp
    folder, or a run's verified backup (``<run>/rekordbox-db/``). Never the live library (W1)."""
    if not _tool_copy(path, prefixes=(SNAP_PREFIX, SCRATCH_PREFIX), backup_ok=True):
        raise RbError(f"internal: the librarian only reads copies of a Rekordbox library, not {path}")


def _connect(path: Path):
    """A plain SQL connection to a COPY: sqlcipher3 for his encrypted file, sqlite3 for
    the unencrypted test database. Never a pyrekordbox database (W1)."""
    _assert_copy(path)
    if _is_encrypted(path):
        import sqlcipher3

        con = sqlcipher3.connect(str(path))
        con.execute(f"PRAGMA key = '{_key()}'")
    else:
        con = sqlite3.connect(str(path))
    return con


@contextlib.contextmanager
def reader(path: Path):
    """``q(sql, params)`` over a copy; the connection is closed on exit."""
    con = _connect(path)
    try:
        yield lambda sql, params=(): con.execute(sql, params).fetchall()
    finally:
        con.close()


class Snapshot:
    """A private copy of the live library, read with plain SQL (W2)."""

    def __init__(self, folder: Path, path: Path) -> None:
        # It removes its folder on close, so it must be a snapshot folder of its own.
        if not (_in_temp(folder) and Path(folder).name.startswith(SNAP_PREFIX)
                and Path(path).parent == Path(folder)):
            raise RbError(f"internal: the librarian only reads copies of a Rekordbox library, not {path}")
        self.folder, self.path = folder, path
        self._con = _connect(path)

    def query(self, sql: str, params=()) -> list:
        return self._con.execute(sql, params).fetchall()

    def close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None
        shutil.rmtree(self.folder, ignore_errors=True)

    def __enter__(self) -> Snapshot:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _stat_sig(db: Path) -> tuple:
    sig = []
    for p in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        try:
            st = p.stat()
            sig.append((st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            sig.append(None)
    return tuple(sig)


def snapshot(live_db: Path, *, tries: int = 3) -> Snapshot:
    """Copy master.db (plus -wal and -shm when present) into a private temp folder with
    plain reads, retrying while the live files' size or time move; integrity_check on
    the copy. The live file is never opened with SQLite."""
    live_db = Path(live_db)
    _LIVE_SEEN.add(str(live_db))
    for _ in range(tries):
        folder = Path(tempfile.mkdtemp(prefix=SNAP_PREFIX))
        snap, ok = None, False
        try:  # a copy that cannot be made, opened or checked leaves nothing behind
            before = _stat_sig(live_db)
            for suffix in ("", "-wal", "-shm"):
                src = live_db.with_name(live_db.name + suffix)
                if src.exists():
                    _copy_plain(src, folder / src.name)
                    os.chmod(folder / src.name, 0o600)
            if _stat_sig(live_db) == before and (folder / live_db.name).is_file():
                snap = Snapshot(folder, folder / live_db.name)
                ok = snap.query("PRAGMA integrity_check")[0][0] == "ok"
                if ok:
                    return snap
        except RbError:  # the tool's own internal refusal: never hidden
            raise
        except Exception:  # unreadable, torn or missing: try again, then the plain error below
            pass
        finally:
            if not ok:
                if snap is not None:
                    snap.close()
                shutil.rmtree(folder, ignore_errors=True)
    raise RbError("Could not take a clean copy of your Rekordbox library (it kept changing "
                  "or the copy failed its check). Try again in a minute.")


def fingerprint(q) -> tuple[str, int, int]:
    """Hash over table names, column names and declared types (W11)."""
    rows = []
    tables = [r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for t in tables:
        for _cid, name, typ, *_ in q(f'PRAGMA table_info("{t}")'):
            rows.append(f"{t}|{name}|{typ}")
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16], len(tables), len(rows)


def counts(q) -> dict[str, int]:
    return {k: q(f'SELECT count(*) FROM "{t}"')[0][0] for k, t in COUNT_TABLES.items()}


NEVER_CHANGED = ("djmdCue", "djmdSongMyTag", "djmdSongHistory")  # W8: only edits 8 and 9 move a link row


# --- the guard (W4) ---------------------------------------------------------------
_OPEN_RB: list = []  # the one pyrekordbox database this process may hold (W1)


def live_refusals(live_db: Path, probes: Probes, *, backup_dir: Path | None = None,
                  space: bool = True) -> list[RbRefused]:
    """Probes a, b, c (and f when ``space``) on the live folder, without opening the
    database. Every reason found, each with a sentence a DJ can act on."""
    live_db = Path(live_db)
    out = []
    if _OPEN_RB:
        out.append(RbRefused("own-reader", "The librarian itself still has a library copy open. "
                             "Close other librarian windows and try again."))
    try:  # probes never crash and never pass by accident: a list that cannot be read refuses
        procs = probes.processes()
    except Exception:  # noqa: BLE001
        procs = None
        out.append(RbRefused("running", PROGRAMS_UNREADABLE))
    if procs:
        hint = ""
        if all(p.lower() != "rekordbox" for p in procs):
            hint = (" Rekordbox's helper is still running after the app closed: wait a minute, "
                    "or quit 'rekordboxAgent' in Activity Monitor.")
        out.append(RbRefused("running", f"Rekordbox is still running ({', '.join(sorted(set(procs)))}). "
                             f"Quit Rekordbox and try again.{hint}"))
    side = [live_db.with_name(live_db.name + s) for s in ("", "-wal", "-shm")]
    try:
        held = probes.holders(side)
    except Exception:  # noqa: BLE001
        held = None
        out.append(RbRefused("held", HOLDERS_UNREADABLE))
    if held:
        out.append(RbRefused("held", f"Another program has your Rekordbox library open "
                             f"({', '.join(held)}). Close it and try again."))
    if probes.side_files(live_db):
        out.append(RbRefused("side-files", "Rekordbox has not finished closing your library "
                             "(its working files are still beside it). Open Rekordbox, quit it "
                             "normally, wait a minute and try again."))
    if space:
        size = sum(p.stat().st_size for p in side if p.exists())
        need_internal, need_backup = 3 * size + GB, 2 * size
        if probes.free_bytes(Path(tempfile.gettempdir())) < need_internal:
            out.append(RbRefused("space", f"Not enough free space on this Mac: the library update "
                                 f"needs {need_internal / GB:.1f} GB free. Free some space and try again."))
        if backup_dir is not None and probes.free_bytes(Path(backup_dir)) < need_backup:
            out.append(RbRefused("space", f"Not enough free space on the drive that keeps the "
                                 f"backups: it needs {need_backup / GB:.1f} GB free."))
    return out


def check_live(live_db: Path, probes: Probes, **kw) -> None:
    found = live_refusals(live_db, probes, **kw)
    if found:
        raise found[0]


def row_refusals(q, known: dict | None = None) -> tuple[str, list[RbRefused]]:
    """Probes d and e, read on the verified backup (never on the live file)."""
    known = KNOWN_FINGERPRINTS if known is None else known
    fp, _, _ = fingerprint(q)
    out = []
    if fp not in known:
        out.append(RbRefused("format", f"Rekordbox has changed its database format (fingerprint "
                             f"{fp}). Nothing was changed: the librarian must be checked against "
                             "this Rekordbox version before it writes to the library again."))
    signs = []
    if q("SELECT count(*) FROM djmdPlaylist WHERE ID = '100000'")[0][0]:
        signs.append("the Cloud Library Sync playlist exists")
    if q("SELECT count(*) FROM djmdContent WHERE rb_local_synced = 1 OR usn IS NOT NULL")[0][0]:
        signs.append("tracks are marked as synced")
    if signs:
        out.append(RbRefused("cloud", f"Rekordbox Cloud Library Sync looks switched on "
                             f"({'; '.join(signs)}). The librarian only writes to a library that is "
                             "not synced, so nothing was changed."))
    return fp, out


# --- backup and scratch (W5, W6) ----------------------------------------------------
def backup(live_db: Path, backup_dir: Path) -> dict:
    """Copy master.db and masterPlaylists6.xml into the run folder and prove the copy by
    SHA-256. Any mismatch aborts before anything has changed. Never pruned."""
    live_db = Path(live_db)
    try:  # never parents=True: an unmounted drive must not become a folder on this Mac
        backup_dir.mkdir(exist_ok=False)
    except FileNotFoundError:
        raise RbRefused("no-runs-folder", f"The drive that keeps the librarian's runs folder "
                        f"({backup_dir.parent.parent}) is not connected. Connect it and try again.") from None
    dst = backup_dir / live_db.name
    before = sha256_file(live_db)
    copied = _copy_plain(live_db, dst, sync=True)
    if copied != before or sha256_file(dst) != before:
        raise RbRefused("backup", "The backup of your Rekordbox library did not match the library "
                        "(Rekordbox may have written to it meanwhile). Nothing was changed; try again.")
    xml_src, xml_dst = live_db.with_name(XML_NAME), None
    if xml_src.exists():
        xml_dst = backup_dir / XML_NAME
        _copy_plain(xml_src, xml_dst, sync=True)
    fsync_dir(backup_dir)
    return {"backup": str(dst), "backup_xml": str(xml_dst) if xml_dst else None, "before_hash": before}


STALE_AFTER = 24 * 3600  # seconds


def sweep_stale(now: float | None = None) -> list[str]:
    """Remove scratch and snapshot folders this tool made (its own name prefixes, directly
    in its own temp folder) that are more than a day old: what a killed process left.
    Nothing else: not a fresh one (a run may be using it), not a file, not a link, not
    a folder named otherwise or kept anywhere else."""
    import time

    now = time.time() if now is None else now
    removed = []
    try:
        entries = list(os.scandir(tempfile.gettempdir()))
    except OSError:
        return removed
    for e in entries:
        if not e.name.startswith((SCRATCH_PREFIX, SNAP_PREFIX)) or not e.is_dir(follow_symlinks=False):
            continue
        try:  # its newest time, the folder's or any file's in it
            newest = max([e.stat(follow_symlinks=False).st_mtime]
                         + [f.stat(follow_symlinks=False).st_mtime for f in os.scandir(e.path)])
        except OSError:
            continue
        if now - newest > STALE_AFTER:
            shutil.rmtree(e.path, ignore_errors=True)
            removed.append(e.path)
    return removed


def make_scratch(backup_db: Path, expect_hash: str) -> Path:
    """The scratch copy, made FROM the verified backup into a private temp folder on the
    internal disk, without the playlist XML (so pyrekordbox never rewrites one)."""
    folder = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX))
    dst = folder / "master.db"
    if _copy_plain(backup_db, dst) != expect_hash:
        shutil.rmtree(folder, ignore_errors=True)
        raise RbRefused("backup", "The working copy did not match the backup. Nothing was changed; try again.")
    os.chmod(dst, 0o644)
    return dst


def _is_scratch(path: Path) -> bool:
    """A scratch copy (or a snapshot, for a rehearsal) the tool made, by identity as well
    as location, with no playlist XML beside it."""
    real = os.path.realpath(path)
    return (_tool_copy(path, prefixes=(SCRATCH_PREFIX, SNAP_PREFIX), backup_ok=False)
            and not os.path.exists(os.path.join(os.path.dirname(real), XML_NAME)))


@contextlib.contextmanager
def quiet_pyrekordbox():
    """Hold pyrekordbox's logger at ERROR while the tool uses it: its debug log prints
    the database key, and its warnings (no playlist XML beside a scratch copy, no
    Pioneer folder) are about the tool's own copies and must not reach him."""
    log = logging.getLogger("pyrekordbox")
    old_level = log.level
    log.setLevel(logging.ERROR)
    try:
        yield
    finally:
        log.setLevel(old_level)


@contextlib.contextmanager
def _rb_open(path: Path):
    """The only pyrekordbox open in the package: one at a time, scratch or test paths only."""
    if _OPEN_RB:
        raise RbError("internal: a second pyrekordbox database was about to be opened")
    if not _is_scratch(path):
        raise RbError(f"internal: pyrekordbox may only open a scratch copy, not {path}")
    with quiet_pyrekordbox():
        from pyrekordbox import Rekordbox6Database

        db = Rekordbox6Database(path=path, unlock=_is_encrypted(path))
        db._librarian_path = Path(path)
        _OPEN_RB.append(db)
        try:
            yield db
        finally:
            try:
                if db.session is not None:
                    db.close()
            finally:
                db.engine.dispose()  # side files go only after dispose
                _OPEN_RB.clear()


def _commit(db) -> None:
    """The one place that sets aside pyrekordbox's running-process check, and only for a
    scratch or test path (W6). Rekordbox itself is kept out by the guard."""
    import pyrekordbox.db6.database as rbmod

    if not _is_scratch(db._librarian_path) or db.playlist_xml is not None:
        raise RbError("internal: commit refused: not a scratch copy without playlist XML")
    orig = rbmod.get_rekordbox_pid
    rbmod.get_rekordbox_pid = lambda raise_exec=False: 0
    try:
        db.commit()
    finally:
        rbmod.get_rekordbox_pid = orig


def run_edits(db_path: Path, items: list, *, commit: bool) -> list[dict]:
    """Apply edits (dataclasses) or undo reversals (dicts) to a scratch copy, read every
    one back, then commit through ``_commit`` or, for a rehearsal, roll back."""
    with _rb_open(db_path) as db:
        if type(db.registry).__update_sequence__:
            raise RbError("internal: pyrekordbox's change buffer was not empty before the edits")
        ed = _Edits(db)
        try:
            records = []
            for item in items:
                kind = item["type"] if isinstance(item, dict) else item.type
                if kind not in (_REVERSALS if isinstance(item, dict) else EDIT_TYPES):
                    raise RbError(f"internal: {kind!r} cannot be applied here")
                done = getattr(ed, kind)(item)
                records += done if isinstance(done, list) else [done]  # edit 6: one record per entry
            db.flush()
            q = lambda sql, p=None: db.session.execute(_text(sql), p or {}).fetchall()  # noqa: E731
            bad = [f"{r['type']} {i + 1}" for i, r in enumerate(records) if holds(q, r) is False]
            if bad:
                raise RbError(f"These edits did not read back as intended: {', '.join(bad)}.")
            if commit:
                _commit(db)
            else:
                db.rollback()
        except BaseException:
            if db.session is not None:
                db.rollback()
            raise
    return records


def rehearse(live_db: Path, items: list) -> list[dict]:
    """"Print the edits": work them out on a snapshot (a private copy) and roll back.
    Nothing is committed anywhere (W6, W17)."""
    snap = snapshot(live_db)
    try:
        snap._con.close()  # pyrekordbox is the only connection while it works on the copy
        snap._con = None
        return run_edits(snap.path, items, commit=False)
    finally:
        snap.close()


# --- verify and swap (W8) ------------------------------------------------------------------
def verify(scratch: Path, records: list[dict], before_counts: dict, moved=(),
           before_side: dict | None = None) -> dict:
    """W8's checks on the committed scratch copy. ``moved`` is (from, to) per file moved;
    no row may still point at a ``from``. ``before_side`` (``side_rows`` of the backup)
    proves that no cue row changed and no My Tag or history row beyond what edits 8 and 9
    list (``side_problems``). Raises RbNotSwapped listing every problem."""
    scratch, problems = Path(scratch), []
    left = [n for n in os.listdir(scratch.parent) if n.startswith(scratch.name + "-")]
    if left:
        problems.append(f"working files remain after closing ({', '.join(left)}).")
    with reader(scratch) as q:
        if q("PRAGMA integrity_check")[0][0] != "ok":
            problems.append("the updated copy failed SQLite's integrity check.")
        after, exp = counts(q), expected_counts(before_counts, records)
        for k in COUNT_TABLES:
            if after[k] != exp[k]:
                problems.append(f"{k}: expected {exp[k]}, found {after[k]}.")
        if before_side is not None:
            problems += side_problems(before_side, side_rows(q, NEVER_CHANGED), records)
        for i, r in enumerate(records):
            if not is_noop(r) and holds(q, r) is not True:
                problems.append(f"edit {i + 1} ({r['type']}) does not read back as intended.")
        index = PathIndex(q("SELECT ID, FolderPath FROM djmdContent"))
    for r in records:  # every path the edits (or an undo's reversals) introduce
        new = ({row["new_folder_path"] for row in r["rows"]} if r["type"] in ("relink", "relink_rows",
                                                                            "take_library_copy")
               else {r["path"]} if r["type"] == "track_add" else set())
        problems += [f"{p} does not exist on disk." for p in sorted(new) if not os.path.exists(p)]
    for src, dst in moved:  # by real place, not the relink's spelling (W8, W15)
        if not same_place(src, dst) and index.at(src):
            problems.append(f"a track still points at {src}, which was moved.")
    if problems:
        raise RbNotSwapped("The library update failed its checks: " + " ".join(problems))
    return after


def swap(live_db: Path, scratch: Path, section: dict, record: Callable[[dict], None],
         probes: Probes) -> list[str]:
    """Swap the verified scratch copy in, in exactly W8's order. Returns warnings."""
    live_db, scratch = Path(live_db), Path(scratch)
    not_swapped = OUT_UNDO_PARTIAL if section.get("kind") == "undo" else OUT_NOT_SWAPPED
    tmp = live_db.with_name(f"{SWAP_TMP_PREFIX}{uuid4().hex[:12]}.tmp")
    try:
        after = sha256_file(scratch)
        if section.get("after_hash") not in (None, after):
            raise RbNotSwapped("The updated copy changed after it was checked.")
        section["after_hash"], section["temp_file"] = after, str(tmp)
        record(section)  # named before a byte is written, so settling can remove it (W10)
        if _copy_plain(scratch, tmp, sync=True) != after:
            raise RbNotSwapped("The copy written beside the library did not match.")
        os.chmod(tmp, stat.S_IMODE(live_db.stat().st_mode))
        record(section)
        found = live_refusals(live_db, probes, space=False)
        if found:
            raise RbNotSwapped(str(found[0]))
        if sha256_file(live_db) != section["before_hash"]:
            raise RbNotSwapped("Rekordbox changed the library while the update was being prepared.")
    except BaseException as exc:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        section["outcome"], section["temp_file"] = not_swapped, None
        with contextlib.suppress(Exception):
            record(section)
        if isinstance(exc, RbNotSwapped) or not isinstance(exc, Exception):
            raise
        raise RbNotSwapped(f"The update stopped before the swap ({exc}).") from exc
    try:
        os.replace(tmp, live_db)
        fsync_dir(live_db.parent)
        section["outcome"], section["temp_file"] = OUT_SWAPPED, None
        record(section)
    except BaseException as exc:
        said = exc.strerror if isinstance(exc, OSError) and exc.strerror else exc  # the disk's answer, no errno or path
        raise RbSwapError(f"The swap of your Rekordbox library was interrupted ({said}). Do not "
                          "press Undo: check the run, which settles it from the library's hashes.") from exc
    after = live_refusals(live_db, probes, space=False)
    if after:
        section["post_swap"] = [str(r) for r in after]
        with contextlib.suppress(Exception):  # swapped already: the warning must still reach him
            record(section)
        return [POST_SWAP_WARNING]
    return []


# --- a run -------------------------------------------------------------------------------
def new_section(kind: str, live_db: Path, probes: Probes) -> dict:
    """The journal's ``rekordbox_db`` section (W12), as plain JSON-safe data."""
    with quiet_pyrekordbox():
        import pyrekordbox

    return {"format": 1, "kind": kind, "live_db": str(live_db),
            "versions": {"librarian": __version__, "pyrekordbox": getattr(pyrekordbox, "__version__", "?"),
                         "rekordbox": probes.app_version()},
            "fingerprint": None, "backup": None, "backup_xml": None, "before_hash": None,
            "after_hash": None, "temp_file": None, "outcome": None, "settled": None,
            "edits": [], "post_swap": []}


class DbRun:
    """One database run (or undo) through the W9 order. ``record(section)`` must make the
    section durable in the run's journal before it returns."""

    def __init__(self, live_db: Path, run_dir: Path, *, record: Callable[[dict], None],
                 probes: Probes | None = None, kind: str = "run",
                 known_fingerprints: dict | None = None) -> None:
        self.live_db, self.run_dir, self.record = Path(live_db), Path(run_dir), record
        _LIVE_SEEN.add(str(self.live_db))
        self.probes = probes or real_probes()
        self.known = known_fingerprints
        self.section = new_section(kind, self.live_db, self.probes)
        self.scratch: Path | None = None
        self.before_counts: dict = {}
        self.before_side: dict | None = None

    def prepare(self) -> None:
        """Guard a, b, c, f -> backup and proof -> guard d, e on the backup -> scratch."""
        sweep_stale()  # working copies a killed run or undo left, more than a day old
        check_live(self.live_db, self.probes, backup_dir=self.run_dir)
        self.section.update(backup(self.live_db, self.run_dir / BACKUP_DIR))
        with reader(Path(self.section["backup"])) as q:
            fp, found = row_refusals(q, self.known)
            if found:
                raise found[0]
            self.before_counts = counts(q)
            self.before_side = side_rows(q, NEVER_CHANGED)
        self.section["fingerprint"] = fp
        self.scratch = make_scratch(Path(self.section["backup"]), self.section["before_hash"])
        self.record(self.section)

    def read_backup(self):
        """Plain SQL over the verified backup (for undo decisions)."""
        return reader(Path(self.section["backup"]))

    def apply(self, items: list, *, commit: bool = True) -> list[dict]:
        records = run_edits(self.scratch, items, commit=commit)
        if commit:  # the scratch copy is final now: its hash is the after-hash (W10)
            key = "edits" if self.section["kind"] == "run" else "reversals"
            self.section[key] = self.section.get(key, []) + records
            self.section["after_hash"] = sha256_file(self.scratch)
            self.record(self.section)
        return records

    def verify(self, moved=()) -> dict:
        key = "edits" if self.section["kind"] == "run" else "reversals"
        return verify(self.scratch, self.section.get(key, []), self.before_counts, moved, self.before_side)

    def swap(self) -> list[str]:
        return swap(self.live_db, self.scratch, self.section, self.record, self.probes)

    def close(self) -> None:
        if self.scratch is not None:
            shutil.rmtree(self.scratch.parent, ignore_errors=True)
            self.scratch = None
