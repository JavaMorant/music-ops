"""The Sets page's pool (rulings S1, S2, P1, P2).

Built from the window's snapshot facts only (``rbfacts`` and its play facts): no
file is opened, no tag is read, no USB stick is read, so a set can be proposed with
the library drive away (P4, G12). One candidate per recording (P2), used through
its shown entry, with that entry's ID, tempo, key, genre, length and the plays of
the whole recording; and, from his sessions, how often each recording was played
straight after another.

Left out, and counted per reason (the first that applies): no tempo or no key;
shorter than 90 seconds or longer than 10 minutes (never for a must-play); an entry
that is not inside the library or a source folder; a file with two Rekordbox
entries (the writer adds tracks by entry, and two entries on one file are not told
apart in a playlist).

A candidate also carries its song: the duplicate rules' core title with its artist
(S2), so the search never proposes two versions of one song; and the set of his
genres it belongs to (N4a): through the genre's playlist, the genre's folder in the
library, or Rekordbox's Genre of any of its entries.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .. import camelot
from .. import versions as V
from ..paths import norm_key
from ..setplan.pool import Candidate
from .playfacts import LIBRARY, SOURCE

MIN_LENGTH, MAX_LENGTH = 90, 600  # seconds
NO_TEMPO_KEY, LENGTH, PLACE, TWO_ENTRIES = "no_tempo_key", "length", "place", "two_entries"
REASONS = (NO_TEMPO_KEY, LENGTH, PLACE, TWO_ENTRIES)
GONE = "gone"  # a must-play whose entry is not in the Collection any more


def reason_words(reason: str, *, n: int | None = None) -> str:
    """Why tracks were left out, in plain words (G10)."""
    they = "it has" if n == 1 else "they have"
    return {
        NO_TEMPO_KEY: f"Rekordbox has no tempo or no key for {'it' if n == 1 else 'them'} yet: analyse "
                      f"{'it' if n == 1 else 'them'} in Rekordbox",
        LENGTH: "shorter than 1:30 or longer than 10 minutes (intros, skits, samples, mixes)",
        PLACE: "the file is not in your library or in a folder you get new music in",
        TWO_ENTRIES: f"the file has two entries in Rekordbox, so {they} to be sorted out there first",
        GONE: "it is not in your Rekordbox Collection any more",
    }[reason]


@dataclass(eq=False)
class SetCandidate(Candidate):
    """A recording the set can use, through its shown entry (P2)."""

    entry_id: str = ""
    key_name: str | None = None          # the key as Rekordbox writes it ("Fm", "8A")
    rb_genre: str | None = None          # the shown entry's own Rekordbox Genre
    song: tuple | None = None            # (artist, core title): one version of a song per set (S2)
    genres: frozenset = frozenset()      # his genres it belongs to (N4a)
    rating: int = 0
    cues: int = 0
    history: int = 0
    place: str = ""
    entries: tuple = ()                  # every entry ID of the recording, the shown one first

    __eq__ = object.__eq__
    __hash__ = object.__hash__


@dataclass
class Genre:
    name: str
    playlist: str | None = None   # its playlist in the genre folder in Rekordbox
    folder: str | None = None     # its top-level folder in the library


@dataclass
class Pool:
    candidates: list[SetCandidate] = field(default_factory=list)
    by_entry: dict[str, SetCandidate] = field(default_factory=dict)  # every entry of a pooled recording
    follows: dict[str, Counter] = field(default_factory=dict)        # recording -> recording -> times
    left_out: Counter = field(default_factory=Counter)               # reason -> recordings
    why: dict[str, str] = field(default_factory=dict)                # recording id -> reason
    must_missing: dict[str, str] = field(default_factory=dict)       # must-play entry ID -> reason
    genres: list[Genre] = field(default_factory=list)
    recordings: int = 0

    def candidate(self, entry_id) -> SetCandidate | None:
        return self.by_entry.get(str(entry_id))

    def left_out_rows(self) -> list[dict]:
        return [{"reason": r, "count": self.left_out[r], "words": reason_words(r, n=self.left_out[r])}
                for r in REASONS if self.left_out.get(r)]


# --- his genres (N4a), with the drive away too -------------------------------------------------
def _folders_from_paths(paths, library: Path) -> list[str]:
    """The library's top-level folders as Rekordbox's paths name them (no disk read)."""
    base = norm_key(Path(library)).rstrip(os.sep) + os.sep
    depth = len(Path(library).parts)
    seen: dict[str, str] = {}
    for p in paths:
        parts = Path(p).parts
        if len(parts) > depth + 1 and norm_key(Path(p)).startswith(base):
            seen.setdefault(V.norm_text(parts[depth]), parts[depth])
    return sorted(seen.values(), key=str.casefold)


def his_set_genres(facts, folder_name: str, library: Path | None, paths=()) -> tuple[list[Genre], str | None]:
    """His genres in his order: the playlists in Rekordbox's genre folder whose name
    matches a top-level folder of the library (N4a). The folders come from the disk
    when the library is plugged in, else from Rekordbox's paths. Without that folder in
    Rekordbox, the library's folders are the genres. ``(genres, a plain note or None)``."""
    from .libindex import top_folders

    if library is not None and Path(library).is_dir():
        folders = top_folders(library)
    elif library is not None:
        folders = _folders_from_paths(paths, library)
    else:
        folders = []
    by_key = {V.norm_text(f): f for f in folders}
    if facts is None:
        return [Genre(f, None, f) for f in folders], None
    want = folder_name.casefold().strip()
    parents = {p.id for p in facts.playlists.values() if p.folder and p.name.casefold().strip() == want}
    kids = sorted((p for p in facts.playlists.values() if not p.folder and p.parent in parents),
                  key=lambda p: (p.seq, p.name.casefold()))
    out: list[Genre] = []
    seen: set[str] = set()
    for p in kids:
        k = V.norm_text(p.name)
        if not p.name or k in seen:
            continue
        if k in by_key or not folders:
            seen.add(k)
            out.append(Genre(p.name, p.id, by_key.get(k)))
    if out:
        return out, None
    note = (f'Rekordbox has no playlists in a folder named "{folder_name}" that match your library\'s folders, '
            "so your genres here are your library's own folders.")
    return [Genre(f, None, f) for f in folders], note if folders else None


