"""The plan/apply/undo engine.

This is the one place in librarian that mutates the filesystem, and every line
of it is built around the safety invariants:

  * **Journal before execute.** The run is written to disk (status ``applying``,
    all actions ``pending``) before the first move, and re-flushed after every
    move. A crash leaves a journal that exactly reflects what happened.
  * **Never delete, never clobber.** Every action is a move; a move that would
    overwrite an existing file is refused. No file is ever removed.
  * **Fully reversible.** ``undo_run`` reverses the completed moves in reverse
    order and restores the rekordbox XML from its backup.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import hashlib
import os
import shutil
import stat
import unicodedata
from dataclasses import dataclass
import xml.etree.ElementTree as ET
from pathlib import Path

from . import rekordbox, tags
from .audioid import audio_identity
from .journal import (
    APPLIED,
    APPLYING,
    DONE,
    PENDING,
    REVERTED,
    UNDONE,
    Journal,
    JournalAction,
    JournalTagEdit,
    load_journal,
    new_run_id,
    write_journal,
)
from .model import COPY_IN, HOLD, PROOF_FIELDS, PROOF_FILES, QUARANTINE, WRITABLE_TAGS, Plan
from .rb_db import RbSwapError


class EngineError(RuntimeError):
    """A safety check failed; the filesystem was left untouched."""


class PartialApplyError(EngineError):
    """Apply failed *after* the run was journaled and some actions may already
    have executed. Distinct from a plain ``EngineError`` (which is raised by
    preflight, before anything changes): recovery here is ``undo <run_id>``, not
    a retry, and the caller must never report "nothing changed"."""

    def __init__(self, run_id: str, journal: "Journal", cause: BaseException) -> None:
        self.run_id = run_id
        self.journal = journal
        super().__init__(f"apply failed partway through run {run_id}: {cause}")
        self.__cause__ = cause


class DbSwapError(EngineError):
    """A Rekordbox database run failed AT or AFTER its swap (ruling W9). Never "run
    undo": the run is settled from the library's hashes (W10) before the next run or
    undo, and only then may it be undone."""

    def __init__(self, run_id: str, journal: "Journal", cause: BaseException) -> None:
        self.run_id = run_id
        self.journal = journal
        super().__init__(f"run {run_id}: {cause}")
        self.__cause__ = cause


class UndoPartialError(EngineError):
    """An undo of a database run stopped before its swap: the run is "undo-partial"
    and the same undo, run again, finishes it (ruling W13)."""


class LastRecordError(OSError):
    """The run's last record (its journal marked applied) could not be written, after every
    change was made: the engine does nothing after the swap but write that record. Still the
    disk's own OSError, of the same kind (a PermissionError stays one) with the same errno,
    strerror and filename, plus the run's id and its journal (after the recheck, FINAL)."""

    run_id: str | None = None
    journal: "Journal | None" = None

    @classmethod
    def of(cls, cause: OSError, run_id: str, journal: "Journal") -> "LastRecordError":
        kind = type(cause)
        sub = cls if issubclass(cls, kind) else _LAST_RECORD_KINDS.get(kind)
        if sub is None:
            sub = _LAST_RECORD_KINDS[kind] = type(cls.__name__, (cls, kind), {"__module__": __name__})
        err = (sub(cause.errno, cause.strerror, cause.filename, None, cause.filename2) if cause.errno is not None
               else sub(*cause.args))
        err.run_id, err.journal = run_id, journal
        return err


_LAST_RECORD_KINDS: dict[type, type] = {}


def _norm(path: Path) -> str:
    """Case-folded absolute path, for collision/containment comparisons.

    macOS volumes are case-insensitive but ``os.path.normcase`` is a no-op on
    POSIX, so we casefold explicitly, and NFC-normalise so a decomposed (NFD)
    filename from the filesystem compares equal to a composed (NFC) one from a
    tag or plan. This is deliberately conservative: on a case-sensitive volume
    it treats names differing only in case as colliding, which for a tool that
    writes to the library is the safe direction.
    """
    return unicodedata.normalize("NFC", os.path.abspath(path)).casefold()


def _same_existing_file(a: Path, b: Path) -> bool:
    """True if both exist and are the same file (e.g. a case-only rename on a
    case-insensitive volume), where moving a onto b is safe, not a clobber."""
    try:
        return a.exists() and b.exists() and a.samefile(b)
    except OSError:
        return False


def _nearest_existing(path: Path) -> Path:
    """The closest ancestor of ``path`` (or ``path`` itself) that exists."""
    p = path
    while not p.exists():
        if p.parent == p:  # reached the filesystem root
            return p
        p = p.parent
    return p


def _same_device(a: Path, b: Path) -> bool:
    """True if ``a`` and the nearest existing ancestor of ``b`` share a volume.

    A move across volumes can't be an atomic rename — stdlib would fall back to
    copy-then-delete, which is neither crash-safe nor a true move — so the
    engine refuses it rather than risk the source. (Quarantine and renames are
    in-library, so the same-device path is the normal one.)
    """
    try:
        return a.stat().st_dev == _nearest_existing(b).stat().st_dev
    except OSError:
        return False


def _is_real_dir(path: Path) -> bool:
    """A directory that is not a symlink — a dest the engine must never move into."""
    return path.is_dir() and not path.is_symlink()


