"""rb_run: the engine's side of a run that updates Rekordbox's database.

``engine.apply_plan`` and ``engine.undo_run`` call in here when a plan or a journal
carries database work (rulings W5, W9, W10, W13). The database itself is only ever
touched through ``rb_db``; the file moves stay the engine's. This module decides the
order, keeps the journal's ``rekordbox_db`` section, and settles runs that a dead
process left without an outcome.

A run, in W9's order:  guard -> backup and hash -> guard d, e on the backup -> scratch
from the backup -> the edits on the scratch copy, read back (``DbApply.begin``, all
before the journal exists) -> journal -> the engine's file moves -> verify -> guard ->
swap (``DbApply.finish``).
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from pathlib import Path

from . import rb_db, rb_undo
from .journal import APPLIED, DONE, PENDING, REVERTED, UNDONE, Journal, list_runs, load_journal, write_journal
from .paths import db_runs_dir
from .rb_db import OUT_NOT_SWAPPED, OUT_SWAPPED, OUT_UNDO_PARTIAL, DbRun, Relink, TakeLibraryCopy, fold
from .rb_probes import Probes, real_probes

EXPLICIT_TYPES = ("genre", "playlist_add", "playlist_create", "track_add", "repoint", "merge_stats",
                  "mytag_move", "history_move")
ASIDE_EDITS = ("repoint", "merge_stats", "mytag_move", "history_move")  # edits 6 to 9
ASIDE_KINDS = ("quarantine", "hold")  # the moves whose rows edits 6 to 9 may take from


def _engine_error(msg: str):
    from .engine import EngineError

    return EngineError(msg)


def locate(live: Path | None) -> Path:
    """The live master.db: the caller's (tests pass their own) or Rekordbox's own (W3)."""
    found = Path(live) if live is not None else rb_db.locate_db(Path.home())
    if found is None:
        raise _engine_error("No Rekordbox library was found on this Mac, so nothing was changed.")
    return found


BUSY = "Another librarian run is updating Rekordbox right now. Wait for it to finish, then try again."
_HELD = threading.local()  # lock paths this thread holds (apply settles inside its own lock)


def lock_path(live_db: Path) -> Path:
    """The one lock file for a live database (W10 and the swap's safety): on the internal
    disk, in the tool's own folder, named from the database's real path; never beside it."""
    real = unicodedata.normalize("NFC", os.path.realpath(live_db)).casefold()
    name = "rekordbox-" + hashlib.sha256(real.encode()).hexdigest()[:16] + ".lock"
    return Path.home() / "Library" / "Application Support" / "Librarian" / "locks" / name


class Busy(Exception):
    """Another process holds the live database's lock."""


@contextlib.contextmanager
def db_lock(live_db: Path):
    """One exclusive, non-blocking flock for the live database, held until the block ends.
    Raises Busy when another process (or thread) holds it; re-entrant in this thread."""
    path = lock_path(live_db)
    held = getattr(_HELD, "paths", None)
    if held is None:
        held = _HELD.paths = set()
    if path in held:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Busy(BUSY) from None
    held.add(path)
    try:
        yield
    finally:
        held.discard(path)
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextlib.contextmanager
def locked(live_db: Path):
    """``db_lock`` for apply and undo: a held lock is the plain refusal."""
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(db_lock(live_db))
    except Busy:
        raise _engine_error(BUSY) from None
    with stack:
        yield


def running_now(live: Path | None = None) -> bool:
    """True while another librarian command holds the live database's lock."""
    try:
        live_db = locate(live)
    except Exception:
        return False
    try:
        with db_lock(live_db):
            return False
    except Busy:
        return True


def plan_edits(plan) -> list:
    """The edits a plan makes: an edit 10 for every HOLD that names a library copy (it IS
    that file's relink, W14.10), a relink for every other file it moves (W14.1, W15:
    every row that points at the file follows it, quarantine moves included), then the
    plan's explicit edits in order (edits 6 to 9 name the going copy by its new place and
    the copy that stays by its path). Refuses what the rulings do not allow."""
    from .engine import _within

    if plan.rb_edits and not plan.rekordbox_db:
        raise _engine_error("The plan lists Rekordbox edits but does not ask to update Rekordbox.")
    if plan.rekordbox_db and plan.tag_edits:
        # A logical undo may leave a file where it is (W13); its tag repair would then be
        # restored at a path the file is not at, after the swap. Kept apart instead.
        raise _engine_error("Tag repairs go in their own run, not in a run that updates Rekordbox.")
    # (A chain of moves, one onto a place another empties, is refused by the engine's
    # preflight already: a destination must be free when the plan is applied.)
    srcs = {fold(a.src) for a in plan.actions}
    dests = {fold(a.dest) for a in plan.actions}
    copied_in = {fold(a.dest): a for a in plan.actions if a.kind == "copy_in"}
    explicit = []
    for i, d in enumerate(plan.rb_edits or [], 1):
        kind = d.get("type") if isinstance(d, dict) else None
        if kind not in EXPLICIT_TYPES:
            raise _engine_error(f"Rekordbox edit {i} has type {kind!r}; a plan may list only "
                                f"{', '.join(EXPLICIT_TYPES)} (relinks follow the file moves).")
        try:
            edit = rb_db.edit_from_dict(d)
        except (TypeError, KeyError, ValueError) as exc:
            raise _engine_error(f"Rekordbox edit {i} is malformed: {exc}") from None
        if kind == "track_add":
            p = Path(edit.path)
            copy = copied_in.get(fold(p))
            if copy is not None:
                # A file this run copies in (window ruling N6): its track is rehearsed on the
                # source (the copy is not there yet); the committed row holds the final path.
                if edit.source is None or fold(edit.source) != fold(copy.src):
                    raise _engine_error(f"The track for {p.name} must name the file this run copies in "
                                        f"({copy.src}) as its source.")
                if not Path(edit.source).is_file():
                    raise _engine_error(f"The file to copy in is not there: {edit.source}")
            else:
                if edit.source is not None:
                    raise _engine_error(f"A track may name a source only for a file this run copies in: {p}")
                if fold(p) in srcs or fold(p) in dests:
                    raise _engine_error(f"{p} is moved by this run, so its track is added by a second run "
                                        "after this one (W14.5).")
                if not p.is_file() and not Path(rb_db.nfc(p)).is_file():
                    raise _engine_error(f"The file to add must already be in its final place: {p}")
            if not _within(plan.library_root, p):
                raise _engine_error(f"The file to add is outside the library {plan.library_root}: {p}")
        if kind in ASIDE_EDITS:
            _check_aside_edit(plan, edit, srcs, dests)
        explicit.append(edit)
    takes, libs = [], set()
    for a in plan.actions:
        if a.library_copy is None:
            continue
        b = Path(a.library_copy)
        if a.kind != "hold":
            raise _engine_error(f"Only a copy cleared into the holding folder can give its entry to your library "
                                f"copy: {a.src}")
        if fold(b) in libs:
            raise _engine_error(f"Your library copy {b.name} can take only one other copy's Rekordbox entry in one "
                                "run (W14.10). Nothing was changed.")
        if fold(b) in srcs or fold(b) in dests:
            raise _engine_error(f"Your library copy {b.name} is moved by this run, so no entry can take it. "
                                "Nothing was changed.")
        if not _within(plan.library_root, b) or not b.is_file():
            raise _engine_error(f"The library copy must be a file in your library: {b}")
        libs.add(fold(b))
        takes.append(TakeLibraryCopy(str(a.src), str(a.dest), str(b)))
    return (takes + [Relink(str(a.src), str(a.dest)) for a in plan.actions if a.library_copy is None]
            + explicit)


def _check_aside_edit(plan, edit, srcs: set, dests: set) -> None:
    """Edits 6 to 9 take only from a copy this run sets aside (its rows have followed it,
    so they are named by its new place) and give only to a copy that stays: a file in
    the library, there now, that this run does not move (W14.6 to W14.9, W15)."""
    from .engine import _within

    aside = {fold(a.dest) for a in plan.actions if a.kind in ASIDE_KINDS}
    froms = list(edit.dropped_paths) if edit.type == "merge_stats" else [edit.dropped_path]
    if not froms:
        raise _engine_error("A merge of plays and rating names no copy to take them from.")
    for p in froms:
        if fold(p) not in aside:
            raise _engine_error(f"Playlist places, plays, rating, My Tags and history are moved only from a copy "
                                f"this run sets aside, named by its new place: {p}")
    keep = Path(edit.keeper_path)
    if fold(keep) in srcs or fold(keep) in dests:
        raise _engine_error(f"The copy that stays is moved by this run, so nothing can move to it: {keep}")
    if not _within(plan.library_root, keep) or not keep.is_file():
        raise _engine_error(f"The copy that stays must be a file in your library: {keep}")


def check_runs_folder(plan, runs_dir: Path) -> Path:
    """A database run lives in the library's own runs folder, on the library's drive (W5)."""
    want = db_runs_dir(plan.library_root)
    if fold(Path(runs_dir).absolute()) != fold(want):
        raise _engine_error(f"A run that updates Rekordbox keeps its journal in the library's runs "
                            f"folder ({want}), not in {runs_dir}.")
    if not want.parent.is_dir():
        raise _engine_error(f"The drive that holds the library ({want.parent}) is not connected. "
                            "Connect it and try again; nothing was changed.")
    want.mkdir(exist_ok=True)  # never parents: an unmounted drive must not become a folder here
    return want


class DbApply:
    """The database half of one ``apply_plan`` run."""

    def __init__(self, plan, runs_dir: Path, *, live: Path | None = None,
                 probes: Probes | None = None) -> None:
        self.edits = plan_edits(plan)
        self.runs_dir = check_runs_folder(plan, runs_dir)
        self.live = locate(live)
        self.probes = probes or real_probes()
        self.run: DbRun | None = None
        found = rb_db.live_refusals(self.live, self.probes, backup_dir=self.runs_dir)
        if found:  # W4 a, b, c, f before the journal exists: nothing has changed
            raise _engine_error(str(found[0]))

    def begin(self, journal: Journal) -> None:
        """Backup and proof, guard d and e on the backup, scratch copy from the backup,
        the edits on it. W9 puts all of this BEFORE the journal: the engine writes the
        journal (carrying this section) only after it returns, so a refusal here is
        "nothing changed". From then on every record() is written at once."""
        self.journaled = False

        def record(section: dict) -> None:
            journal.rekordbox_db = section
            if self.journaled:
                write_journal(journal)

        self.run = DbRun(self.live, journal.run_dir, record=record, probes=self.probes)
        self.run.section["started_ns"] = time.time_ns()
        record(self.run.section)
        self.run.prepare()
        self.run.apply(self.edits)
        self.journaled = True

    def finish(self, journal: Journal) -> list[str]:
        """Verify the scratch copy against the files as moved, then the final guard and
        the swap. RbNotSwapped before the swap; RbSwapError at or after it."""
        moved = [(str(a.action.src), str(a.action.dest)) for a in journal.actions if a.status == DONE]
        self.run.verify(moved=moved)
        return self.run.swap()

    def not_swapped(self, journal: Journal) -> None:
        """A failure before the swap: the live database has not changed (W9)."""
        section = journal.rekordbox_db
        if section is not None and section.get("outcome") is None:
            section["outcome"], section["temp_file"] = OUT_NOT_SWAPPED, None

    def close(self) -> None:
        if self.run is not None:
            self.run.close()


# --- W10: settling runs a dead process left without an outcome -----------------------------
def _sections(journal: Journal):
    section = journal.rekordbox_db
    if not section:
        return []
    return [section] + list(section.get("undos", []))


def settle_unfinished(runs_dir: Path, *, live: Path | None = None) -> list[str]:
    """Settle every database run or undo in ``runs_dir`` whose journal records no
    outcome, by hashes (and a read-back when Rekordbox has written since). Returns a
    plain message per run settled. The live library is located only when needed."""
    messages: list[str] = []
    if not Path(runs_dir).is_dir():
        return messages
    for journal in list_runs(Path(runs_dir)):
        open_ = [s for s in _sections(journal) if s.get("outcome") is None]
        if not open_:
            continue
        try:
            live_db = locate(live)
        except Exception as exc:  # never a refusal for good: report it and carry on
            messages.append(f"Run {journal.run_id} is unfinished and could not be settled: {exc}")
            continue
        try:
            with db_lock(live_db):  # never a run that another command is still working on
                messages += _settle_one(journal.run_dir, live_db)
        except Busy:
            messages.append(f"Run {journal.run_id} is running now in another librarian command; "
                            "it was left alone. Wait for it to finish.")
    return messages


def _settle_one(run_dir: Path, live_db: Path) -> list[str]:
    """Settle one journal, read again under the lock (it may have finished meanwhile)."""
    messages: list[str] = []
    journal = load_journal(run_dir)
    open_ = [s for s in _sections(journal) if s.get("outcome") is None]
    if open_:
        for s in open_:
            if s.get("live_db") and fold(s["live_db"]) != fold(live_db):
                messages.append(f"Run {journal.run_id} belongs to another Rekordbox library "
                                f"({s['live_db']}); it was not settled.")
                continue
            st = rb_undo.settle_interrupted(s, live_db, run_id=journal.run_id)
            s["settled_message"] = st.message
            if s.get("kind") == "undo" and st.applied:
                from .engine import finish_settled_undo

                _mark_put_back(journal, (s.get("undo_plan") or {}).get("files_back", []))
                journal.status = UNDONE
                finish_settled_undo(journal, s.get("undo_plan") or {})  # its words, as for a finished undo (U2)
            elif s.get("kind") != "undo" and st.applied:
                journal.status = APPLIED
            messages.append(f"Run {journal.run_id}: {st.message}")
        write_journal(journal)
    return messages


def settle_before(runs_dir: Path, library_root: Path | None, *, live: Path | None = None) -> list[str]:
    """W10 before any run or undo: settle the runs folder in use and, when that is not
    it, the library's own database runs folder (W5), where database runs always live."""
    messages = settle_unfinished(runs_dir, live=live)
    if library_root is not None:
        own = db_runs_dir(library_root)
        if fold(Path(runs_dir).absolute()) != fold(own):
            messages += settle_unfinished(own, live=live)
    return messages


def _mark_put_back(journal: Journal, files_back) -> None:
    for frm, to in files_back:
        for entry in journal.actions:
            if (fold(entry.action.dest) == fold(frm) and fold(entry.action.src) == fold(to)
                    and Path(to).exists() and not Path(frm).exists()):
                entry.status = REVERTED


# --- W13: logical undo ------------------------------------------------------------------------
def newer_database_runs(runs_dir: Path, journal: Journal) -> list[str]:
    """Database runs started after ``journal``'s and not undone (run ids sort by the
    second only, so the section's own start time decides)."""
    mine = (journal.rekordbox_db or {}).get("started_ns", 0)
    return [j.run_id for j in list_runs(Path(runs_dir))
            if j.run_id != journal.run_id and j.rekordbox_db is not None and j.status != UNDONE
            and j.rekordbox_db.get("started_ns", 0) > mine]


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


_UNDO_DIR = re.compile(r"undo-[0-9]+")


def forget_unused_backup(journal: Journal, folder: Path, live_db: Path, *,
                         undo_started: list[str] | None = None) -> str | None:
    """W5a: a run (or an undo) refused before it changed anything removes what it made.

    ``folder`` is the folder it made for itself: the run's own folder (a run) or the
    undo's "undo-N" folder inside it (an undo). ``undo_started`` is, for an undo, the
    run's action statuses when the undo began; None for a run.

    It reads the disk itself before removing anything, so it can never run after a file
    moved or an action was recorded as done: a run's journal must not exist yet (the
    journal is always written before the first file moves) and every action must still
    be pending; an undo must find the run's journal as it was when the undo began, with
    no undo recorded in this folder. Then only the backup files ``backup`` writes, by
    their exact names, each after its SHA-256 proves it equals the live file it was
    copied from, then the folders with ``os.rmdir`` (which fails on a folder that is not
    empty). Never a recursive delete. Returns None when nothing is left, else the
    sentence that names the folder kept, whole."""
    folder = Path(folder)
    kept = f"The backup it made of your Rekordbox library is kept in {folder}."
    jfile = Path(journal.run_dir) / "journal.json"
    try:
        if undo_started is None:
            if (fold(folder) != fold(journal.run_dir) or os.path.lexists(jfile)
                    or any(a.status != PENDING or a.copy is not None for a in journal.actions)
                    or any(t.status != PENDING for t in journal.tag_edits)):
                return kept
        else:
            if fold(folder.parent) != fold(journal.run_dir) or not _UNDO_DIR.fullmatch(folder.name):
                return kept
            on_disk = load_journal(Path(journal.run_dir))
            undos = (on_disk.rekordbox_db or {}).get("undos") or []
            if ([a.status for a in on_disk.actions] != undo_started
                    or [a.status for a in journal.actions] != undo_started
                    or on_disk.status == UNDONE or any(fold(folder) in fold(json.dumps(u)) for u in undos)):
                return kept
        if not folder.is_dir() or folder.is_symlink():
            return None if not os.path.lexists(folder) else kept
        backup_dir = folder / rb_db.BACKUP_DIR
        made = {Path(live_db).name: Path(live_db), rb_db.XML_NAME: Path(live_db).with_name(rb_db.XML_NAME)}
        names = set(os.listdir(folder))
        if names - {rb_db.BACKUP_DIR}:
            return kept
        files: list[Path] = []
        if names:
            if backup_dir.is_symlink() or not backup_dir.is_dir():
                return kept
            for name in os.listdir(backup_dir):
                p = backup_dir / name
                if (name not in made or p.is_symlink() or not p.is_file() or not made[name].is_file()
                        or rb_db.sha256_file(p) != rb_db.sha256_file(made[name])):
                    return kept
                files.append(p)
    except (OSError, ValueError, KeyError, TypeError):
        return kept
    removed = False
    try:
        for p in files:
            os.unlink(p)
            removed = True
        for d in ([backup_dir] if names else []) + [folder]:
            os.rmdir(d)
    except OSError:  # something appeared meanwhile: what is left stays
        return f"The folder it made is kept in {folder}." if removed else kept
    return None


def _free_undo_dir(run_dir: Path) -> Path:
    n = 1
    while (run_dir / f"undo-{n}").exists():
        n += 1
    return run_dir / f"undo-{n}"


def undo_db(journal: Journal, runs_dir: Path, *, move_back, live: Path | None = None,
            probes: Probes | None = None, copy_ins: dict | None = None) -> dict | None:
    """The database half of undoing ``journal``. Returns None when the run never
    changed the database ("not swapped": the engine moves its files back as today),
    else the undo report. ``move_back(files_back)`` is the engine's: it moves each
    (from, to) back, treating "source gone, destination there" as already back, and
    returns the pairs it moved (verify checks those: a file an earlier, partial undo
    already put back is not this undo's to check, so a row Rekordbox put at its old
    place since cannot make the undo refuse for good).

    W13's order: guard -> backup and hash -> scratch from the backup -> the reversal,
    read back and journaled with the after-hash -> files moved back -> verify -> guard
    -> swap. A failure before the swap leaves the undo "undo-partial"; undo again
    finishes it. ``copy_ins`` (window ruling N6) maps each copy-in's library place to
    its source and the engine's own decision from the disk (``keep``: a sentence when
    the file stays as it is)."""
    section = journal.rekordbox_db
    if section.get("outcome") == OUT_NOT_SWAPPED:
        return None
    if section.get("outcome") != OUT_SWAPPED:
        raise _engine_error(f"Run {journal.run_id} has not been settled yet; try again.")
    newer = newer_database_runs(runs_dir, journal)
    if newer:
        raise _engine_error(f"Undo the newer run {newer[0]} first: runs that changed Rekordbox are "
                            "undone newest first.")
    broken: list = []
    list_runs(Path(runs_dir), broken=broken)
    later = [b for b in broken if Path(b.path).parent.name[:15] >= journal.run_id[:15]]
    if later:  # W10: never skipped silently; W13: newest first cannot be checked past it
        folder = Path(later[0].path).parent
        raise _engine_error(f"The journal of a later run cannot be read, so it is not known whether that "
                            f"run changed Rekordbox after this one. Nothing was changed. That run's folder "
                            f"is {folder}: if you are sure it did not change Rekordbox, move that folder "
                            f"out of the runs folder ({Path(runs_dir)}), for example to the Desktop, then "
                            "try again.")
    undos = section.setdefault("undos", [])
    if undos and undos[-1].get("outcome") == OUT_SWAPPED:  # its swap happened; only the status was left
        _mark_put_back(journal, (undos[-1].get("undo_plan") or {}).get("files_back", []))
        return undos[-1].get("undo_plan") or {}
    live_db = locate(live)
    if fold(section.get("live_db") or str(live_db)) != fold(live_db):
        raise _engine_error(f"Run {journal.run_id} changed another Rekordbox library ({section['live_db']}).")
    probes = probes or real_probes()
    found = rb_db.live_refusals(live_db, probes, backup_dir=journal.run_dir)
    if found:
        raise _engine_error(str(found[0]))
    started = [a.status for a in journal.actions]  # W5a: what a refusal must find unchanged
    undo_dir = _free_undo_dir(journal.run_dir)
    undo_dir.mkdir()
    idx = len(undos)

    def record(s: dict) -> None:
        if len(undos) == idx:
            undos.append(s)
        undos[idx] = s
        write_journal(journal)

    run = DbRun(live_db, undo_dir, record=record, probes=probes, kind="undo")
    try:  # up to the moves nothing has moved and the live library is untouched
        run.prepare()  # records the undo's section only once it has passed
        with run.read_backup() as q:
            plan = rb_undo.plan_undo(section, q, copy_ins=copy_ins, where=rb_undo.places_of(journal))
            named = rb_undo._Named(q, rb_undo._file_names(section))
            said = {(str(r["playlist_id"]), str(r["row"].get("ContentID"))):
                    (rb_undo.copy_words(named, r["row"].get("ContentID")), rb_undo.playlist_words(q, r["playlist_id"]))
                    for r in plan.reversals if r["type"] == "entry_reinsert"}
        run.section["undo_plan"] = plan.to_dict()
        done = run.apply(plan.reversals)  # journals the reversal list and the after-hash first
        for r in done:  # W13: a playlist now shorter than the old number gets it at its end, and says so
            if r["type"] == "entry_reinsert" and r.get("appended"):
                track, playlist = said.get((str(r["playlist_id"]), str(r["row"].get("ContentID"))),
                                           ("a track", "its playlist"))
                plan.left_alone.append(f"{rb_undo._cap(track)} went back at the end of {playlist} (place "
                                       f"{r['placed_at']}, not {r['track_no']}): the playlist is shorter now than "
                                       "when it was taken out.")
        run.section["undo_plan"] = plan.to_dict()
    except Exception as exc:
        run.close()
        del undos[idx:]  # a refusal, never an undo-partial
        write_journal(journal)
        kept = forget_unused_backup(journal, undo_dir, live_db, undo_started=started)  # W5a
        cause = _sentence(str(exc))
        tail = "" if "nothing was changed" in cause.lower() else " Nothing was changed."
        raise _engine_error(f"The undo of run {journal.run_id} did not start: {cause}{tail}"
                            + (f" {kept}" if kept else "")) from exc
    try:
        moved = move_back(plan.files_back)  # the files this undo moved away from a place
        run.verify(moved=plan.files_back if moved is None else moved)
        run.section["warnings"] = run.swap()
        write_journal(journal)
    except rb_db.RbSwapError:
        raise
    except Exception as exc:
        if run.section.get("outcome") is None:
            run.section["outcome"], run.section["temp_file"] = OUT_UNDO_PARTIAL, None
        write_journal(journal)
        from .engine import UndoPartialError

        cause = _sentence(exc.problem if isinstance(exc, rb_db.RbNotSwapped) else str(exc))
        raise UndoPartialError(f"Undo of run {journal.run_id} stopped partway: {cause} Your Rekordbox "
                               "library was not changed. Make sure Rekordbox is closed, do not use "
                               "Relocate in Rekordbox meanwhile, then run the same undo again to finish "
                               "it.") from exc
    finally:
        run.close()
    return {**plan.to_dict(), "warnings": run.section["warnings"]}


# --- the two commands (W17) -------------------------------------------------------------------
def guard_status(live: Path | None, probes: Probes | None = None, *,
                 library: Path | None = None) -> tuple[bool, list[str]]:
    """Every reason a write would be refused now, in plain words, and whether it may start.
    Probes a, b, c and f look at the live folder; d and e read a snapshot (a copy)."""
    live_db = rb_db.locate_db(Path.home()) if live is None else Path(live)
    if live_db is None:
        return False, ["No Rekordbox library was found on this Mac."]
    probes = probes or real_probes()
    backup_dir = db_runs_dir(library) if library is not None else None
    found = [str(r) for r in rb_db.live_refusals(live_db, probes, backup_dir=backup_dir)]
    checked: list[str] = []
    try:
        with rb_db.snapshot(live_db) as snap:
            fp, rows = rb_db.row_refusals(snap.query)
            if library is not None:
                checked = check_last_update(library, snap.query)
        found += [str(r) for r in rows]
    except rb_db.RbError as exc:
        found.append(str(exc))
    return not found, (found or ["Ready: Rekordbox is closed, its library is free, and its format is "
                                 "known."]) + checked


def check_last_update(library: Path, q) -> list[str]:
    """W8's last step, named: when Rekordbox started during the newest database run's
    (or its undo's) swap, read that update's edits back from the library by row ID."""
    runs = [j for j in list_runs(db_runs_dir(library)) if j.rekordbox_db]
    if not runs:
        return []
    j = max(runs, key=lambda j: j.rekordbox_db.get("started_ns", 0))
    last = next((s for s in reversed(_sections(j)) if s.get("outcome") == OUT_SWAPPED), None)
    if last is None or not last.get("post_swap"):
        return []
    undo = last.get("kind") == "undo"
    records = [r for r in last.get("reversals" if undo else "edits", []) if not rb_db.is_noop(r)]
    what = f"the undo of run {j.run_id}" if undo else f"run {j.run_id}"
    if not records or rb_undo.read_back(q, records) == rb_undo.ALL:
        return [f"Checked {what} (Rekordbox started while it was being written): all of its changes are "
                "in the library."]
    if undo:
        return [f"Not all of the changes of {what} are in the library: Rekordbox started while it was "
                "being written. Its files are back at their old places; in Rekordbox, use Relocate on any "
                "track it shows as missing and point it at the file's old place."]
    return [f"Not all of the changes of {what} are in the library: Rekordbox started while it was being "
            f"written. Undo it (librarian undo {j.run_id} --library {library}): Undo puts back whatever "
            "can be put back."]


def preview(plan, live: Path | None = None) -> list[dict]:
    """The edits a plan would make, worked out on a snapshot and rolled back (W6, W17)."""
    return rb_db.rehearse(locate(live), plan_edits(plan))