# --- the pool ---------------------------------------------------------------------------------
def song_of(e) -> tuple | None:
    """(artist, core title) of an entry as the duplicate rules see it, or None when it
    has no clear song (no title, or a title like "Intro"). The artist is Rekordbox's,
    else the "Artist - Title" part of the file's name."""
    if not e.title:
        return None
    stem = Path(e.path).stem
    d = V.describe(e.title, stem)
    if d.core is None or d.generic:
        return None
    artist, _ = V.split_artist(e.artist or "")
    if artist is None:
        clean = V.clean_stem(stem)
        artist = V.split_artist(clean.split(" - ", 1)[0])[0] if " - " in clean else None
    return (artist, d.core) if artist else None


def follows_of(pf) -> dict[str, Counter]:
    """How often each recording was played straight after another, from his sessions
    (history lists in order; a recording after itself is not counted)."""
    of = pf.folded().of
    out: dict[str, Counter] = {}
    for h in pf.lists:
        recs = [of.get(i) for i in h.items]
        for a, b in zip(recs, recs[1:]):
            if a and b and a != b:
                out.setdefault(a, Counter())[b] += 1
    return out


def _under(folder_key: str, path: str) -> bool:
    return norm_key(Path(path)).startswith(folder_key)


def build_pool(pf, facts, *, library: Path | None, sources=(), genres: list[Genre] | None = None,
               must=()) -> Pool:
    """The pool from the play facts (``pf``, a ``PlayFacts``) and the facts' playlists
    (``facts``). ``must`` holds the must-play entry IDs: never left out for their length."""
    pf.locate(library, sources)
    folded = pf.folded()
    must = {str(m) for m in must}
    genres = list(genres or [])
    per_path = Counter(norm_key(Path(e.path)) for e in pf.entries.values())
    members: list[tuple[Genre, set, str | None, str]] = []
    for g in genres:
        ids = set(facts.entries.get(g.playlist, ())) if facts is not None and g.playlist else set()
        prefix = (norm_key(Path(library) / g.folder).rstrip(os.sep) + os.sep) if library and g.folder else None
        members.append((g, ids, prefix, V.norm_text(g.name)))
    pool = Pool(follows=follows_of(pf), genres=genres, recordings=len(folded.recordings))
    for rec in folded.recordings.values():
        e = rec.entry
        ids = list(rec.entries)
        is_must = any(i in must for i in ids)
        why = None
        if e.tempo is None or camelot.parse_key(e.key) is None:
            why = NO_TEMPO_KEY
        elif not (MIN_LENGTH <= e.length <= MAX_LENGTH) and not is_must:
            why = LENGTH
        elif e.place not in (LIBRARY, SOURCE):
            why = PLACE
        elif per_path[norm_key(Path(e.path))] > 1:
            why = TWO_ENTRIES
        if why:
            pool.left_out[why] += 1
            pool.why[rec.id] = why
            continue
        entries = [pf.entries[i] for i in ids]
        mine = []
        for g, pl_ids, prefix, gkey in members:
            if (any(i in pl_ids for i in ids) or (prefix and any(_under(prefix, x.path) for x in entries))
                    or any(x.genre and V.norm_text(x.genre) == gkey for x in entries)):
                mine.append(g.name)
        c = SetCandidate(
            path=Path(e.path), artist=e.artist or "", title=e.title or Path(e.path).stem,
            genre=mine[0] if mine else (e.genre or ""), bpm=e.tempo, camelot=camelot.parse_key(e.key),
            length_s=float(e.length) if e.length else None, norm_key=rec.id, low_bitrate=False,
            plays=rec.plays, entry_id=e.id, key_name=e.key, rb_genre=e.genre, song=song_of(e),
            genres=frozenset(mine), rating=e.rating, cues=e.cues, history=rec.history, place=e.place,
            entries=tuple(ids))
        pool.candidates.append(c)
        for i in ids:
            pool.by_entry[i] = c
    for m in sorted(must):
        if m in pool.by_entry:
            continue
        rid = folded.of.get(m)
        pool.must_missing[m] = pool.why.get(rid, GONE) if rid else GONE
    return pool


__all__ = ["SetCandidate", "Genre", "Pool", "build_pool", "his_set_genres", "song_of", "follows_of",
           "reason_words", "REASONS", "NO_TEMPO_KEY", "LENGTH", "PLACE", "TWO_ENTRIES", "GONE"]