def _safe_move(src: Path, dest: Path) -> None:
    """Move ``src`` -> ``dest`` without ever destroying data.

    Refuses if ``dest`` already exists as a *different* file or as a directory,
    or if the move would cross volumes. Creates parent directories. Handles a
    case-only rename on case-insensitive filesystems via a temporary
    intermediate so the bytes are never lost.
    """
    if not src.exists():
        raise EngineError(f"source missing, refusing to move: {src}")
    if _is_real_dir(dest):
        raise EngineError(f"destination is a directory, refusing to move into it: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not _same_device(src, dest):
        raise EngineError(
            f"refusing cross-volume move (not an atomic rename): {src} -> {dest}"
        )

    if dest.exists():
        if _same_existing_file(src, dest) and _norm(src) == _norm(dest):
            # Same file, different spelling — rename via a temp name in the
            # destination directory so we never have to delete anything. (A hard
            # link at dest is another name for the same bytes, not the same place:
            # renaming onto it would leave the temp name behind, so it is refused
            # below like any other file there.)
            tmp = dest.with_name(dest.name + ".librarian-rename-tmp")
            if tmp.exists():
                raise EngineError(f"rename temp already exists: {tmp}")
            os.rename(src, tmp)
            os.rename(tmp, dest)
            return
        raise EngineError(f"destination already exists, refusing to overwrite: {dest}")

    # Same-device, dest free: a pure rename. os.rename never copies or deletes.
    os.rename(src, dest)


def _within(root: Path, path: Path) -> bool:
    """True if ``path`` is ``root`` or sits beneath it (case-insensitive)."""
    root_n, path_n = _norm(root), _norm(path)
    return path_n == root_n or path_n.startswith(root_n + os.sep)


LIBRARY_AWAY = "Plug in the drive that holds your library. Nothing was changed."
SF_DATALESS = 0x40000000  # an iCloud placeholder: never opened (window ruling G13)
COPY_TMP_PREFIX = ".librarian-copyin-"


def _is_cloud_only(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_flags", 0) & SF_DATALESS)


def _preflight_copy_in(action, root: Path) -> None:
    """A copy-in's own checks (window ruling N6): the source is a real file on this
    Mac, the destination is free and inside the library, the holding folder's drive
    is there. Each refusal says what to do next."""
    src, dest = action.src, action.dest
    try:
        st = os.lstat(src)
    except OSError:
        raise EngineError(f"{src.name} is no longer at {src.parent}. Scan again; nothing was changed.") from None
    if _is_cloud_only(st):
        raise EngineError(f"{src.name} is in iCloud, not on this Mac. Download it in Finder, then scan again; "
                          "nothing was changed.")
    if not stat.S_ISREG(st.st_mode):
        raise EngineError(f"{src} is not a plain file (a folder or a link), so it is not filed. Nothing was changed.")
    if not _within(root, dest) or _norm(dest) == _norm(root):
        raise EngineError(f"The place chosen for {src.name} ({dest}) is outside your library {root}. "
                          "Nothing was changed.")
    if os.path.lexists(dest):
        raise EngineError(f"A file is already at {dest}. Scan again to choose another name; nothing was changed.")
    if not dest.parent.is_dir() and not _within(root, _nearest_existing(dest.parent)):
        raise EngineError(LIBRARY_AWAY)
    if not os.access(_nearest_existing(dest.parent), os.W_OK | os.X_OK):
        raise EngineError(f"The folder {dest.parent} in your library cannot be written: check its permissions in "
                          "Finder (Get Info). Nothing was changed.")
    why = _holding_refusal(Path(action.holding), root)
    if why:
        raise EngineError(why)


def _holding_refusal(holding: Path, root: Path) -> str | None:
    parts = holding.parts
    away = len(parts) > 2 and parts[1] == "Volumes" and not os.path.isdir(os.path.join(*parts[:3]))
    if not holding.is_absolute() or away:
        return (f"The holding folder ({holding}) cannot be reached: if it is on a drive, plug that drive in. "
                "Nothing was changed.")
    if _within(root, holding):
        return f"The holding folder ({holding}) is inside your library; choose one outside it. Nothing was changed."
    if not os.access(_nearest_existing(holding), os.W_OK | os.X_OK):
        return (f"The holding folder ({holding}) cannot be written: check its permissions in Finder (Get Info). "
                "Nothing was changed.")
    return None


def _preflight_hold(action, root: Path) -> None:
    """A hold's own checks (window ruling N8): a plain file on this Mac, outside the
    library, moved into the holding folder on the same drive, onto nothing."""
    src, dest, holding = action.src, action.dest, Path(action.holding)
    try:
        st = os.lstat(src)
    except OSError:
        raise EngineError(f"{src.name} is no longer at {src.parent}. Scan again; nothing was changed.") from None
    if _is_cloud_only(st):
        raise EngineError(f"{src.name} is in iCloud, not on this Mac, so it is not cleared. Nothing was changed.")
    if not stat.S_ISREG(st.st_mode):
        raise EngineError(f"{src} is not a plain file (a folder or a link), so it is not cleared. Nothing was changed.")
    if _within(root, src):
        raise EngineError(f"{src} is inside your library: only files outside it are cleared. Nothing was changed.")
    why = _holding_refusal(holding, root)
    if why:
        raise EngineError(why)
    if not _within(holding, dest) or _norm(dest) == _norm(holding):
        raise EngineError(f"The place chosen for {src.name} ({dest}) is outside the holding folder {holding}. "
                          "Nothing was changed.")
    if os.path.lexists(dest):
        raise EngineError(f"A file is already at {dest}. Scan again; nothing was changed.")
    if not _same_device(src, dest):
        raise EngineError(f"The holding folder ({holding}) is on another drive than {src.parent}, so {src.name} "
                          "cannot be moved there. Nothing was changed.")
    if action.library_copy is not None:
        why = _proof_refusal(action, root)
        if why:
            raise EngineError(why)


def _proof_refusal(action, root: Path) -> str | None:
    """W14.10 and window ruling L7: a cleared copy's entry takes the library copy only when
    the two files hold the same audio at the same place. The plan carries the proof (per
    file: size, modified time, where the audio starts, its length, its SHA-256); the run
    is refused, with nothing changed, when the two proofs differ in size, start, length or
    hash, or when either file's size or modified time on disk is not its proof's."""
    src, lib = action.src, Path(action.library_copy)
    again = "Scan again; nothing was changed."
    try:
        p = {k: {f: action.proof[k][f] for f in PROOF_FIELDS} for k in PROOF_FILES}
    except (KeyError, TypeError):
        return f"The check that {src.name} and your library copy hold the same audio is incomplete. {again}"
    for k, v in p.items():
        ints = [v[f] for f in PROOF_FIELDS if f != "sha256"]
        if (any(type(n) is not int or n < 0 for n in ints) or not isinstance(v["sha256"], str)
                or len(v["sha256"]) != 64 or v["audio_length"] <= 0 or 2 * v["audio_length"] < v["size"]
                or v["audio_start"] + v["audio_length"] > v["size"]):
            return f"The check that {src.name} and your library copy hold the same audio is not usable. {again}"
    if not _within(root, lib) or _norm(lib) == _norm(root):
        return f"Your library copy ({lib}) is not in your library {root}. Nothing was changed."
    if any(p["src"][f] != p["library_copy"][f] for f in ("size", "audio_start", "audio_length", "sha256")):
        return (f"{src.name} and your library copy {lib.name} do not hold the same audio at the same place, so its "
                "Rekordbox entry cannot take your library copy. Nothing was changed.")
    for path, k in ((src, "src"), (lib, "library_copy")):
        try:
            st = os.lstat(path)
        except OSError:
            return f"{path.name} is no longer at {path.parent}. {again}"
        if _is_cloud_only(st) or not stat.S_ISREG(st.st_mode):
            return f"{path} is not a plain file on this Mac now. {again}"
        if st.st_size != p[k]["size"] or st.st_mtime_ns != p[k]["mtime_ns"]:
            return f"{path.name} has changed since it was compared with the other copy. {again}"
    return None


def _shown_name(path: Path) -> str:
    return f"{path.name} in {path.parent.name}"


def _audio_refusal(action) -> str | None:
    """W14.10 and window ruling L7, checked by the engine itself: before anything of the
    run is made, the audio of both files is worked out again from their bytes (the core's
    ``audio_identity``, the one the window compares with) and must be the proof's, field by field. So a proof written
    by hand or taken from a stale cache never moves the entry he uses, with its cues, onto
    other audio. Its sentence, or None."""
    src = action.src
    for path, k in ((src, "src"), (Path(action.library_copy), "library_copy")):
        ident = audio_identity(path)
        if ident is None:
            return (f"The audio of {_shown_name(path)} cannot be worked out now, so the Rekordbox entry of {src.name} "
                    "cannot take your library copy. Scan again; nothing was changed.")
        if any(getattr(ident, f) != action.proof[k][f] for f in PROOF_FIELDS):
            return (f"The audio of {_shown_name(path)} is not the audio that was compared with the other copy, so "
                    f"the Rekordbox entry of {src.name} cannot take your library copy. Scan again; nothing was "
                    "changed.")
    return None


def _changed_while_working(journal: Journal) -> str | None:
    """Just before verify and the swap (W8, W14.10): each file of an edit 10 still has the
    size and modified time its proof gives (the cleared copy at its new place, the library
    copy where it is), so a file rewritten while the run's files moved is never the one
    the entry he uses is pointed at. A file that is gone is left to verify, which says so."""
    for e in journal.actions:
        a = e.action
        if a.kind != HOLD or a.library_copy is None or e.status != DONE:
            continue
        for path, k in ((a.dest, "src"), (Path(a.library_copy), "library_copy")):
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if (st.st_size, st.st_mtime_ns) != (a.proof[k]["size"], a.proof[k]["mtime_ns"]):
                where = f"{a.src.name} in the holding folder" if k == "src" else _shown_name(path)
                return (f"{where} changed while the run was working, so the Rekordbox entry of {a.src.name} cannot "
                        "take your library copy.")
    return None


# --- COPY-IN (window ruling N6) ----------------------------------------------------------
_RENAME_EXCL = 0x00000004  # renamex_np: fail if the destination exists (never replaces)


def _place_excl(tmp: Path, dest: Path) -> None:
    """Move ``tmp`` to ``dest`` in one rename that never replaces an existing file
    (macOS ``renamex_np`` with RENAME_EXCL). Where the drive does not support it, the
    destination is checked free just before a plain rename (the folder is the tool's
    own place in the library; the gap is microseconds)."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    except (OSError, AttributeError):
        libc = None
    if libc is not None:
        if libc.renamex_np(os.fsencode(tmp), os.fsencode(dest), _RENAME_EXCL) == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise EngineError(f"A file appeared at {dest} while filing; it was not replaced.")
        if err not in (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS):
            raise OSError(err, os.strerror(err), str(dest))
    if os.path.lexists(dest):
        raise EngineError(f"A file appeared at {dest} while filing; it was not replaced.")
    os.rename(tmp, dest)


def _fullfsync(fd: int) -> None:
    """F_FULLFSYNC (plain fsync does not flush the drive on macOS), falling back to fsync."""
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):
        os.fsync(fd)


def _flush_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        _fullfsync(fd)
    finally:
        os.close(fd)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_to_temp(src: Path, tmp: Path) -> None:
    """Copy ``src`` to a NEW file ``tmp`` (O_EXCL: never onto anything), flush it to the
    drive, then give it the source's times and mode."""
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
        for chunk in iter(lambda: fi.read(1 << 20), b""):
            fo.write(chunk)
        fo.flush()
        _fullfsync(fo.fileno())
    shutil.copystat(src, tmp)


def _free_in(folder: Path, name: str) -> Path:
    p = folder / name
    n = 2
    while os.path.lexists(p):
        p = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return p


def _copy_in(i: int, entry: JournalAction, journal: Journal) -> None:
    """One copy-in, every step journaled before it happens: copy to a hidden temp name
    in the destination folder and flush it; move it into place without replacing
    anything; compare the SHA-256 of the source and of the copy; then move the
    original into ``<holding>/<run id>/``, keeping its name. When the holding folder is
    on another drive than the original, the original stays where it is and the
    journal says so. A failure at any step leaves the original where it was (or in
    holding) and the run undoable."""
    a = entry.action
    root = journal.library_root
    if not Path(root).is_dir():
        raise EngineError(LIBRARY_AWAY)
    c = entry.copy = {"step": "copying", "tmp": str(a.dest.parent / f"{COPY_TMP_PREFIX}{journal.run_id}-{i}.tmp"),
                      "size": os.stat(a.src).st_size}
    tmp = Path(c["tmp"])
    write_journal(journal)
    a.dest.parent.mkdir(parents=True, exist_ok=True)  # inside the library (preflight), which is there
    _copy_to_temp(a.src, tmp)
    c["step"] = "placing"
    write_journal(journal)
    _place_excl(tmp, a.dest)
    _flush_dir(a.dest.parent)
    c["step"] = "checking"
    write_journal(journal)
    c["src_hash"], c["copy_hash"] = _sha256(a.src), _sha256(a.dest)
    if c["src_hash"] != c["copy_hash"]:
        write_journal(journal)
        raise EngineError(f"The copy of {a.src.name} in your library does not match the original, so filing "
                          "stopped. The original was not touched.")
    hold_dir = Path(a.holding) / journal.run_id
    if not _same_device(a.src, hold_dir):
        c.update(step="done", original="kept",
                 note=f"{a.src.name} stays where it is: the holding folder is on another drive.")
    else:
        held = _free_in(hold_dir, a.src.name)
        c.update(step="holding", held=str(held))
        write_journal(journal)
        hold_dir.mkdir(parents=True, exist_ok=True)
        _safe_move(a.src, held)
        c.update(step="done", original="held")
    entry.status = DONE
    write_journal(journal)


ORIGINAL_TAKEN, ORIGINAL_GONE, COPY_CHANGED = "original_taken", "original_gone", "changed"  # (U2)


@dataclass
class _CopyBack:
    """How the undo puts one copy-in back, decided from the disk before anything moves."""

    src: Path
    dest: Path
    held: Path | None          # the original, when it is in the holding folder now
    temp: Path | None          # the tool's own temp copy, when one was left
    library_copy: bool         # the run's copy is at ``dest``
    keep: str | None = None    # why this file is left exactly as it is (nothing moves)
    code: str | None = None    # the same as a reason the window words (U2)


def _copy_back(entry: JournalAction, where=None) -> _CopyBack:
    """``where``: a folder in short form for the sentence (G10), else its own name."""
    a, c = entry.action, entry.copy or {}
    step = c.get("step")
    tmp = Path(c["tmp"]) if c.get("tmp") else None
    temp = tmp if (tmp is not None and tmp.name.startswith(COPY_TMP_PREFIX)
                   and _norm(tmp.parent) == _norm(a.dest.parent) and os.path.lexists(tmp)) else None
    held = Path(c["held"]) if c.get("held") else None
    at_held = held is not None and os.path.lexists(held)
    at_src = os.path.lexists(a.src)
    placed = step in ("checking", "holding", "done") or (step == "placing" and temp is None)
    try:
        ours = placed and os.path.lexists(a.dest) and os.stat(a.dest).st_size == c.get("size")
    except OSError:
        ours = False
    back = _CopyBack(a.src, a.dest, held if at_held else None, temp, ours)
    if at_held and at_src:
        place = where(a.src.parent) if where is not None else a.src.parent.name
        back.keep = (f"{a.src.name}: another file is now at its old place, in {place}, so the original stays in the "
                     "holding folder and its copy stays in your library.")
        back.code = ORIGINAL_TAKEN
    elif not at_held and not at_src and step in ("holding", "done"):
        back.keep = (f"{a.src.name}: the original is no longer in the holding folder or at its old place, so its "
                     "copy stays in your library.")
        back.code = ORIGINAL_GONE
    elif os.path.lexists(a.dest) and placed and not ours:
        back.keep = (f"{a.dest.name}: the file in your library is not the one this run copied in (it has "
                     "changed since), so it stays where it is.")
        back.code = COPY_CHANGED
    return back


def _undone_place(journal: Journal, root: Path, dest: Path) -> Path:
    """Where an undo puts a library copy: the run's own "undone" folder, keeping its
    place in the library; inside the library's hidden ".librarian-undone" folder when
    the runs folder is on another drive."""
    try:
        rel = Path(os.path.relpath(dest, root))
    except ValueError:
        rel = Path(dest.name)
    folder = journal.run_dir / "undone"
    if not _same_device(_nearest_existing(dest), folder):
        folder = Path(root) / ".librarian-undone" / journal.run_id
    return _free_in(folder / rel.parent, rel.name)


def _undo_copy_in(entry: JournalAction, back: _CopyBack, journal: Journal, root: Path):
    """Put one copy-in back as decided, deleting nothing: the original to its old place,
    the library copy into the run's "undone" folder, and an unfinished temp copy the run
    left beside it there too (as "unfinished copy of <name>.part"). Returns (library
    copy's place, original's place) when the copy moved, else None."""
    c = entry.copy if entry.copy is not None else {}
    if back.temp is not None:  # the tool's own unfinished copy: out of the library, kept
        target = _undone_place(journal, root, back.dest.with_name(f"unfinished copy of {back.dest.name}.part"))
        c.update(undo_step="unfinished copy set aside", unfinished=str(target))
        write_journal(journal)
        target.parent.mkdir(parents=True, exist_ok=True)
        _safe_move(back.temp, target)
    if back.keep:
        journal.undo_notes.append(back.keep)
        write_journal(journal)
        return None
    if back.held is not None:
        c["undo_step"] = "original back"
        write_journal(journal)
        _safe_move(back.held, back.src)
    moved = None
    if back.library_copy:
        target = _undone_place(journal, root, back.dest)
        c.update(undo_step="library copy set aside", undone=str(target))
        write_journal(journal)
        target.parent.mkdir(parents=True, exist_ok=True)
        _safe_move(back.dest, target)
        moved = (str(back.dest), str(back.src))
    c["undo_step"] = "done"
    entry.status = REVERTED
    write_journal(journal)
    return moved


def preflight(plan: Plan) -> None:
    """Validate the whole plan before any change. Raises EngineError on the
    first problem, guaranteeing an all-or-nothing-safe apply.

    The apply input can be an arbitrary reviewed JSON file, so this is also the
    boundary that keeps a (mis)edited plan from escaping the library or
    clobbering anything.
    """
    if plan.rekordbox_xml is not None:
        if not plan.rekordbox_xml.is_file():
            raise EngineError(f"rekordbox XML not found: {plan.rekordbox_xml}")
        # Parse it now, before any file moves: a malformed XML (or one with no
        # <COLLECTION> we'd add tracks to) must fail the whole plan up front, not
        # crash mid-apply after every file has already been relocated.
        try:
            xml_root = ET.parse(plan.rekordbox_xml).getroot()
        except ET.ParseError as exc:
            raise EngineError(f"rekordbox XML is not parseable: {plan.rekordbox_xml}: {exc}")
        if plan.rekordbox_additions and xml_root.find("COLLECTION") is None:
            raise EngineError(f"rekordbox XML has no <COLLECTION> to add tracks to: {plan.rekordbox_xml}")

    root = plan.library_root
    # Keys are case-normalised so a case-only collision can't slip through on a
    # case-insensitive volume.
    seen_dests: dict[str, Path] = {}
    if any(a.kind == COPY_IN for a in plan.actions) and not root.is_dir():
        raise EngineError(LIBRARY_AWAY)
    for action in plan.actions:
        src, dest = action.src, action.dest
        if action.kind == COPY_IN:
            _preflight_copy_in(action, root)
            key = _norm(dest)
            if key in seen_dests:
                raise EngineError(f"two actions target the same destination {dest}: {seen_dests[key]} and {src}")
            seen_dests[key] = src
            continue
        if action.kind == HOLD:
            _preflight_hold(action, root)
            key = _norm(dest)
            if key in seen_dests:
                raise EngineError(f"two actions target the same destination {dest}: {seen_dests[key]} and {src}")
            seen_dests[key] = src
            continue
        if not src.exists():
            raise EngineError(f"planned source does not exist: {src}")
        # Containment: never move into or out of anywhere but the library root.
        if not _within(root, src):
            raise EngineError(f"source escapes the library root {root}: {src}")
        if not _within(root, dest):
            raise EngineError(f"destination escapes the library root {root}: {dest}")
        # Never move onto an existing directory.
        if _is_real_dir(dest):
            raise EngineError(f"destination is a directory: {dest}")
        # Two actions must never target the same destination (case-insensitively).
        key = _norm(dest)
        prior = seen_dests.get(key)
        if prior is not None:
            raise EngineError(f"two actions target the same destination {dest}: {prior} and {src}")
        seen_dests[key] = src
        # The destination must be free, unless it's the very file we're moving
        # (a case-only rename of the same file).
        if dest.exists() and not (_same_existing_file(src, dest) and _norm(src) == _norm(dest)):
            raise EngineError(f"destination already exists, refusing to overwrite: {dest}")
        # Cross-volume moves can't be atomic renames — refuse up front.
        if not _same_device(src, dest):
            raise EngineError(f"cross-volume move refused: {src} -> {dest}")

    # Tag repairs: validate every one before a single byte is written, so the
    # tag phase is all-or-nothing-safe too. (An apply input can be arbitrary
    # reviewed JSON, so this is the boundary that keeps a hand-edited plan from
    # writing a forbidden tag or touching a file outside the library.)
    for edit in plan.tag_edits or []:
        if not edit.path.exists():
            raise EngineError(f"tag-edit source does not exist: {edit.path}")
        if not _within(root, edit.path):
            raise EngineError(f"tag-edit path escapes the library root {root}: {edit.path}")
        bad = [k for k in edit.fields if k not in WRITABLE_TAGS]
        if bad:
            raise EngineError(f"refusing to write non-writable tag(s) {bad} on {edit.path}")
        if any(not isinstance(v, str) for v in edit.fields.values()):
            raise EngineError(f"tag values must be strings: {edit.path}")
        if not tags.is_taggable(edit.path):
            raise EngineError(f"file cannot carry tags, refusing to retag: {edit.path}")


def _backup_sources(plan: Plan, run_dir: Path, full: bool) -> dict:
    """Copy at-risk files into ``run_dir/backup`` before any move.

    By default this is every file the plan touches; ``full`` snapshots the whole
    library. Either way it's a safety net independent of the undo journal —
    the brief's "back up before the first apply" — and it lives outside the
    library so it never pollutes the tree. Returns journal bookkeeping.
    """
    root = plan.library_root.absolute()
    backup_dir = run_dir / "backup"
    if full:
        sources = [p for p in root.rglob("*") if p.is_file()]
    else:
        # Both moved files and tag-repaired files are at risk; back up each once.
        # (A copy-in never touches its original until the copy is proved, then keeps it.)
        sources = ([a.src for a in plan.actions if a.kind != COPY_IN]
                   + [t.path for t in (plan.tag_edits or [])])
        seen: set[str] = set()
        sources = [s for s in sources if not (_norm(s) in seen or seen.add(_norm(s)))]
    copied = 0
    for src in sources:
        src = src.absolute()
        try:
            rel = src.relative_to(root)
        except ValueError:
            # Outside the library (a copy cleared from Downloads, N8): kept under its whole
            # path, so two files with one name never land on each other.
            rel = Path("outside the library") / src.relative_to(src.anchor)
        dest = _free_in(backup_dir / rel.parent, rel.name)  # never onto an earlier backup
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied += 1
    return {"dir": str(backup_dir), "mode": "full" if full else "sources", "files": copied}


def apply_plan(plan: Plan, runs_dir: Path, *, backup: bool = True, full_backup: bool = False,
               rb_live: Path | None = None, rb_probes=None, notices: list | None = None,
               progress=None, run_id: str | None = None) -> Journal:
    """Execute a reviewed plan, journaling every step. Returns the Journal.

    ``backup`` (default on) copies every file the plan touches into the run's
    backup dir before anything moves; ``full_backup`` snapshots the whole
    library instead. Pass ``backup=False`` only when a separate backup or
    copy-mode already protects the originals.

    A plan with ``rekordbox_db`` set also updates Rekordbox's database in ruling W9's
    order (see ``rb_run``): guard, backup, the edits on a scratch copy, the file
    moves, verify, swap last. ``rb_live``/``rb_probes`` are for tests; by default the
    library is located from Rekordbox's own settings and the real probes are used.
    ``notices``, when given, receives a plain sentence per unfinished run settled first
    (W10: say plainly what was found). ``progress(done, total, label)``, when given, is
    called before each file. ``run_id``, when given, is the run's id (a caller that
    names places after it, such as a hold into ``<holding>/<run id>/``); it must be new.
    """
    if run_id is not None and (not run_id or "/" in run_id or "\\" in run_id or run_id in (".", "..")
                               or (runs_dir / run_id).exists()):
        raise EngineError(f"invalid or used run id: {run_id!r}")
    preflight(plan)
    from . import rb_run

    if plan.rekordbox_db:  # one database run at a time, between processes, until it returns
        with rb_run.locked(rb_run.locate(rb_live)):
            return _apply_plan(plan, runs_dir, backup=backup, full_backup=full_backup, rb_live=rb_live,
                               rb_probes=rb_probes, notices=notices, progress=progress, run_id=run_id)
    return _apply_plan(plan, runs_dir, backup=backup, full_backup=full_backup, rb_live=rb_live,
                       rb_probes=rb_probes, notices=notices, progress=progress, run_id=run_id)


def _apply_plan(plan: Plan, runs_dir: Path, *, backup: bool, full_backup: bool, rb_live, rb_probes,
                notices, progress=None, run_id: str | None = None) -> Journal:
    from . import rb_run

    found = rb_run.settle_before(runs_dir, plan.library_root, live=rb_live)  # W10, before any run
    if notices is not None:
        notices.extend(found)
    for a in plan.actions:  # W14.10: the engine's own audio check, under the lock, before anything is made
        if a.kind == HOLD and a.library_copy is not None:
            why = _audio_refusal(a)
            if why:
                raise EngineError(why)
    db = None
    if plan.rekordbox_db or plan.rb_edits:  # DbApply refuses edits without the flag
        db = rb_run.DbApply(plan, runs_dir, live=rb_live, probes=rb_probes)

    run_id = run_id or new_run_id()
    run_dir = runs_dir / run_id
    journal = Journal(
        run_id=run_id,
        library_root=plan.library_root,
        actions=[JournalAction(action=a, status=PENDING) for a in plan.actions],
        tag_edits=[
            # Absolute, so undo resolves the same file from any working directory
            # (a hand-edited plan could carry a relative path).
            JournalTagEdit(path=e.path.absolute(), old={}, new=dict(e.fields), status=PENDING)
            for e in (plan.tag_edits or [])
        ],
        status=APPLYING,
        created=run_id[:15],  # YYYYmmdd-HHMMSS prefix of the run id
        run_dir=run_dir,
    )

    run_dir.mkdir(parents=True, exist_ok=True)
    if db is not None:
        # W9: the database backup and its proof, guard d and e (read on the backup), the
        # scratch copy and the edits on it all come before the journal. A refusal here
        # has changed nothing, so what it made goes, each backup file proved equal to the
        # live file first (W5a); when that cannot be proved, the refusal says where it is.
        try:
            db.begin(journal)
        except BaseException as exc:
            db.close()
            if not isinstance(exc, Exception):
                raise
            kept = rb_run.forget_unused_backup(journal, run_dir, db.live)
            raise EngineError(str(exc) + (f" {kept}" if kept else "")) from exc

    # Journal before anything moves: the run is recorded on disk before we copy or
    # move a single file, so even a crash during backup leaves an auditable run
    # that `librarian runs` will list.
    try:
        write_journal(journal)
    except OSError as exc:  # nothing has moved: the drive of the runs folder went away, or it is read-only
        kept = None
        if db is not None:
            db.close()
            kept = rb_run.forget_unused_backup(journal, run_dir, db.live)  # W5a (kept when it cannot prove it)
        raise EngineError(f"The run could not be recorded in {runs_dir} ({exc.strerror or exc}), so nothing was "
                          "changed. If that folder is on a drive, check that it is plugged in."
                          + (f" {kept}" if kept else "")) from exc

    # Past this point the run exists on disk and actions may execute, so any
    # failure is a PARTIAL apply (recover with `undo`), never "nothing changed".
    try:
        # Safety net: back up at-risk files before the first move, then re-journal
        # so the backup is part of the audit trail.
        if backup:
            journal.backup = _backup_sources(plan, run_dir, full_backup)
            write_journal(journal)

        # Back up the rekordbox XML *before* anything moves, so even a crash
        # mid-apply leaves undo able to restore the collection.
        if plan.rekordbox_xml is not None:
            rb_backup = run_dir / "rekordbox.orig.xml"
            shutil.copy2(plan.rekordbox_xml, rb_backup)
            journal.rekordbox = {
                "original": str(plan.rekordbox_xml),
                "backup": str(rb_backup),
                "rewritten": False,
            }
            write_journal(journal)

        # Tag repairs run first, on the files' current (pre-move) paths. For each we
        # read the OLD values and journal them *before* writing the new ones, so a
        # crash still leaves undo able to restore exactly what was there.
        for tedit in journal.tag_edits:
            try:
                tedit.old = tags.read_tags(tedit.path, tedit.new.keys())
                write_journal(journal)
                tags.write_tags(tedit.path, tedit.new)
            except tags.TagError:
                # One unwritable file must not abort the whole batch — leave this edit
                # PENDING (never written, so undo skips it) and move on. preflight
                # already rejects formats it knows can't carry tags.
                continue
            tedit.status = DONE
            write_journal(journal)

        for i, entry in enumerate(journal.actions):
            if progress is not None:
                progress(i, len(journal.actions), entry.action.src.name)
            if entry.action.kind == COPY_IN:
                _copy_in(i, entry, journal)
                continue
            # A crash in the tiny window between os.rename and this flush can leave
            # a completed move recorded as PENDING. We don't add a pre-move flush
            # (a second write per action, and a new action state to serialize);
            # instead undo_run reconciles PENDING actions against the real
            # filesystem, so a move that happened is still reversed.
            _safe_move(entry.action.src, entry.action.dest)
            entry.status = DONE
            write_journal(journal)

        # Now that every file is at its new home, point rekordbox at the new paths.
        # Arm the journal's restore flag and flush it *before* touching the XML —
        # journal-before-execute again — so a crash during the rewrite still leaves
        # undo able (and obliged) to restore the collection. If the crash lands
        # before the rewrite runs, the backup is byte-identical to the original, so
        # the restore is a harmless no-op.
        if plan.rekordbox_xml is not None:
            # Start from every literal move, then overlay the plan's explicit
            # redirects (which send a quarantined dup's cues to the kept copy).
            # Overlaying — not replacing — means a partial redirect map can never
            # leave a moved file with a dead Location.
            path_map = {a.action.src: a.action.dest for a in journal.actions}
            path_map.update(plan.location_redirects or {})
            journal.rekordbox["rewritten"] = True
            write_journal(journal)
            rekordbox.rewrite_locations(plan.rekordbox_xml, path_map, plan.rekordbox_xml)
            # Then ADD any brand-new tracks (inbox imports) + their playlist. This
            # runs after the rewrite and operates on disjoint paths (the new tracks
            # aren't in the collection yet). It's covered by the same XML backup, so
            # undo restores byte-for-byte — the `rewritten` flag is already armed.
            if plan.rekordbox_additions:
                rekordbox.add_tracks_and_playlist(
                    plan.rekordbox_xml, plan.rekordbox_additions, plan.rekordbox_playlist
                )

        why = _changed_while_working(journal)  # W14.10: no edit 10 onto a file rewritten meanwhile
        if why:
            raise EngineError(why)
        if db is not None:  # verify, final guard, swap: the very last step
            db.finish(journal)
    except RbSwapError as exc:
        # At or after the swap: settled by hashes, never "run undo" (W9, W10).
        try:
            write_journal(journal)
        except Exception:
            pass
        raise DbSwapError(run_id, journal, exc) from exc
    except Exception as exc:
        # Leave the journal in APPLYING (not APPLIED) so it stays undoable, record
        # exactly how far we got, and surface the partial state distinctly.
        if db is not None:
            db.not_swapped(journal)
        try:
            write_journal(journal)
        except OSError:  # the runs folder's drive went away mid-run: still a partial apply (Undo)
            pass
        raise PartialApplyError(run_id, journal, exc) from exc
    finally:
        if db is not None:
            db.close()

    journal.status = APPLIED
    try:
        write_journal(journal)
    except OSError as exc:  # every change was made; only this record is missing (the drive went away)
        raise LastRecordError.of(exc, run_id, journal) from exc
    return journal


def undo_run(run_id: str, runs_dir: Path, *, library_root: Path | None = None,
             rb_live: Path | None = None, rb_probes=None, notices: list | None = None) -> Journal:
    """Reverse a run completely: every completed move back to where it was, and
    the rekordbox XML restored byte-for-byte from its backup.

    ``run_id`` is treated as an opaque token: it must be a single path component
    naming a direct child of ``runs_dir``. This stops a crafted id like
    ``../evil`` from loading an arbitrary journal and moving files anywhere.

    ``library_root``, when given (the web app passes its trusted, launch-time
    root), is the containment boundary AND must match the journal's recorded
    root — so even a fully forged journal can't relocate a file outside the root
    the operator actually chose. When omitted (the CLI), containment falls back
    to the journal's own root; the run_id guard is the real boundary there.

    A run that changed Rekordbox's database is undone logically, newest first, in
    ruling W13's order (see ``rb_run.undo_db``): its files move back only where its
    rows' relinks are reversed. A run whose database was never swapped is undone as
    a file-only run.
    """
    # run_id must be one path component and resolve to a direct child of runs_dir.
    if not run_id or "/" in run_id or "\\" in run_id or run_id in (".", ".."):
        raise EngineError(f"invalid run id: {run_id!r}")
    run_dir = runs_dir / run_id
    if run_dir.resolve().parent != runs_dir.resolve():
        raise EngineError(f"invalid run id (escapes runs dir): {run_id!r}")
    if not (run_dir / "journal.json").exists():
        if not runs_dir.parent.is_dir():
            raise EngineError(f"The folder that holds the runs ({runs_dir.parent}) is not there: if it is "
                              "on a drive, that drive is not connected. Connect it and try again; nothing "
                              "was changed.")
        raise EngineError(f"no run found with id {run_id} under {runs_dir}")

    from . import rb_run

    try:
        peek = load_journal(run_dir)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:  # (OSError: the drive itself)
        raise EngineError(f"The journal of run {run_id} cannot be read ({run_dir / 'journal.json'}), so "
                          "the librarian cannot undo it. Nothing was changed. The run's backups are in "
                          f"{run_dir}.") from exc
    lock = contextlib.nullcontext()
    if peek.rekordbox_db is not None:
        try:
            live_db = rb_run.locate(rb_live)
        except EngineError:  # no library: nothing of Rekordbox's can be touched (settling says so)
            live_db = None
        if live_db is not None:  # one database run at a time, between processes, until it returns
            lock = rb_run.locked(live_db)
    with lock:
        return _undo_run(run_id, runs_dir, run_dir, library_root=library_root, rb_live=rb_live,
                         rb_probes=rb_probes, notices=notices)


def _undo_run(run_id: str, runs_dir: Path, run_dir: Path, *, library_root, rb_live, rb_probes,
              notices) -> Journal:
    from . import rb_run, rb_undo

    found = rb_run.settle_unfinished(runs_dir, live=rb_live)  # W10, before any undo
    journal = load_journal(run_dir)
    found += rb_run.settle_before(runs_dir, journal.library_root, live=rb_live)  # and the library's own
    if notices is not None:  # (``notices`` as in apply_plan)
        notices.extend(dict.fromkeys(found))
    if journal.status == UNDONE:
        raise EngineError(f"run {run_id} has already been undone")

    # Containment boundary: a trusted root if supplied, else the journal's own.
    if library_root is not None and _norm(journal.library_root) != _norm(library_root):
        raise EngineError(
            f"journal library root {journal.library_root} does not match {library_root}"
        )
    root = library_root or journal.library_root

    def _applied(entry: JournalAction) -> bool:
        """Did this action's move actually happen on disk?

        DONE is the normal case. A crash between the move and its journal flush
        can leave a completed move recorded as PENDING; detect that from the
        filesystem — dest present, src gone — so undo still reverses it rather
        than stranding a silently-displaced file (never re-appliable either,
        since preflight would then see the source missing).
        """
        if entry.status == DONE:
            return True
        if entry.action.kind == COPY_IN:  # any step journaled: something may have happened
            return entry.status == PENDING and entry.copy is not None
        if entry.status == PENDING:
            try:
                return entry.action.dest.exists() and not entry.action.src.exists()
            except OSError:
                return False
        return False

    def _copy_in_seen(entry: JournalAction) -> bool:
        """A copy-in this undo must account for: applied, or already put back by an
        earlier undo that died before its database swap (its rows still follow the
        library copy, so the next undo points them back; W10, W13)."""
        return entry.action.kind == COPY_IN and (_applied(entry) or entry.status == REVERTED)

    for entry in journal.actions:
        if _copy_in_seen(entry):
            # A copy-in's original lives outside the library: only the library copy must
            # be inside it, and the original's holding place inside <holding>/<run id>.
            held = (entry.copy or {}).get("held")
            hold_dir = Path(entry.action.holding or "/nonexistent") / journal.run_id
            if not _within(root, entry.action.dest) or (held and _norm(Path(held).parent) != _norm(hold_dir)):
                raise EngineError(f"refusing undo: a copy-in escapes the library root {root} or its holding "
                                  f"folder: {entry.action.dest}")
        elif _applied(entry) and entry.action.kind == HOLD:
            # A hold's file lives outside the library: it went into the holding folder.
            if not entry.action.holding or not _within(Path(entry.action.holding), entry.action.dest):
                raise EngineError(f"refusing undo: a cleared file is not in its holding folder: {entry.action.dest}")
        elif _applied(entry):
            if not _within(root, entry.action.src) or not _within(root, entry.action.dest):
                raise EngineError(
                    f"refusing undo: action escapes library root {root}: {entry.action.src}"
                )
    for tedit in journal.tag_edits:
        if tedit.status == DONE and not _within(root, tedit.path):
            raise EngineError(
                f"refusing undo: tag-edit path escapes library root {root}: {tedit.path}"
            )

    # The XML restore below copies a backup over its original: never a database (W9).
    if journal.rekordbox is not None and str(journal.rekordbox.get("original", "")).lower().endswith(".db"):
        raise EngineError(f"refusing undo: the rekordbox XML restore names a database "
                          f"({journal.rekordbox['original']}); a database is never restored by copy")

    # Copy-ins: how each goes back is decided from the disk now, before anything moves.
    copy_backs = {i: (_copy_back(e, rb_undo.places_of(journal)) if e.status != REVERTED
                      else _CopyBack(e.action.src, e.action.dest, None, None, False))
                  for i, e in enumerate(journal.actions) if _copy_in_seen(e)}
    by_dest = {(_norm(journal.actions[i].action.dest), _norm(journal.actions[i].action.src)): i for i in copy_backs}
    holds = {(_norm(e.action.dest), _norm(e.action.src)) for e in journal.actions if e.action.kind == HOLD}

    db_report = None
    if journal.rekordbox_db is not None:
        def move_back(files_back) -> list:
            for frm, to in files_back:
                if (_norm(Path(frm)), _norm(Path(to))) in by_dest or (_norm(Path(frm)), _norm(Path(to))) in holds:
                    continue  # a copy-in or a hold: checked above
                if not _within(root, Path(frm)) or not _within(root, Path(to)):
                    raise EngineError(f"refusing undo: a move escapes library root {root}: {frm}")
            moved = []
            for frm, to in files_back:
                i = by_dest.get((_norm(Path(frm)), _norm(Path(to))))
                if i is not None:
                    if journal.actions[i].status != REVERTED:
                        done = _undo_copy_in(journal.actions[i], copy_backs[i], journal, root)
                        if done:
                            moved.append(done)
                    continue
                frm, to = Path(frm), Path(to)
                if frm.exists():
                    _safe_move(frm, to)
                    moved.append((str(frm), str(to)))
                elif not to.exists():  # source gone and destination there = already back
                    raise EngineError(f"cannot put {frm} back: it is not there and not at {to}")
                for entry in journal.actions:
                    if _norm(entry.action.dest) == _norm(frm) and _norm(entry.action.src) == _norm(to):
                        entry.status = REVERTED
                write_journal(journal)
            return moved

        try:
            copy_ins = {_norm(journal.actions[i].action.dest): {"src": str(journal.actions[i].action.src),
                                                               "keep": b.keep, "code": b.code}
                        for i, b in copy_backs.items()}
            db_report = rb_run.undo_db(journal, runs_dir, move_back=move_back, live=rb_live,
                                       probes=rb_probes, copy_ins=copy_ins)
        except RbSwapError as exc:
            raise DbSwapError(run_id, journal, exc) from exc

    # A database run that was never swapped, and any file cleared (N8) or set aside (D4)
    # without Rekordbox: decide from the disk, before anything moves, which files cannot
    # go back (another file at the old place, or the file at neither place). They are
    # kept and reported; the rest of the undo completes (W13), as for a copy-in.
    kept: set[int] = set()
    reasons: dict[int, str] = {i: b.code for i, b in copy_backs.items() if b.keep and b.code}  # (U2)
    if db_report is not None:
        by_place = {_norm(Path(p)): code for p, code in db_report.get("kept_why") or []}
        for i, entry in enumerate(journal.actions):
            if _norm(entry.action.dest) in by_place and by_place[_norm(entry.action.dest)]:
                reasons.setdefault(i, by_place[_norm(entry.action.dest)])
    if db_report is None:
        lines = []
        with_rows = {_norm(Path(r["new_path"])) for r in (journal.rekordbox_db or {}).get("edits") or []
                     if r.get("type") in ("relink", "take_library_copy") and r.get("rows")}
        for i, entry in enumerate(journal.actions):
            if not _applied(entry) or entry.action.kind == COPY_IN:  # (copy-ins: decided above)
                continue
            if journal.rekordbox_db is None and entry.action.kind not in (HOLD, QUARANTINE):
                continue
            why = rb_undo.cannot_go_back(str(entry.action.dest), str(entry.action.src),
                                         rekordbox=_norm(entry.action.dest) in with_rows,
                                         rows_at_old=True,  # the database was never swapped: rows at the old place
                                         where=rb_undo.places_of(journal))
            if why:
                kept.add(i)
                lines.append(why)
                reasons[i] = rb_undo.kept_reason(str(entry.action.dest), str(entry.action.src)) or ""
        if lines:
            if journal.rekordbox_db is not None:
                journal.rekordbox_db["files_left_alone"] = lines
            else:
                journal.undo_notes += [line for line in lines if line not in journal.undo_notes]
            write_journal(journal)

    # Reverse the applied moves in the opposite order they were applied. (A database
    # run that was swapped has moved its files back above, file by file.)
    for i, entry in reversed(list(enumerate(journal.actions))):
        if i in kept:
            continue
        if db_report is None and i in copy_backs:
            if entry.status != REVERTED:
                _undo_copy_in(entry, copy_backs[i], journal, root)
            continue
        if db_report is None and _applied(entry):
            if entry.status == DONE and entry.action.src.exists() and not entry.action.dest.exists():
                # W13 and U1: a second undo must be safe to run, with or without a
                # Rekordbox library. Done, source there and destination gone = already
                # put back by an undo that died before it could say so (a file-only
                # run, or a database run that was never swapped).
                entry.status = REVERTED
                write_journal(journal)
                continue
            _safe_move(entry.action.dest, entry.action.src)
            entry.status = REVERTED
            write_journal(journal)

    if db_report:
        for line in db_report.get("left_alone", []):
            if line not in journal.undo_notes:
                journal.undo_notes.append(line)
        write_journal(journal)

    # Files are back at their original paths now, so restore their tags to the
    # pre-run values the journal captured (a recorded None deletes a tag that was
    # absent before the repair). Tags were applied before moves, so they're undone
    # after — back to the exact starting state.
    for tedit in reversed(journal.tag_edits):
        if tedit.status == DONE:
            tags.write_tags(tedit.path, tedit.old)
            tedit.status = REVERTED
            write_journal(journal)

    # Restore the rekordbox collection from the backup — but only if this run
    # actually rewrote it, so we never clobber a live XML the user has since
    # edited after a run that crashed before the rewrite. Restore atomically.
    if journal.rekordbox is not None and journal.rekordbox.get("rewritten"):
        backup = Path(journal.rekordbox["backup"])
        original = Path(journal.rekordbox["original"])
        if backup.is_file():
            tmp = original.with_name(original.name + ".librarian-restore-tmp")
            shutil.copy2(backup, tmp)
            os.replace(tmp, original)

    journal.undo_report = _undo_report(journal, reasons, db_report, _applied)
    journal.status = UNDONE
    write_journal(journal)
    return journal


def finish_settled_undo(journal: Journal, undo_plan: dict) -> None:
    """An undo of a database run whose swap happened but whose process died before it could
    say so, settled from the hashes (W10): its notes and its report (U2) come from what it
    recorded, exactly as for an undo that finished in one go. Nothing moves here."""
    for line in undo_plan.get("left_alone") or []:
        if line not in journal.undo_notes:
            journal.undo_notes.append(line)
    by_place = {_norm(Path(p)): code for p, code in undo_plan.get("kept_why") or [] if code}
    reasons = {i: by_place[_norm(e.action.dest)] for i, e in enumerate(journal.actions)
               if _norm(e.action.dest) in by_place}
    journal.undo_report = _undo_report(journal, reasons, undo_plan, lambda e: e.status == DONE)


def _undo_report(journal: Journal, reasons: dict[int, str], db_report: dict | None, applied) -> dict:
    """What the undo that finishes a run did, for the words after it (window ruling U2):
    every file the run had moved, whether it is back and, when not, one plain reason
    (a code the window words), where it is now; whether any Rekordbox edit was reversed;
    the Rekordbox sentences that are not about one file. Facts only: no sentence here."""
    from . import rb_db, rb_undo

    section = journal.rekordbox_db or {}
    last = (section.get("undos") or [{}])[-1]
    reversed_ = last.get("outcome") == "swapped" and any(
        not rb_db.is_noop(r) or r["type"] == "stats_back" for r in last.get("reversals") or [])
    took = set()  # rows edits 6 to 10 took from (their places, plays, rating, My Tags, history went to the copy that stays)
    for r in section.get("edits") or []:
        if r["type"] in ("repoint", "mytag_move", "history_move"):
            took.add(str(r.get("dropped_id")))
        elif r["type"] == "merge_stats":
            took.update(str(d) for d in (r.get("dropped_ids") or [r.get("dropped_id")]))
        elif r["type"] == "take_library_copy":
            took.add(str(r["moved_id"]))
    rows_of = {_norm(Path(r["new_path"])): {str(row["id"]) for row in r["rows"]}
               for r in section.get("edits") or [] if r["type"] in ("relink", "take_library_copy")}
    took_copy = {_norm(Path(r["new_path"])) for r in section.get("edits") or [] if r["type"] == "take_library_copy"}
    away = {_norm(Path(p)) for p in (db_report or {}).get("entry_away") or []}  # the entry he uses is elsewhere now
    unlisted = {_norm(Path(p)) for p in (db_report or {}).get("spare_unlisted") or []}  # no entry left at the place
    files = []
    for i, e in enumerate(journal.actions):
        a, c = e.action, e.copy or {}
        back = e.status == REVERTED
        if not back and not (applied(e) or i in reasons):
            continue  # never moved: nothing to say
        if back and a.kind == COPY_IN and c.get("step") == "copying" and not c.get("unfinished"):
            continue  # stopped before its copy began: nothing was ever in the library (U2)
        f = {"name": a.src.name, "kind": a.kind, "back": back, "src": str(a.src), "dest": str(a.dest)}
        if a.library_copy is not None:
            f["library_copy"] = str(a.library_copy)
            f["library_copy_there"] = os.path.lexists(a.library_copy)
        if back:
            if a.kind == COPY_IN and c.get("undone"):
                f["undone"] = c["undone"]
        else:
            f["reason"] = reasons.get(i) or rb_undo.kept_reason(str(a.dest), str(a.src)) or "stays"
            f["now"] = str(a.dest) if os.path.lexists(a.dest) else None
            if a.kind == COPY_IN:
                held = c.get("held")
                f["held"] = held if held and os.path.lexists(held) else None
            f["rb_kept"] = bool(rows_of.get(_norm(a.dest), set()) & took) and section.get("outcome") == "swapped"
            # W14.10: the entry he uses (cues, playlists, history) stays on his library copy
            f["entry_on_library_copy"] = (_norm(a.dest) in took_copy and section.get("outcome") == "swapped"
                                          and _norm(a.dest) not in away)
            if _norm(a.dest) in unlisted:  # he deleted (or relocated) its entries in Rekordbox since
                f["spare_unlisted"] = True
        files.append(f)
    about = set((db_report or {}).get("about_files") or [])
    notes = [n for n in (db_report or {}).get("left_alone") or [] if n not in about]
    return {"files": files, "back": sum(f["back"] for f in files), "stayed": sum(not f["back"] for f in files),
            "rekordbox": {"changed_by_run": section.get("outcome") == "swapped", "reversed": bool(reversed_)},
            "added_stay": len((db_report or {}).get("remove_in_rekordbox") or []), "notes": notes}
