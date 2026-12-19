"""Play facts: what the History and Sets pages know about Rekordbox (ruling P1).

Loaded in the same snapshot pass as the window's other facts (``rbfacts``), with
plain SQL on the snapshot's private copy, and kept in plain memory. Nothing here
reads a USB stick or opens a file in the library: a path is only compared with
the library folder and the source folders as text.

``PlayFacts`` carries, per Collection entry (a ``djmdContent`` row), its tempo,
key, dates, genre, rating, play counter, length, cue count and history count;
and the history lists with their entries in order. Rows Rekordbox marks as
deleted are left out, and so are history entries whose track is not in the
Collection any more.

``fold`` (ruling P2) counts a recording once: entries whose titles are equal
after Unicode folding, whose artists are the same artist entry and whose
lengths are within two seconds are one recording, shown and used through one
entry. Every view uses it.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..paths import STATE_DIRNAMES, norm_key

LIBRARY, SOURCE, ELSEWHERE = "library", "source", "elsewhere"
FOLD_SECONDS = 2  # P2: lengths within two seconds
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_NUMBER = re.compile(r"\((\d+)\)\s*$")


@dataclass
class PlayEntry:
    """One Collection entry, as the History and Sets pages see it."""

    id: str
    path: str
    title: str | None = None
    artist: str | None = None
    artist_id: str | None = None
    genre: str | None = None
    tempo: float | None = None   # beats per minute (Rekordbox stores it times 100); None when not analysed
    key: str | None = None       # the key name as Rekordbox writes it ("Fm", "8A")
    added: str | None = None     # the date it was added to the Collection, YYYY-MM-DD
    file_date: str | None = None  # the file's own date, YYYY-MM-DD
    rating: int = 0
    plays: int = 0               # the all-time play counter
    length: int = 0              # seconds, as Rekordbox measured it (0 when unknown)
    cues: int = 0
    history: int = 0             # how many history entries point at it
    place: str = ELSEWHERE       # LIBRARY, SOURCE or ELSEWHERE (see PlayFacts.locate)

    @property
    def got(self) -> str | None:
        """When he got the track: the file's own date, else the date it was added (H7)."""
        return self.file_date or self.added


@dataclass
class HistoryList:
    """One Rekordbox history list: the tracks of one stick session, in order."""

    id: str
    name: str
    date: str | None          # the day it was made (the day the stick was read in), YYYY-MM-DD
    made: str = ""            # the full stamp it was made at, for ordering lists of one day
    number: int = 0           # the number in brackets at the end of its name, 0 when none
    items: list[str] = field(default_factory=list)  # entry ids in play order


@dataclass
class PlayFacts:
    entries: dict[str, PlayEntry] = field(default_factory=dict)   # by entry id
    lists: list[HistoryList] = field(default_factory=list)        # every history list, empty ones too
    dropped: int = 0  # history entries left out: their track is not in the Collection
    # Playlists and folders Rekordbox keeps marked deleted: (id, parent id, name, is a folder). The writer's
    # edit 4 still finds such a row by its name, so a set may never take one of their names (S7).
    deleted_playlists: list[tuple[str, str, str, bool]] = field(default_factory=list)
    _located: tuple | None = field(default=None, repr=False)
    _folded: dict = field(default_factory=dict, repr=False)

    def locate(self, library: Path | None, sources: Iterable[Path] = ()) -> PlayFacts:
        """Mark each entry's place: inside the library, inside a source folder, or
        elsewhere. Paths are compared as text in the window's form (NFC, case
        folded); nothing is opened or checked on disk, so it works with the drive away."""
        sources = [s for s in sources or () if s]
        sig = (str(library) if library else None, tuple(str(s) for s in sources))
        if self._located == sig:
            return self
        lib = _prefix(library) if library else None
        srcs = [_prefix(s) for s in sources]
        for e in self.entries.values():
            k = norm_key(Path(e.path))
            if lib and k.startswith(lib):
                # The scanners' own rule (paths.is_track_file): a file in a hidden or state folder
                # inside the library (the set-aside folder, the runs' backups) is not a library track.
                e.place = ELSEWHERE if _state_or_hidden(k[len(lib):]) else LIBRARY
            elif any(k.startswith(s) for s in srcs):
                e.place = SOURCE
            else:
                e.place = ELSEWHERE
        self._located, self._folded = sig, {}
        return self

    def folded(self) -> Folded:
        """The recordings (P2), worked out once per place marking."""
        f = self._folded.get("f")
        if f is None:
            f = self._folded["f"] = fold(self.entries.values())
        return f


