"""The Sets page's pool (rulings S1, S2, P1, P2).

Built from the window's snapshot facts only (``rbfacts`` and its play facts): no
file is opened, no tag is read, no USB stick is read, so a set can be proposed with
the library drive away (P4, G12). One candidate per recording (P2), used through
its shown entry, with that entry's ID, tempo, key, genre, length and the plays of
the whole recording; and, from his sessions, how often each recording was played
straight after another.

Left out, and counted per reason (the first that applies): no tempo or no key;
shorter than 90 seconds or longer than 10 minutes (never for a must-play); no entry
inside the library or a source folder (P2b: one is enough, and the shown entry is then
one of them, P2a); a file with two Rekordbox
entries (the writer adds tracks by entry, and two entries on one file are not told
apart in a playlist).

A candidate also carries its song, read widely for this rule only (S2a, never for
the duplicate rules): two candidates are one song when their core titles are equal
and either has no artist, or their artists share a name once each is split at "&",
",", " x ", " and ", "feat", "ft" and "vs". The search never proposes two versions of
one song (S2), through the marks a placed candidate takes and the marks that keep a
candidate out (``song_marks``, ``song_hits``). And it carries the set of his
genres it belongs to (N4a): through the genre's playlist, the genre's folder in the
library, or Rekordbox's Genre of any of its entries.
"""

from __future__ import annotations

import os
import re
import unicodedata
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
    song: tuple | None = None            # (core title, artist names): one version of a song per set (S2a)
    song_marks: frozenset = frozenset()  # what it takes when placed (S2a)
    song_hits: frozenset = frozenset()   # what keeps it out when another candidate took it (S2a)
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
    # Built once without must-plays (the length rule is the only one a must-play changes):
    # recordings left out only for their length, as candidates, and for those left out for
    # their length and something else, that other reason (what a must-play is told).
    length_only: dict[str, SetCandidate] = field(default_factory=dict, repr=False)
    after_length: dict[str, str] = field(default_factory=dict, repr=False)
    order: dict[int, int] = field(default_factory=dict, repr=False)   # id(candidate) -> place in the build
    of: dict[str, str] = field(default_factory=dict, repr=False)      # entry id -> recording id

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


# --- S2a: one version of a song per set, read widely (beside the pool, never in the duplicate rules) ---
_ARTIST_SPLIT = re.compile(r"&|,|\s+x\s+|\s+and\s+|\b(?:featuring|feat|ft|vs)\b\.?", re.I)


def artist_names(artist: str | None) -> frozenset:
    """The names in an artist field, split at "&", ",", " x ", " and ", "feat", "ft" and
    "vs" (whole words), each in the duplicate rules' text form. Empty when there is none."""
    out = set()
    for part in _ARTIST_SPLIT.split(unicodedata.normalize("NFKC", artist or "")):
        k = V.norm_text(part)
        if k and k not in V.MISSING_ARTISTS and not k.isdigit():
            out.add(k)
    return frozenset(out)


def set_song(e) -> tuple | None:
    """(core title, artist names) of an entry for the one-version rule (S2a), or None when it
    has no clear song (no title, or a title like "Intro"). The names are Rekordbox's artist's,
    else those of the "Artist - Title" part of the file's name; they may be empty."""
    if not e.title:
        return None
    stem = Path(e.path).stem
    d = V.describe(e.title, stem)
    if d.core is None or d.generic:
        return None
    names = artist_names(e.artist)
    if not names:
        clean = V.clean_stem(stem)
        names = artist_names(clean.split(" - ", 1)[0]) if " - " in clean else frozenset()
    return (d.core, names)


def same_song(a: tuple | None, b: tuple | None) -> bool:
    """S2a: equal core titles, and either has no artist or their artists share a name."""
    if a is None or b is None or a[0] != b[0]:
        return False
    return not a[1] or not b[1] or bool(a[1] & b[1])


def song_marks(song: tuple | None) -> frozenset:
    """What a placed candidate takes: its core title, and each of its names (or "no artist")."""
    if song is None:
        return frozenset()
    core, names = song
    return frozenset({("core", core)} | ({("name", core, n) for n in names} if names else {("anon", core)}))


def song_hits(song: tuple | None) -> frozenset:
    """What keeps a candidate out once taken: with no artist, any version of its core title;
    with artists, a version with no artist or one sharing a name. ``song_hits(a) & song_marks(b)``
    is not empty exactly when ``same_song(a, b)``."""
    if song is None:
        return frozenset()
    core, names = song
    return frozenset({("anon", core)} | {("name", core, n) for n in names}) if names else frozenset({("core", core)})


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
    return with_must(build_base(pf, facts, library=library, sources=sources, genres=genres), must)


