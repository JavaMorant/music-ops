"""The library index and his genres (used by New music now, by Duplicates next).

The index holds every track file in the library as a duplicate-rules record
(``dedup_v2.FileInfo``: tags and length through the metadata cache, G6; a file
in iCloud and not on this Mac is never opened, G13) with its Rekordbox facts
where Rekordbox knows the file (G4): in the Collection, cue count, playlist
count, rating, play count and the genre playlists it sits in. It is built by a
job with progress and cancel (G5), kept in memory, and built again when asked
or when the library or Rekordbox's facts changed (``stale``).

His genres (N4) are the playlists inside the Rekordbox playlist folder named in
the settings (default "DJ Library"). With no Rekordbox library, or no such
folder, the library's own top-level folders are the genres, and the page says
so plainly.
"""

from __future__ import annotations

import dataclasses
import os
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import versions as V
from ..dedup_v2 import FileInfo, dedup_key
from ..paths import STATE_DIRNAMES, is_track_file, norm_key

# --- his genres (N4) ------------------------------------------------------------------------


@dataclass
class Genres:
    source: str                      # "rekordbox" | "folders"
    names: list[str]
    playlists: dict[str, str] = field(default_factory=dict)   # genre name -> Rekordbox playlist id
    message: str | None = None        # a plain sentence when the genres are not Rekordbox's
    others: list[str] = field(default_factory=list)  # playlists in the genre folder with no library folder

    def match(self, text: str | None) -> str | None:
        """The genre whose name is ``text``, ignoring case, spaces and punctuation."""
        k = V.norm_text(text or "")
        if not k:
            return None
        return next((g for g in self.names if V.norm_text(g) == k), None)

    def ending(self, text: str | None) -> list[str]:
        """The genres whose name, after its last " - ", is ``text`` (ruling N4c:
        "Tech House" fits "Dance - Tech House")."""
        k = V.norm_text(text or "")
        if not k:
            return []
        return [g for g in self.names if " - " in g and V.norm_text(g.rsplit(" - ", 1)[1]) == k]

    def to_dict(self) -> dict:
        return {"source": self.source, "names": self.names, "message": self.message, "others": self.others}


def top_folders(library: Path | None) -> list[str]:
    """The library's own top-level folders (not hidden, not the app's own)."""
    if library is None:
        return []
    try:
        return sorted((e.name for e in os.scandir(library)
                       if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")
                       and e.name not in STATE_DIRNAMES), key=str.casefold)
    except OSError:
        return []


def his_genres(facts, folder_name: str, library: Path | None) -> Genres:
    """His genres from Rekordbox's facts (``rbfacts.Facts`` or None)."""
    folders = top_folders(library)
    if facts is None:
        return Genres("folders", folders,
                      message="No Rekordbox library was found on this Mac, so your genres are your "
                              "library's own top-level folders.")
    want = folder_name.casefold().strip()
    parents = [p for p in facts.playlists.values() if p.folder and p.name.casefold().strip() == want]
    kids = sorted((p for p in facts.playlists.values() if not p.folder and p.parent in {x.id for x in parents}),
                  key=lambda p: (p.seq, p.name.casefold()))
    if not kids:
        why = (f'Rekordbox has no playlist folder named "{folder_name}"' if not parents
               else f'The "{folder_name}" folder in Rekordbox has no playlists in it')
        return Genres("folders", folders,
                      message=f"{why}, so your genres are your library's own top-level folders. "
                              f'To use your Rekordbox genres, make a playlist folder named "{folder_name}" '
                              "with one playlist per genre, then press Refresh on the Home page.")
    # N4a: a genre is a playlist whose name matches a top-level library folder; the
    # other playlists in that folder are never offered (choosing a genre can never
    # make a new top-level folder).
    have = {V.norm_text(f) for f in folders}
    names: list[str] = []
    ids: dict[str, str] = {}
    others: list[str] = []
    for p in kids:
        if not p.name or p.name in ids or p.name in others:
            continue
        if V.norm_text(p.name) in have:
            names.append(p.name)
            ids[p.name] = p.id
        else:
            others.append(p.name)
    if not names:
        return Genres("folders", folders, others=others,
                      message=f'None of the playlists in your "{folder_name}" folder in Rekordbox has a '
                              "folder of the same name in your library, so your genres are your library's "
                              "own top-level folders.")
    return Genres("rekordbox", names, ids, others=others)