def _prefix(folder) -> str:
    return norm_key(Path(folder)).rstrip(os.sep) + os.sep


_STATE = frozenset(n.casefold() for n in STATE_DIRNAMES)


def _state_or_hidden(rest: str) -> bool:
    """``rest`` (a path below the library, in the window's form): is the file hidden, or in a
    hidden folder or a state folder such as the set-aside folder?"""
    parts = rest.split(os.sep)
    return any(p.startswith(".") for p in parts) or any(p in _STATE for p in parts[:-1])


def _date(value) -> str | None:
    m = _DATE.search(str(value or ""))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _int(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _tempo(v) -> float | None:
    n = _int(v)
    return round(n / 100, 2) if n > 0 else None


def load_play_facts(q, cues: dict[str, int] | None = None) -> PlayFacts:
    """The play facts, read with plain SQL through ``q(sql, params)`` on a copy.
    ``cues`` (entry id -> cue count) is taken from the facts already read when given."""
    pf = PlayFacts()
    alive = "coalesce({t}.rb_local_deleted, 0) = 0"
    rows = q("SELECT c.ID, c.FolderPath, c.Title, c.ArtistID, a.Name, g.Name, c.BPM, k.ScaleName, "
             "c.StockDate, c.created_at, c.DateCreated, c.Rating, c.DJPlayCount, c.Length "
             "FROM djmdContent c LEFT JOIN djmdArtist a ON a.ID = c.ArtistID "
             "LEFT JOIN djmdGenre g ON g.ID = c.GenreID LEFT JOIN djmdKey k ON k.ID = c.KeyID "
             "WHERE " + alive.format(t="c"))
    for cid, path, title, aid, artist, genre, bpm, key, stock, created, fdate, rating, plays, length in rows:
        if not path:
            continue
        e = PlayEntry(id=str(cid), path=str(path), title=title or None, artist=artist or None,
                      artist_id=str(aid) if aid not in (None, "") else None, genre=genre or None,
                      tempo=_tempo(bpm), key=key or None, added=_date(stock) or _date(created),
                      file_date=_date(fdate), rating=_int(rating), plays=_int(plays), length=_int(length))
        pf.entries[e.id] = e
    if cues is None:
        cues = {str(cid): _int(n) for cid, n in q(
            "SELECT ContentID, count(*) FROM djmdCue WHERE " + alive.format(t="djmdCue") + " GROUP BY ContentID")}
    for cid, n in cues.items():
        e = pf.entries.get(str(cid))
        if e is not None:
            e.cues = _int(n)
    by_id: dict[str, HistoryList] = {}
    for hid, name, attr, made, created in q(
            "SELECT ID, Name, Attribute, DateCreated, created_at FROM djmdHistory WHERE "
            + alive.format(t="djmdHistory")):
        if _int(attr) == 1:  # a year or month folder, not a list
            continue
        name = name or ""
        m = _NUMBER.search(name)
        h = HistoryList(id=str(hid), name=name, date=_date(made) or _date(name) or _date(created),
                        made=str(made or created or ""), number=int(m.group(1)) if m else 0)
        by_id[h.id] = h
    for hid, cid, _no in q("SELECT HistoryID, ContentID, TrackNo FROM djmdSongHistory WHERE "
                           + alive.format(t="djmdSongHistory") + " ORDER BY HistoryID, TrackNo, ID"):
        h = by_id.get(str(hid))
        if h is None:
            continue
        e = pf.entries.get(str(cid))
        if e is None:
            pf.dropped += 1
            continue
        h.items.append(e.id)
        e.history += 1
    for pid, parent, name, attr in q("SELECT ID, ParentID, Name, Attribute FROM djmdPlaylist "
                                     "WHERE coalesce(rb_local_deleted, 0) != 0"):
        pf.deleted_playlists.append((str(pid), str(parent or "root"), name or "", _int(attr) == 1))
    pf.lists = sorted(by_id.values(), key=session_order)
    return pf


def session_order(h: HistoryList) -> tuple:
    """H1: by date, then by the number in brackets, then by when it was made."""
    return (h.date or "", h.number, h.made, _id_order(h.id))


def attach_play_facts(facts, q) -> None:
    """Called once from ``rbfacts`` in the same snapshot pass. A failure here never
    stops the other pages: ``facts.play`` is then None and ``facts.play_problem`` says why."""
    try:
        cues = {t.id: t.cues for t in facts.by_id.values()}
        facts.play = load_play_facts(q, cues=cues)
        facts.play_problem = None
    except Exception as exc:
        facts.play = None
        facts.play_problem = f"{type(exc).__name__}: {exc}"


# --- P2: one recording, counted once -----------------------------------------------------------
def fold_title(title: str | None) -> str:
    """A title in Unicode-folded form: compatibility forms, case and spacing ignored."""
    t = unicodedata.normalize("NFKC", title or "").casefold()
    return " ".join(t.split())


@dataclass
class Recording:
    """One recording: the entry it is shown through and every entry folded into it."""

    entry: PlayEntry
    entries: list[str]        # entry ids, the shown one first
    plays: int = 0            # the play counters, summed
    history: int = 0          # the history entries, summed
    genre: str | None = None  # P2c: its library entry's Genre (the lowest id when several), else the shown entry's

    @property
    def id(self) -> str:
        return self.entry.id


@dataclass
class Folded:
    recordings: dict[str, Recording] = field(default_factory=dict)  # by the shown entry's id
    of: dict[str, str] = field(default_factory=dict)               # entry id -> recording id

    def recording(self, entry_id: str) -> Recording | None:
        rid = self.of.get(str(entry_id))
        return self.recordings.get(rid) if rid else None

    @property
    def folded_entries(self) -> int:
        """How many entries were folded into another entry's recording."""
        return sum(len(r.entries) - 1 for r in self.recordings.values())


def _id_order(i: str) -> tuple:
    s = str(i)
    return (0, int(s), s) if s.isdigit() else (1, 0, s)


def shown_first(e: PlayEntry) -> tuple:
    """P2a: first the entries inside the library or a source folder, and only when there are
    none, the rest; within each, P2's order: more cues, then more plays, then inside the
    library, then the lower id."""
    return (0 if e.place in (LIBRARY, SOURCE) else 1,
            -e.cues, -e.plays, 0 if e.place == LIBRARY else 1, _id_order(e.id))


def fold(entries: Iterable[PlayEntry], *, choose: Callable[[PlayEntry], tuple] = shown_first) -> Folded:
    """Fold entries into recordings (P2). Two entries are one recording when their
    titles are equal after Unicode folding, they have the same artist entry (or
    both have none) and their lengths are within two seconds. An entry with no
    title or no known length stays a recording of its own. Lengths are grouped
    from the shortest up: an entry joins the group when it is within two seconds
    of the group's shortest, so a chain of small steps never folds far-apart lengths."""
    out = Folded()
    groups: dict[tuple, list[PlayEntry]] = {}
    for e in entries:
        t = fold_title(e.title)
        if not t or e.length <= 0:
            _add(out, [e], choose)
            continue
        groups.setdefault((t, e.artist_id), []).append(e)
    for members in groups.values():
        members.sort(key=lambda e: (e.length, _id_order(e.id)))
        run: list[PlayEntry] = []
        for e in members:
            if run and e.length - run[0].length > FOLD_SECONDS:
                _add(out, run, choose)
                run = []
            run.append(e)
        if run:
            _add(out, run, choose)
    return out


def _add(out: Folded, members: list[PlayEntry], choose) -> None:
    members = sorted(members, key=choose)
    shown = members[0]
    filed = sorted((m for m in members if m.place == LIBRARY and m.genre), key=lambda m: _id_order(m.id))
    r = Recording(entry=shown, entries=[m.id for m in members], plays=sum(m.plays for m in members),
                  history=sum(m.history for m in members), genre=filed[0].genre if filed else shown.genre)
    out.recordings[shown.id] = r
    for m in members:
        out.of[m.id] = shown.id