def with_must(base: Pool, must=()) -> Pool:
    """The pool for a set with these must-plays: ``base`` (built with none) plus the must-plays
    it left out only for their length. ``base`` itself is never changed."""
    must = {str(m) for m in must}
    if not must:
        return base
    add = {id(c): c for c in base.length_only.values() if any(i in must for i in c.entries)}
    p = Pool(candidates=sorted([*base.candidates, *add.values()], key=lambda c: base.order[id(c)]),
             by_entry=dict(base.by_entry), follows=base.follows, left_out=Counter(base.left_out),
             why=dict(base.why), genres=base.genres, recordings=base.recordings, length_only=base.length_only,
             after_length=base.after_length, order=base.order, of=base.of)
    for c in add.values():
        for i in c.entries:
            p.by_entry[i] = c
        p.left_out[LENGTH] -= 1
        p.why.pop(c.norm_key, None)
    p.left_out = +p.left_out
    for m in sorted(must):
        if m in p.by_entry:
            continue
        rid = base.of.get(m)
        p.must_missing[m] = (base.after_length.get(rid) or p.why.get(rid, GONE)) if rid else GONE
    return p


def build_base(pf, facts, *, library: Path | None, sources=(), genres: list[Genre] | None = None) -> Pool:
    """The pool with no must-plays, keeping aside what a must-play would bring back (``with_must``)."""
    pf.locate(library, sources)
    folded = pf.folded()
    genres = list(genres or [])
    per_path = Counter(norm_key(Path(e.path)) for e in pf.entries.values())
    members: list[tuple[Genre, set, str | None, str]] = []
    for g in genres:
        ids = set(facts.entries.get(g.playlist, ())) if facts is not None and g.playlist else set()
        prefix = (norm_key(Path(library) / g.folder).rstrip(os.sep) + os.sep) if library and g.folder else None
        members.append((g, ids, prefix, V.norm_text(g.name)))
    pool = Pool(follows=follows_of(pf), genres=genres, recordings=len(folded.recordings), of=dict(folded.of))
    for rec in folded.recordings.values():
        e = rec.entry
        ids = list(rec.entries)
        why = None
        if e.tempo is None or camelot.parse_key(e.key) is None:
            why = NO_TEMPO_KEY
        elif not any(pf.entries[i].place in (LIBRARY, SOURCE) for i in ids):  # P2b: any of its entries
            why = PLACE
        elif per_path[norm_key(Path(e.path))] > 1:
            why = TWO_ENTRIES
        length_out = why != NO_TEMPO_KEY and not (MIN_LENGTH <= e.length <= MAX_LENGTH)
        if length_out:  # the first reason that applies is the length; a must-play is told the next one
            if why:
                pool.after_length[rec.id] = why
            why = LENGTH
        if why and not (why == LENGTH and rec.id not in pool.after_length):
            pool.left_out[why] += 1
            pool.why[rec.id] = why
            continue
        entries = [pf.entries[i] for i in ids]
        song = set_song(e)
        mine = []
        for g, pl_ids, prefix, gkey in members:
            if (any(i in pl_ids for i in ids) or (prefix and any(_under(prefix, x.path) for x in entries))
                    or any(x.genre and V.norm_text(x.genre) == gkey for x in entries)):
                mine.append(g.name)
        c = SetCandidate(
            path=Path(e.path), artist=e.artist or "", title=e.title or Path(e.path).stem,
            genre=mine[0] if mine else (rec.genre or ""), bpm=e.tempo, camelot=camelot.parse_key(e.key),
            length_s=float(e.length) if e.length else None, norm_key=rec.id, low_bitrate=False,
            plays=rec.plays, entry_id=e.id, key_name=e.key, rb_genre=e.genre, song=song,
            song_marks=song_marks(song), song_hits=song_hits(song),
            genres=frozenset(mine), rating=e.rating, cues=e.cues, history=rec.history, place=e.place,
            entries=tuple(ids))
        pool.order[id(c)] = len(pool.order)
        if length_out:  # left out unless it is a must-play (with_must)
            pool.left_out[LENGTH] += 1
            pool.why[rec.id] = LENGTH
            pool.length_only[rec.id] = c
            continue
        pool.candidates.append(c)
        for i in ids:
            pool.by_entry[i] = c
    return pool


__all__ = ["SetCandidate", "Genre", "Pool", "build_pool", "build_base", "with_must", "his_set_genres", "song_of", "follows_of",
           "set_song", "same_song", "song_marks", "song_hits", "artist_names",
           "reason_words", "REASONS", "NO_TEMPO_KEY", "LENGTH", "PLACE", "TWO_ENTRIES", "GONE"]
