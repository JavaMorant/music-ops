"""The undo journal: a durable, on-disk record of what a run intends to do and
what it has done so far.

The journal is written *before* the first file moves and flushed after every
single move, each write atomic (temp file + ``os.replace``) and fsync'd. So at
any instant — including a crash or kill mid-run — the journal on disk is a true
account of the library's state, and ``librarian undo`` can reverse exactly the
moves that completed.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .model import Action

# Per-action lifecycle.
PENDING = "pending"   # journaled, not yet executed
DONE = "done"         # executed; src -> dest happened
REVERTED = "reverted"  # undo moved dest back to src

# Per-run lifecycle.
APPLYING = "applying"  # mid-apply (this is the state on disk while moves run)
APPLIED = "applied"    # every action done
UNDONE = "undone"      # every done action reverted

JOURNAL_NAME = "journal.json"


@dataclass
class JournalAction:
    """An Action plus its execution status within a run.

    ``copy`` is a copy-in's step record (window ruling N6), each step written before
    it happens: ``step`` (copying, placing, checking, holding, done), ``tmp`` (the
    hidden temp name in the destination folder), ``size``, the two hashes, ``held``
    (the original's place in the holding folder), ``original`` (held / kept) and,
    once undone, ``undo_step`` and ``undone`` (where the library copy was put)."""

    action: Action
    status: str = PENDING
    copy: dict | None = None

    def to_dict(self) -> dict:
        d = {**self.action.to_dict(), "status": self.status}
        if self.copy is not None:
            d["copy"] = self.copy
        return d

    @classmethod
    def from_dict(cls, data: dict) -> JournalAction:
        return cls(action=Action.from_dict(data), status=data["status"], copy=data.get("copy"))


@dataclass
class JournalTagEdit:
    """A tag repair plus the OLD values it overwrote, so undo can restore them.

    ``old``/``new`` map field → value, where ``None`` means the tag was absent
    (so undo deletes it). Recorded at apply time, never inferred — the journal is
    the single source of truth for reversing a tag write.
    """

    path: Path
    old: dict[str, str | None]
    new: dict[str, str | None]
    status: str = PENDING

    def to_dict(self) -> dict:
        return {"path": str(self.path), "old": self.old, "new": self.new, "status": self.status}

    @classmethod
    def from_dict(cls, data: dict) -> JournalTagEdit:
        return cls(
            path=Path(data["path"]),
            old=data["old"],
            new=data["new"],
            status=data["status"],
        )


@dataclass
class Journal:
    """The full record of one apply run, persisted to ``<run_dir>/journal.json``."""

    run_id: str
    library_root: Path
    actions: list[JournalAction]
    status: str = APPLYING
    created: str = ""
    # rekordbox bookkeeping: original XML path + backup copy, so undo can restore
    # the collection byte-for-byte. None when the run touched no rekordbox XML.
    rekordbox: dict | None = None
    # Pre-apply backup bookkeeping (dir, mode, file count). None if skipped.
    backup: dict | None = None
    # In-place tag repairs with their old values, for reversal. Empty for
    # move-only runs (and absent from older journals — defaulted on load).
    tag_edits: list[JournalTagEdit] = field(default_factory=list)
    # The Rekordbox database section (ruling W12): plain JSON kept apart from the
    # XML bookkeeping above. None when the run did not touch Rekordbox's database.
    rekordbox_db: dict | None = None
    # Plain sentences an undo wrote: what it left where it was and why (copy-ins).
    undo_notes: list[str] = field(default_factory=list)
    # What the undo that finished the run did (window ruling U2): per file, whether it
    # went back and, when not, one plain reason; whether any Rekordbox edit was reversed.
    # The window builds every sentence after an undo from this. None until undone.
    undo_report: dict | None = None
    run_dir: Path | None = field(default=None, compare=False)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "created": self.created,
            "status": self.status,
            "library_root": str(self.library_root),
            "rekordbox": self.rekordbox,
            "backup": self.backup,
            "actions": [a.to_dict() for a in self.actions],
            "tag_edits": [t.to_dict() for t in self.tag_edits],
            "rekordbox_db": self.rekordbox_db,
            "undo_notes": self.undo_notes,
            "undo_report": self.undo_report,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Journal:
        return cls(
            run_id=data["run_id"],
            created=data.get("created", ""),
            status=data["status"],
            library_root=Path(data["library_root"]),
            rekordbox=data.get("rekordbox"),
            backup=data.get("backup"),
            actions=[JournalAction.from_dict(a) for a in data["actions"]],
            tag_edits=[JournalTagEdit.from_dict(t) for t in data.get("tag_edits", [])],
            rekordbox_db=data.get("rekordbox_db"),
            undo_notes=list(data.get("undo_notes") or []),
            undo_report=data.get("undo_report"),
        )


def new_run_id() -> str:
    """A sortable, unique run id: ``YYYYmmdd-HHMMSS-<6 hex>``."""
    return f"{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"


def _fullfsync(fd: int) -> None:
    """F_FULLFSYNC: on macOS plain fsync does not flush the drive (ruling W8)."""
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):
        os.fsync(fd)


def write_journal(journal: Journal) -> None:
    """Atomically persist the journal to ``<run_dir>/journal.json``.

    Writes a sibling temp file, fsyncs it, then ``os.replace``s it into place —
    so a reader never sees a half-written journal, and the rename is durable.
    """
    if journal.run_dir is None:
        raise ValueError("journal.run_dir must be set before writing")
    journal.run_dir.mkdir(parents=True, exist_ok=True)
    path = journal.run_dir / JOURNAL_NAME
    # Per-process temp name so a stale temp from a crashed run isn't shared.
    tmp = path.with_suffix(f".json.{os.getpid()}.tmp")
    data = json.dumps(journal.to_dict(), indent=2)
    with tmp.open("w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        _fullfsync(f.fileno())
    os.replace(tmp, path)
    # fsync the directory so the rename itself is durable across a power loss.
    dir_fd = os.open(journal.run_dir, os.O_RDONLY)
    try:
        _fullfsync(dir_fd)
    finally:
        os.close(dir_fd)


def load_journal(run_dir: Path) -> Journal:
    path = run_dir / JOURNAL_NAME
    data = json.loads(path.read_text(encoding="utf-8"))
    journal = Journal.from_dict(data)
    journal.run_dir = run_dir
    return journal


def list_runs(runs_dir: Path, *, broken: list | None = None) -> list[Journal]:
    """All runs under ``runs_dir``, newest first. Missing dir → empty list.

    A single unreadable/corrupt journal is left out of the list rather than
    failing the whole listing — one bad file must not blind the user to every
    other run (and the undo it offers). Pass a list as ``broken`` to have each
    unreadable journal added to it (``rb_undo.BrokenJournal``), so a caller can
    show it as a broken run instead of skipping it silently (ruling W10).
    """
    if not runs_dir.is_dir():
        return []
    journals = []
    for child in runs_dir.iterdir():
        if (child / JOURNAL_NAME).exists():
            try:
                journals.append(load_journal(child))
            except Exception as exc:
                # Any malformed journal (bad JSON, wrong shape, schema drift) is
                # kept out of the list — one corrupt file must never blind the whole
                # listing — and reported to a caller that asks for broken runs.
                if broken is not None:
                    from .rb_undo import BrokenJournal

                    broken.append(BrokenJournal(str(child / JOURNAL_NAME), f"{type(exc).__name__}: {exc}"))
                continue
    journals.sort(key=lambda j: j.run_id, reverse=True)
    return journals