def genre_folder(library: Path, genre: str) -> Path | None:
    """Where a genre's files go: the existing top-level folder of that name (ignoring
    case, spaces and punctuation). None when there is none: filing never makes a new
    top-level folder (N4a)."""
    k = V.norm_text(genre)
    for name in top_folders(library):
        if V.norm_text(name) == k:
            return library / name
    return None


# --- records -------------------------------------------------------------------------------------


def stem_artist(path: Path) -> str:
    """The artist part of an "Artist - Title" filename stem, else ""."""
    stem = V.clean_stem(path.stem)
    return stem.split(" - ", 1)[0].strip() if " - " in stem else ""


def file_info(path: Path, meta: dict | None) -> FileInfo:
    """A duplicate-rules record from the cache's tags and length (the way
    ``organise._file_info`` builds one without a lookup: tags, else the filename)."""
    meta = meta or {}
    tag_artist, tag_title = meta.get("artist") or None, meta.get("title") or None
    if tag_artist or tag_title:
        artist, title = tag_artist or "", tag_title or path.stem
    else:
        artist, title = stem_artist(path), V.title_from_stem(path.stem)
    return FileInfo(path=Path(path), artist=artist, title=title, bitrate=meta.get("bitrate_kbps") or 0,
                    size=meta.get("size") or 0, rating=0, length_s=meta.get("length_s"),
                    tag_title=tag_title, title_source="tags" if tag_title else "filename")


def song_key(fi: FileInfo):
    """The (artist, core title) bucket of the duplicate rules: two files in different
    buckets are always "different" (tested beside ``dedup_v2.pair_verdict``)."""
    k = dedup_key(dataclasses.replace(fi, mbid=None))
    return k[1:3] if k[0] == "vt" else None


def artist_key(artist: str | None) -> str | None:
    return V.split_artist(artist or "")[0]


@dataclass
class LibTrack:
    path: Path
    info: FileInfo
    meta: dict
    cloud: bool = False
    genre: str | None = None          # his genre for this file: its genre folder, else its genre playlist
    rb: dict | None = None             # Rekordbox's facts when Rekordbox knows the file

    def to_dict(self) -> dict:
        return {"path": str(self.path), "name": self.path.name, "artist": self.meta.get("artist"),
                "title": self.meta.get("title"), "length_s": self.meta.get("length_s"),
                "cloud": self.cloud, "genre": self.genre, "rekordbox": self.rb}


