"""What the window knows about Rekordbox, kept in plain memory (ruling G4).

Rekordbox is read through ``rb_db.snapshot`` only (a private copy, plain SQL,
never a pyrekordbox database). The facts the pages need are loaded into plain
Python objects and the snapshot is closed at once. They are read again when the
live file's size or modified time has changed (``current()``) or when asked
(``refresh()``). With no Rekordbox library the service says so and every caller
carries on with no facts.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import rb_db
from ..paths import norm_key

NONE, READY, FAILED = "none", "ready", "failed"
NO_LIBRARY = "No Rekordbox library was found on this Mac. Everything else still works."


@dataclass(frozen=True)
class Cue:
    """One cue of an entry (L6): its kind (0 a memory cue, 1 and up a hot cue: 1 is A, 2
    is B and so on), where it is (ms), its loop length (ms, 0 for none), its comment."""
    kind: int
    position: int
    loop: int
    comment: str


CUE_NEAR_MS = 2000  # L3: "within two seconds"


def cues_lacking(mine, other) -> list[Cue]:
    """The cues of ``mine`` that ``other`` lacks (window ruling L3): a cue with no cue of
    the same kind (the same hot cue letter, or a memory cue) within two seconds, with the
    same loop length and the same comment, on the other entry."""
    return [c for c in mine
            if not any(o.kind == c.kind and abs(o.position - c.position) <= CUE_NEAR_MS
                       and o.loop == c.loop and o.comment == c.comment for o in other)]


@dataclass
class TrackFact:
    id: str
    path: str
    title: str | None = None
    artist: str | None = None
    genre: str | None = None
    rating: int = 0
    plays: int = 0
    cues: int = 0
    playlists: int = 0
    length: int = 0  # seconds, as Rekordbox measured it (0 when it has not)
    cue_list: list[Cue] = field(default_factory=list)   # L6: its cues, in place order
    mytags: list[str] = field(default_factory=list)     # L6: its My Tag ids
    history: int = 0                                     # L6: its history entries


@dataclass
class Playlist:
    id: str
    name: str
    parent: str | None
    folder: bool  # Attribute 1 is a folder
    seq: int = 0


@dataclass
class Facts:
    tracks: dict[str, TrackFact] = field(default_factory=dict)  # by norm_key(path)
    by_id: dict[str, TrackFact] = field(default_factory=dict)
    playlists: dict[str, Playlist] = field(default_factory=dict)
    entries: dict[str, list[str]] = field(default_factory=dict)  # playlist id -> content ids in order
    read_at: float = 0.0
    signature: tuple = ()
    at: dict[str, list[TrackFact]] = field(default_factory=dict)  # by norm_key(path): every entry there
    _real: dict[str, TrackFact] | None = field(default=None, repr=False)

    def find(self, path) -> TrackFact | None:
        """The track at ``path``, matched as written and with links resolved on both
        sides (a library reached through a symlink, a firmlink or
        /System/Volumes/Data is the same folder to Rekordbox)."""
        t = self.tracks.get(key(path))
        if t is not None:
            return t
        if self._real is None:
            self._real = {}
            for t in self.tracks.values():
                self._real.setdefault(key(os.path.realpath(t.path)), t)
        real = os.path.realpath(path)
        return self.tracks.get(key(real)) or self._real.get(key(real))

    def find_all(self, path) -> list[TrackFact]:
        """Every entry at ``path`` (a file can have two), lowest ID first; [] for none."""
        t = self.find(path)
        if t is None:
            return []
        return sorted(self.at.get(key(t.path), [t]), key=lambda x: (len(x.id), x.id))


def key(path) -> str:
    """Tracks are matched by path in NFC form with case folded (G4)."""
    return norm_key(Path(path))


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def live_signature(live_db: Path) -> tuple:
    """Size and modified time of the live file and its -wal (no file is opened)."""
    sig = []
    for p in (live_db, live_db.with_name(live_db.name + "-wal")):
        try:
            st = p.stat()
            sig.append((st.st_size, st.st_mtime_ns))
        except OSError:
            sig.append(None)
    return tuple(sig)


def load_facts(q) -> Facts:
    """The facts, read with plain SQL through ``q(sql, params)`` on a copy."""
    f = Facts()
    alive = "coalesce({t}.rb_local_deleted, 0) = 0"
    rows = q("SELECT c.ID, c.FolderPath, c.Title, a.Name, g.Name, c.Rating, c.DJPlayCount, c.Length "
             "FROM djmdContent c LEFT JOIN djmdArtist a ON a.ID = c.ArtistID "
             "LEFT JOIN djmdGenre g ON g.ID = c.GenreID WHERE " + alive.format(t="c"))
    for cid, path, title, artist, genre, rating, plays, length in rows:
        if not path:
            continue
        t = TrackFact(id=str(cid), path=str(path), title=title, artist=artist, genre=genre,
                      rating=_int(rating), plays=_int(plays), length=_int(length))
        f.tracks[key(path)] = t
        f.at.setdefault(key(path), []).append(t)
        f.by_id[t.id] = t
    # L6: each entry's cues (kind, place, loop length, comment), My Tags and history
    for cid, kind, pos, out, comment in q("SELECT ContentID, Kind, InMsec, OutMsec, Comment FROM djmdCue WHERE "
                                          + alive.format(t="djmdCue") + " ORDER BY ContentID, InMsec, ID"):
        t = f.by_id.get(str(cid))
        if t is not None:
            pos, out = _int(pos), _int(out)
            t.cue_list.append(Cue(_int(kind), pos, out - pos if out > pos else 0, comment or ""))
            t.cues = len(t.cue_list)
    for cid, tag in q("SELECT ContentID, MyTagID FROM djmdSongMyTag WHERE " + alive.format(t="djmdSongMyTag")):
        t = f.by_id.get(str(cid))
        if t is not None and tag is not None:
            t.mytags.append(str(tag))
    for t in f.by_id.values():
        t.mytags.sort(key=lambda x: (len(x), x))
    for cid, n in q("SELECT ContentID, count(*) FROM djmdSongHistory WHERE " + alive.format(t="djmdSongHistory")
                    + " GROUP BY ContentID"):
        t = f.by_id.get(str(cid))
        if t is not None:
            t.history = _int(n)
    for pid, name, parent, attr, seq in q("SELECT ID, Name, ParentID, Attribute, Seq FROM djmdPlaylist "
                                          "WHERE " + alive.format(t="djmdPlaylist")):
        f.playlists[str(pid)] = Playlist(str(pid), name or "", str(parent) if parent else None,
                                         _int(attr) == 1, _int(seq))
    seen: dict[str, set[str]] = {}
    for pid, cid, _no in q("SELECT PlaylistID, ContentID, TrackNo FROM djmdSongPlaylist WHERE "
                           + alive.format(t="djmdSongPlaylist") + " ORDER BY PlaylistID, TrackNo"):
        pid, cid = str(pid), str(cid)
        f.entries.setdefault(pid, []).append(cid)
        seen.setdefault(cid, set()).add(pid)
    for cid, pids in seen.items():
        t = f.by_id.get(cid)
        if t is not None:
            t.playlists = len(pids)
    return f


class RbFacts:
    """The facts service. ``live`` and ``probes`` are for tests; by default the
    library is located from Rekordbox's own settings under ``home``."""

    def __init__(self, home: Path, *, live: Path | None = None, probes=None,
                 snapshot: Callable = rb_db.snapshot) -> None:
        self.home = Path(home)
        self._live = Path(live) if live is not None else None
        self._probes = probes
        self._snapshot = snapshot
        self._lock = threading.Lock()
        self.facts: Facts | None = None
        self.state = NONE
        self.message = NO_LIBRARY
        self.reads = 0  # how many snapshots were taken (tests use it)
        self.detail: str | None = None  # the technical reason of the last failure (for help, not the page)

    # -- where ---------------------------------------------------------------------
    def live_db(self) -> Path | None:
        if self._live is not None:
            return self._live if self._live.is_file() else None
        return rb_db.locate_db(self.home)

    def probes(self):
        if self._probes is None:
            from ..rb_probes import real_probes

            self._probes = real_probes()
        return self._probes

    # -- reading -------------------------------------------------------------------
    def refresh(self, *, step: Callable[[int, int, str], None] | None = None) -> Facts | None:
        """Read the facts again now (the Refresh button and the refresh job)."""
        step = step or (lambda *a: None)
        with self._lock:
            live = self.live_db()
            if live is None:
                self.facts, self.state, self.message = None, NONE, NO_LIBRARY
                return None
            step(0, 3, "Copying your Rekordbox library")
            sig = live_signature(live)
            try:
                snap = self._snapshot(live)
            except Exception as exc:  # a failed copy keeps the old facts
                self.state, self.detail = FAILED, f"{type(exc).__name__}: {exc}"
                plain = str(exc) if isinstance(exc, rb_db.RbError) and not str(exc).startswith("internal") else ""
                self.message = ((plain + " ") if plain else "Rekordbox's library could not be read just now. ") + \
                    "If Rekordbox is open, wait a moment, then press Refresh to try again."
                return self.facts
            self.reads += 1
            try:
                step(1, 3, "Reading tracks and playlists")
                facts = load_facts(snap.query)
                from .playfacts import attach_play_facts  # P1: History and Sets, in the same pass
                attach_play_facts(facts, snap.query)
            except Exception as exc:
                self.state, self.detail = FAILED, f"{type(exc).__name__}: {exc}"
                self.message = ("Rekordbox's library could not be read: its layout is not one this app "
                                "knows. Press Refresh to try again; if it happens again, ask for help.")
                return self.facts
            finally:
                snap.close()
            step(2, 3, "Closing the copy")
            facts.read_at, facts.signature = time.time(), sig
            self.facts, self.state, self.detail = facts, READY, None
            n_pl = sum(1 for p in facts.playlists.values() if not p.folder)
            self.message = (f"Read {len(facts.tracks):,} track{'s' if len(facts.tracks) != 1 else ''} and "
                            f"{n_pl:,} playlist{'s' if n_pl != 1 else ''}.")
            step(3, 3, "Done")
            return facts

    def current(self) -> Facts | None:
        """The facts, read again first when the live file's size or time changed."""
        live = self.live_db()
        if live is None:
            if self.state != NONE:
                self.facts, self.state, self.message = None, NONE, NO_LIBRARY
            return None
        if self.facts is None or self.facts.signature != live_signature(live):
            return self.refresh()
        return self.facts

    def knows(self, path) -> TrackFact | None:
        """The track Rekordbox has at ``path``, or None. None also when the facts
        are unknown: a caller that must refuse on unknown facts uses ``which_known``."""
        f = self.current()
        return f.find(path) if f else None

    def which_known(self, paths) -> tuple[bool, list]:
        """``(facts_known, the paths Rekordbox knows)``, reading Rekordbox at most
        once. ``facts_known`` is False when there is a Rekordbox library but its
        facts could not be read (or are out of date and could not be read again):
        then nobody can say the files are safe to move. With no Rekordbox library
        at all it is True and nothing is known."""
        if self.live_db() is None:
            return True, []
        f = self.current()
        if f is None or self.state != READY:
            return False, []
        return True, [p for p in paths if f.find(p) is not None]

    def is_open(self) -> bool | None:
        """Is Rekordbox running? None when that cannot be told."""
        try:
            return bool(self.probes().processes())
        except Exception:
            return None

    def status(self) -> dict:
        f = self.facts
        live = self.live_db()
        return {
            "state": self.state if live is not None else NONE,
            "message": self.message if live is not None else NO_LIBRARY,
            "found": live is not None,
            "open": self.is_open() if live is not None else None,
            "read_at": f.read_at if f else None,
            "tracks": len(f.tracks) if f else 0,
            "playlists": sum(1 for p in f.playlists.values() if not p.folder) if f else 0,
            "stale": bool(f and live is not None and f.signature != live_signature(live)),
            "detail": self.detail if live is not None else None,
        }