@dataclass
class LibraryIndex:
    library: Path
    tracks: list[LibTrack]
    signature: tuple
    facts_read_at: float | None
    genre_folder: str
    built_at: float = field(default_factory=time.time)
    by_key: dict[str, LibTrack] = field(default_factory=dict)
    buckets: dict[tuple, list[LibTrack]] = field(default_factory=dict)
    by_artist: dict[str, list[LibTrack]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for t in self.tracks:
            self.by_key[norm_key(t.path)] = t
            k = song_key(t.info)
            if k is not None:
                self.buckets.setdefault(k, []).append(t)
            a = artist_key(t.meta.get("artist") or t.info.artist)
            if a:
                self.by_artist.setdefault(a, []).append(t)

    def candidates(self, fi: FileInfo) -> list[LibTrack]:
        """The library files the duplicate rules could relate to ``fi``."""
        k = song_key(fi)
        return list(self.buckets.get(k, ())) if k is not None else []

    def artist_genre(self, artist: str | None, *, min_tracks: int = 2, share: float = 0.6):
        """(best genre, its tracks, the artist's library tracks, sure). ``sure`` when
        that genre holds at least ``min_tracks`` of them and ``share`` of all of them
        (rule 2 of N4); ``best`` is None when no track of the artist has a genre."""
        a = artist_key(artist)
        mine = self.by_artist.get(a, []) if a else []
        c = Counter(t.genre for t in mine if t.genre)
        if not c:
            return None, 0, len(mine), False
        g, n = sorted(c.items(), key=lambda kv: (-kv[1], kv[0].casefold()))[0]
        return g, n, len(mine), n >= min_tracks and n >= share * len(mine)

    def summary(self) -> dict:
        return {"library": str(self.library), "tracks": len(self.tracks),
                "cloud_only": sum(1 for t in self.tracks if t.cloud),
                "in_collection": sum(1 for t in self.tracks if t.rb), "built_at": self.built_at}


def library_signature(library: Path) -> tuple:
    """Cheap: the modified times of the library folder and its top-level folders
    (adding or removing a file in a genre folder changes that folder's time)."""
    sig = []
    try:
        sig.append(("", os.stat(library).st_mtime_ns))
        for e in sorted(os.scandir(library), key=lambda e: e.name):
            if e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
                sig.append((e.name, e.stat(follow_symlinks=False).st_mtime_ns))
    except OSError:
        return ()
    return tuple(sig)


def stale(index: LibraryIndex | None, library: Path | None, facts, genre_folder_name: str) -> bool:
    """True when the index must be built again: none yet, another library, other
    Rekordbox facts, another genre folder, or the library's folders changed."""
    if index is None or library is None:
        return True
    return (index.library != library or index.facts_read_at != (facts.read_at if facts else None)
            or index.genre_folder != genre_folder_name or index.signature != library_signature(library))


def library_files(library: Path, check: Callable[[], None] = lambda: None) -> list[Path]:
    """Every track file in the library (hidden folders and the set-aside folder skipped)."""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(library):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in STATE_DIRNAMES)
        for n in sorted(filenames):
            p = Path(dirpath) / n
            if is_track_file(p, library):
                out.append(p)
        check()
    return out


def build_index(library: Path, cache, facts, genres: Genres, *, genre_folder_name: str,
                progress: Callable[[int, int, str], None] = lambda *a: None,
                check: Callable[[], None] = lambda: None) -> LibraryIndex:
    """Read the library through the metadata cache and add Rekordbox's facts."""
    library = Path(library)
    sig = library_signature(library)
    progress(0, 0, "Listing your library")
    files = library_files(library, check)
    gp_of: dict[str, list[str]] = {}   # content id -> his genre playlists it sits in
    if facts is not None:
        for name, pid in genres.playlists.items():
            for cid in facts.entries.get(pid, []):
                gp_of.setdefault(cid, []).append(name)
    tracks: list[LibTrack] = []
    for i, p in enumerate(files):
        check()
        progress(i, len(files), f"Reading your library: {p.name}")
        meta = cache.get(p) or {}
        cloud = bool(meta.get("cloud"))
        info = file_info(p, None if cloud else meta)
        try:
            top = p.relative_to(library).parts
        except ValueError:
            top = ()
        genre = genres.match(top[0]) if len(top) > 1 else None
        rb = None
        if facts is not None:
            t = facts.find(p)
            if t is not None:
                rb = {"in_collection": True, "id": t.id, "cues": t.cues, "playlists": t.playlists,
                      "rating": t.rating, "plays": t.plays, "genre_playlists": sorted(set(gp_of.get(t.id, [])))}
                if genre is None and len(rb["genre_playlists"]) == 1:
                    genre = rb["genre_playlists"][0]
        tracks.append(LibTrack(p, info, meta, cloud, genre, rb))
    progress(len(files), len(files), "Library read")
    return LibraryIndex(library=library, tracks=tracks, signature=sig,
                        facts_read_at=facts.read_at if facts is not None else None,
                        genre_folder=genre_folder_name)
