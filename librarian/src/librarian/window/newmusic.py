"""New music, up to the preview (rulings N1 to N5, G10, G12, G13).

``scan_new_music`` looks where the settings say (N1), sorts every file into what
it is (N2), asks the duplicate rules whether the library already has each track
(N3), proposes a genre by the three rules (N4) and builds each destination the
way the inbox names a file (N5). The result is a ``Scan`` kept in memory; the
routes change a row's genre and tick, and ``preview`` lists where every ticked
track would go and what happens in Rekordbox. Nothing here moves, copies or
writes a file: filing (N6, N7) is ``filing.py``.
"""

from __future__ import annotations

import os
import re
import statistics
from collections import Counter
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from .. import versions as V
from ..dedup_v2 import DIFFERENT, REVIEW, SAME, SAME_MAX_S, FileInfo, pair_verdict, quality_score
from ..dedup_v2 import _facts as _rule_facts
from ..metadata import TrackMeta
from ..naming import target_stem
from ..paths import AUDIO_EXTS, collision_free, norm_key
from .libindex import Genres, LibraryIndex, file_info, genre_folder, song_key
from .clearing import BLOCK, CLEAR_BLOCK, TAKE, decide, fewer_behind, more_behind, not_as_shown
from .metacache import is_cloud_only
from .words import plain_reason

# --- what each file is (N2) ---------------------------------------------------------------------
TRACK_EXTS = frozenset({".mp3", ".m4a", ".wav", ".aif", ".aiff", ".flac"})
VIDEO_EXTS = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"})
MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS | frozenset({".wma", ".alac", ".caf", ".aifc", ".amr", ".mid", ".midi"})
ARCHIVE_EXTS = frozenset({".zip", ".rar", ".7z"})
MIN_TRACK_S = 90.0          # a track is at least this long ...
TAGGED_MIN_S = 45.0         # ... or this long with artist and title tags and no loop-like name (N2a)
SAMPLE_FOLDER_FILES = 5     # a folder of this many audio files or more ...
SAMPLE_FOLDER_TYPICAL_S = 60.0  # ... whose typical length is under this is a sample folder

NEW, POSSIBLE, HAVE, SAMPLES, NOT_FILED, CLOUD = "new", "possible", "have", "samples", "not_filed", "cloud"
GROUPS = [
    (NEW, "New tracks"),
    (POSSIBLE, "Possible duplicates"),
    (HAVE, "You already have these"),
    (SAMPLES, "Samples and loops"),
    (NOT_FILED, "Not filed automatically"),
    (CLOUD, "In iCloud, not on this Mac"),
]
TICKABLE = (NEW, POSSIBLE)
APPLY_LATER = "Build the preview, then file the ticked tracks from it."

_LOOP_WORDS = re.compile(r"(?<![^\W_])(loop|loops|kick|kicks|snare|snares|one[\s_-]?shots?)(?![^\W_])", re.I)
_TEMPO = re.compile(r"(?<!\d)(\d{2,3})\s?(?:bpm)?(?!\d)", re.I)
_TEMPO_BPM = re.compile(r"(?<!\d)\d{2,3}\s?bpm(?![a-z])", re.I)
_KEY = re.compile(r"(?<![A-Za-z0-9])(?:"
                  r"[A-G](?:[#♯♭b](?:m|min|minor|maj|major)?|(?:m|min|minor|maj|major))"
                  r"|[A-G][#♯♭b]?\s(?:major|minor|maj|min)"           # "C major", "E minor" (N2b)
                  r"|(?i:key)\s?[A-G][#♯♭b]?(?:\s?(?:m|min|minor|maj|major))?"  # "Key C", "Key C major"
                  r")(?![A-Za-z])")


def loop_like_name(stem: str) -> bool:
    """Named like a loop or a one-shot: "loop", "kick", "snare" or "one shot", or a
    tempo and a key together ("Keys_124_Fmin", "Pad 90bpm C#m")."""
    if _LOOP_WORDS.search(stem):
        return True
    tempo = _TEMPO_BPM.search(stem) or any(60 <= int(m.group(1)) <= 200 for m in _TEMPO.finditer(stem))
    return bool(tempo and _KEY.search(stem))


def not_filed_reason(ext: str) -> str:
    e = ext.lower()
    if e in VIDEO_EXTS:
        return f"A video file ({e}). Rekordbox may not play it as a track, so it is not filed."
    if e == ".opus":
        return "An Opus file. Rekordbox cannot play this format, so it is not filed."
    return f"A {e or 'no-extension'} file. Rekordbox may not play this format, so it is not filed."


# --- rows ----------------------------------------------------------------------------------------
@dataclass
class Row:
    id: str
    path: Path
    group: str
    where: str
    source: str                    # "folder" | "rekordbox"
    meta: dict = field(default_factory=dict)
    reason: str | None = None       # why it is in its group (G10 words)
    library_match: str | None = None
    another_version: str | None = None
    tag_genre: str | None = None
    genre: str | None = None
    genre_rule: str | None = None   # "tag" | "alias" | "artist" | "choose" | "you"
    genre_why: str | None = None
    guess: str | None = None
    ticked: bool = False
    dest: Path | None = None
    rb_known: bool = False
    better: str | None = None        # N3d: this copy beats the library copy
    clear: bool = False              # N8: ticked to be cleared into the holding folder
    clear_block: str | None = None   # N8: why it cannot be cleared from here (the Collection rule)
    clear_kind: str | None = None    # N8, L2: clearing.TAKE, PLAIN, FILE or BLOCK
    clear_line: str | None = None    # L5: what clearing it does in Rekordbox
    clear_warn: str | None = None    # L4: cues would stay behind: never ticked for him
    length_note: str | None = None   # N2c: the length is Rekordbox's
    info: FileInfo | None = field(default=None, repr=False)
    lib_copy: object = field(default=None, repr=False)  # the library's copy of the song (LibTrack), N4b

    @property
    def format(self) -> str:
        return self.path.suffix.lstrip(".").upper() or "?"

    def to_dict(self) -> dict:
        m = self.meta
        return {"id": self.id, "group": self.group, "path": str(self.path), "name": self.path.name,
                "artist": m.get("artist"), "title": m.get("title"), "length_s": m.get("length_s"),
                "format": self.format, "where": self.where, "source": self.source, "reason": self.reason,
                "library_match": self.library_match, "another_version": self.another_version,
                "tag_genre": self.tag_genre, "genre": self.genre, "genre_rule": self.genre_rule,
                "genre_why": self.genre_why, "guess": self.guess, "ticked": self.ticked,
                "tickable": self.group in TICKABLE, "dest": str(self.dest) if self.dest else None,
                "dest_name": self.dest.name if self.dest else None,
                "dest_folder": self.dest.parent.name if self.dest else None, "rb_known": self.rb_known,
                "better": self.better, "length_note": self.length_note, "clear": self.clear,
                "clearable": self.group == HAVE and not self.clear_block, "clear_block": self.clear_block,
                "clear_kind": self.clear_kind, "clear_line": self.clear_line, "clear_warn": self.clear_warn,
                "clear_all": self.group == HAVE and not self.clear_block and not self.clear_warn}


@dataclass
class Scan:
    id: str
    library: Path
    rows: list[Row]
    archives: list[str]
    genres: Genres
    looked_in: list[str]
    notes: list[str] = field(default_factory=list)
    finished: float = field(default_factory=time.time)
    elsewhere: dict[str, int] = field(default_factory=dict)  # N1a: Rekordbox tracks left alone, by folder

    def row(self, row_id: str) -> Row | None:
        return next((r for r in self.rows if r.id == row_id), None)

    def counts(self) -> dict:
        c = {g: 0 for g, _ in GROUPS}
        for r in self.rows:
            c[r.group] += 1
        c["archives"] = len(self.archives)
        c["ticked"] = sum(1 for r in self.rows if r.ticked)
        c["choose"] = sum(1 for r in self.rows if r.group == NEW and not r.genre)
        c["clear"] = sum(1 for r in self.rows if r.clear)
        c["clearable"] = sum(1 for r in self.rows if r.group == HAVE and not r.clear_block)
        c["clear_held"] = sum(1 for r in self.rows if r.group == HAVE and not r.clear_block and r.clear_warn)
        return c

    def to_dict(self) -> dict:
        groups = []
        for gid, title in GROUPS:
            rows = [r.to_dict() for r in self.rows if r.group == gid]
            groups.append({"id": gid, "title": title, "rows": rows})
        n = len(self.archives)
        return {"id": self.id, "library": str(self.library), "finished": self.finished, "groups": groups,
                "counts": self.counts(), "genres": self.genres.to_dict(), "looked_in": self.looked_in,
                "archives": {"count": n, "names": self.archives[:20],
                             "line": (f"{n} archive{'s' if n != 1 else ''} (.zip) left alone: open "
                                      f"{'them' if n != 1 else 'it'} in Finder if {'they hold' if n != 1 else 'it holds'} "
                                      "music, then scan again.") if n else ""},
                "notes": self.notes, "elsewhere": [{"folder": k, "count": v} for k, v in self.elsewhere.items()],
                "elsewhere_count": sum(self.elsewhere.values()),
                "apply": {"enabled": False, "message": APPLY_LATER}}


# --- where it looks (N1) ----------------------------------------------------------------------------
def _under(child: Path, parent: Path | None) -> bool:
    if parent is None:
        return False
    c, p = norm_key(child), norm_key(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def _hidden(path: Path) -> bool:
    return any(part.startswith(".") for part in Path(path).parts[1:])


def _drive(path: Path) -> str | None:
    """'/Volumes/<drive>' for a path on another drive, else None (this Mac's own disk)."""
    parts = Path(path).parts
    return os.path.join(*parts[:3]) if len(parts) > 2 and parts[1] == "Volumes" else None


def _pretty(folder: Path, home: Path) -> str:
    try:
        return "~/" + str(folder.relative_to(home)) if folder != home else "~"
    except ValueError:
        return str(folder)


@dataclass
class Found:
    path: Path
    where: str
    source: str            # "folder" | "rekordbox"
    top: Path | None       # the source folder it was found in (None for Rekordbox's)


def find_files(sources: list[Path], library: Path, holding: Path | None, facts, home: Path,
               check: Callable[[], None] = lambda: None) -> tuple[list[Found], list[str], list[str], dict]:
    """(files, folders looked in, notes, left alone by folder). Each source to a depth
    of one folder (its loose files and one level down), plus every Rekordbox track
    whose file sits in one of the source folders (N1a). Rekordbox tracks elsewhere on
    this Mac are only counted by folder, left alone; Rekordbox's own folder
    (~/Music/rekordbox) is never listed. Never inside the library, the holding folder
    or a hidden folder; symbolic links are not followed."""
    found: dict[str, Found] = {}
    looked, notes = [], []
    keep_out = [library, holding]
    for src in sources:
        src = Path(src)
        pretty = _pretty(src, home)
        if any(_under(src, k) for k in keep_out) or _hidden(src):
            notes.append(f"{pretty} is inside your library or holding folder, so it was not looked in.")
            continue
        if not src.is_dir():
            notes.append(f"{pretty} is not there, so it was not looked in.")
            continue
        looked.append(pretty)
        try:
            entries = sorted(os.scandir(src), key=lambda e: e.name.casefold())
        except OSError:
            notes.append(f"{pretty} could not be opened (the Mac may need to allow it).")
            continue
        for e in entries:  # loose files, and the files one folder down (never deeper)
            check()
            if e.name.startswith("."):
                continue
            p = Path(e.path)
            if e.is_file(follow_symlinks=False):
                found.setdefault(norm_key(p), Found(p, src.name, "folder", src))
            elif e.is_dir(follow_symlinks=False) and not any(_under(p, k) for k in keep_out):
                try:
                    sub = sorted(os.scandir(p), key=lambda x: x.name.casefold())
                except OSError:
                    continue
                for s_ in sub:
                    if not s_.name.startswith(".") and s_.is_file(follow_symlinks=False):
                        q = Path(s_.path)
                        found.setdefault(norm_key(q), Found(q, f"{src.name} › {e.name}", "folder", src))
    elsewhere: dict[str, int] = {}
    if facts is not None:
        lib_drive = _drive(library)
        rb_own = Path(home) / "Music" / "rekordbox"
        for t in sorted(facts.tracks.values(), key=lambda t: t.path):
            check()
            p = Path(t.path)
            if norm_key(p) in found or any(_under(p, k) for k in keep_out) or _hidden(p):
                continue
            d = _drive(p)
            if d is not None and d != lib_drive:
                continue  # another drive (a USB stick): not on this Mac, never touched
            if _under(p, rb_own):
                continue  # Rekordbox's own folder (its sampler kit): never listed
            try:
                os.lstat(p)  # never opened: it may be in iCloud only
            except OSError:
                continue
            if not any(_under(p, Path(src)) for src in sources):
                where = _pretty(p.parent, home)
                elsewhere[where] = elsewhere.get(where, 0) + 1
                continue
            found[norm_key(p)] = Found(p, f"Rekordbox, in {_pretty(p.parent, home)}", "rekordbox", None)
    return list(found.values()), looked, notes, dict(sorted(elsewhere.items(), key=lambda kv: kv[0].casefold()))


# --- the genre rules (N4) ---------------------------------------------------------------------------
def alias_for(tag: str | None, aliases: dict[str, str]) -> str | None:
    k = V.norm_text(tag or "")
    if not k:
        return None
    return next((g for t, g in aliases.items() if V.norm_text(t) == k), None)


_FEAT = re.compile(r"[\s(\[]*\b(?:feat|ft|featuring)\b\.?.*$", re.I | re.S)


def shown_artist(artist: str) -> str:
    """The artist the artist rule counted, as written: before any feat/ft (N4c)."""
    m = _FEAT.search(artist or "")
    return (artist[:m.start()] if m and m.start() > 0 else artist or "").strip()


def propose_genre(tag: str | None, artist: str | None, genres: Genres, aliases: dict[str, str],
                  index: LibraryIndex | None, library_copy: tuple[str, str] | None = None) -> dict:
    """The first rule that answers: (0) the genre of the library's copy of the song,
    any version (N4b); (1) the genre tag, matched to a genre name ignoring case, or
    to the part after " - " when exactly one genre ends that way (N4c), or a
    remembered alias; (2) the genre holding most of the artist's other library
    tracks (at least two and at least 60 per cent); (3) "you choose", with the best
    guess. A tag that fits several genres goes to "you choose"."""
    tag = (tag or "").strip() or None
    if library_copy and library_copy[0] in genres.names:
        g, name = library_copy
        return {"genre": g, "rule": "library", "why": f"Your copy of this song ({name}) is in {g}.", "guess": g}
    g = genres.match(tag)
    ends = [] if g else genres.ending(tag)
    if g or len(ends) == 1:
        g = g or ends[0]
        return {"genre": g, "rule": "tag", "why": f'Its genre tag says "{tag}".', "guess": g}
    a = alias_for(tag, aliases)
    if a and a in genres.names:
        return {"genre": a, "rule": "alias", "why": f'You file "{tag}" tags under {a}.', "guess": a}
    best = n = of = 0
    sure = False
    if index is not None and artist:
        best, n, of, sure = index.artist_genre(artist)
        if sure and best in genres.names and not ends:
            return {"genre": best, "rule": "artist",
                    "why": f"{n} of your {of} tracks by {shown_artist(artist)} are in {best}.", "guess": best}
    guess = None
    if ends:
        guess = best if best in ends else None
        said = f'Its genre tag "{tag}" fits several of your genres ({", ".join(ends)}).'
        return {"genre": None, "rule": "choose", "guess": guess,
                "why": said + (f" Best guess: {guess}." if guess else " Choose one.")}
    tk = V.norm_text(tag or "")
    if len(tk) >= 3:
        guess = next((x for x in genres.names if len(V.norm_text(x)) >= 3
                      and (V.norm_text(x) in tk or tk in V.norm_text(x))), None)
    if guess is None and best and best in genres.names:
        guess = best
    said = f'Its genre tag says "{tag}", which is not one of your genres.' if tag else "It has no genre tag."
    return {"genre": None, "rule": "choose", "why": said + (f" Best guess: {guess}." if guess else " Choose one."),
            "guess": guess}


# --- the scan ---------------------------------------------------------------------------------------
def _median_known(lengths: list) -> float | None:
    xs = [x for x in lengths if isinstance(x, (int, float)) and x > 0]
    return statistics.median(xs) if xs else None


def _has_letters(text) -> bool:
    return any(c.isalpha() for c in str(text or ""))


def _sample_reason(r: Row, in_sample_folder: bool) -> str | None:
    """Why a track-format file is a sample or a loop, or None (N2, N2a): a file
    Rekordbox has in the Collection never is; one with artist and title tags and no
    loop-like name is a track down to 45 seconds."""
    if r.rb_known:
        return None
    loop = loop_like_name(r.path.stem)
    tagged = _has_letters(r.meta.get("artist")) and bool(r.meta.get("title"))
    floor = TAGGED_MIN_S if tagged and not loop else MIN_TRACK_S
    if (r.meta.get("length_s") or 0) < floor:
        return f"Shorter than {floor:.0f} seconds: left alone."
    if in_sample_folder:
        return "In a folder of short sounds (a sample pack): left alone."
    if loop:
        return "Named like a loop or a one-shot: left alone."
    return None


def _better(a: FileInfo, b: FileInfo) -> str | None:
    """A plain line when ``a`` is plainly of higher quality than ``b`` (N3d), else None.
    An unknown bitrate (0) tells nothing."""
    if a.lossless != b.lossless:
        return "lossless against a compressed copy" if a.lossless and not a.video else None
    if a.video != b.video:
        return "audio only against a video file" if not a.video else None
    if a.bitrate and b.bitrate and a.bitrate > b.bitrate:
        return f"{a.bitrate} kbps against {b.bitrate} kbps"
    return None


_BRACKET = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")


_RAW_FORMS: dict[str, list[str]] = {}  # a signature word -> the words in a name it stands for ("dirty": "explicit")
for _raw, _sig in V._WORD_SYNONYMS.items():
    _RAW_FORMS.setdefault(_sig, []).append(_raw)
_VERSION_PHRASES = [frozenset(w for _k, w in V._tokens(t) if _k == "a") for t in V._VERSION_TOKENS]


def _difference(a: FileInfo, b: FileInfo) -> set[str]:
    """The words that set two names apart, as they are written in the names: a word the
    duplicate rules read as another ("explicit" as "dirty") is given back its own form."""
    sa, sb = _rule_facts(a).sig, _rule_facts(b).sig
    ca, cb = Counter(sa.words + sa.numbers), Counter(sb.words + sb.numbers)
    words = set((ca - cb).elements()) | set((cb - ca).elements())
    raw = {w for text in (a.title or "", a.path.stem, b.title or "", b.path.stem) for _k, w in V._tokens(text)}
    out = set()
    for w in words:
        forms = [f for f in _RAW_FORMS.get(w, []) if f in raw] if w not in raw else []
        out |= set(forms) or {w}
    return out


def _version_words_differ(a: FileInfo, b: FileInfo) -> bool:
    """N3b-1: one of the words that set the names apart is a known version word or phrase
    (``versions._VERSION_TOKENS``: intro, extended, radio edit, remix, dirty, clean ...)."""
    words = _difference(a, b)
    return any(phrase and phrase <= words for phrase in _VERSION_PHRASES)


def _differing_words(a: FileInfo, b: FileInfo) -> str:
    """The words that set two names apart (N3b), shown as the bracket that holds them
    when one does ("(UK Garage)"), else the words themselves."""
    words = _difference(a, b)
    for text in (a.title or "", a.path.stem, b.title or "", b.path.stem):
        for seg in _BRACKET.findall(text):
            toks = {V.norm_text(w) for w in re.findall(r"[^\W_]+", seg)} - {""}
            if toks and toks <= words:
                return f"({seg.strip()})"
    if not words:
        return "a word"
    quoted = [f'"{w}"' for w in sorted(words)]
    return quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " and " + quoted[-1]


def _length(fi) -> float | None:
    return fi.length_s if isinstance(fi.length_s, (int, float)) and fi.length_s > 0 else None


def scan_new_music(*, sources: list[Path], library: Path, holding: Path | None, home: Path, facts, cache,
                   index: LibraryIndex | None, genres: Genres, aliases: dict[str, str],
                   progress: Callable[[int, int, str], None] = lambda *a: None,
                   check: Callable[[], None] = lambda: None) -> Scan:
    files, looked, notes, elsewhere = find_files(sources, library, holding, facts, home, check)
    rows: list[Row] = []
    archives: list[str] = []
    metas: dict[str, dict] = {}
    # 1. read what can be read (tags and length, through the cache; never an iCloud file)
    media = [f for f in files if f.path.suffix.lower() in MEDIA_EXTS | ARCHIVE_EXTS]
    for i, f in enumerate(media):
        check()
        progress(i, len(media), f"Looking at {f.path.name}")
        ext = f.path.suffix.lower()
        try:
            cloud = is_cloud_only(f.path)
        except OSError:
            continue
        if ext in ARCHIVE_EXTS:
            archives.append(f.path.name)
            continue
        if cloud:
            metas[norm_key(f.path)] = {"cloud": True}
            continue
        if ext in TRACK_EXTS:
            metas[norm_key(f.path)] = cache.get(f.path) or {}
    # 2. sample folders: below a source folder, five or more audio files, typically short
    by_folder: dict[str, list] = {}
    for f in media:
        if f.top is not None and f.path.parent != f.top and f.path.suffix.lower() in AUDIO_EXTS:
            by_folder.setdefault(norm_key(f.path.parent), []).append(metas.get(norm_key(f.path), {}).get("length_s"))
    sample_folders = {k for k, lens in by_folder.items() if len(lens) >= SAMPLE_FOLDER_FILES
                      and (_median_known(lens) or 1e9) < SAMPLE_FOLDER_TYPICAL_S}
    # 3. what each file is: its format, and whether its length can be known
    n = 0
    tracks: list[Row] = []
    for f in sorted(media, key=lambda f: (f.where.casefold(), f.path.name.casefold())):
        ext = f.path.suffix.lower()
        if ext in ARCHIVE_EXTS:
            continue
        n += 1
        meta = dict(metas.get(norm_key(f.path), {}))
        known = facts.find(f.path) if facts is not None else None
        r = Row(id=f"r{n}", path=f.path, group=NEW, where=f.where, source=f.source, rb_known=known is not None,
                meta={k: meta.get(k) for k in ("artist", "title", "genre", "length_s", "bitrate_kbps")})
        rows.append(r)
        if meta.get("cloud"):
            r.group, r.reason = CLOUD, "In iCloud, not on this Mac. Download it in Finder, then scan again."
            continue
        if ext not in TRACK_EXTS:
            r.group, r.reason = NOT_FILED, not_filed_reason(ext)
            continue
        length = meta.get("length_s")
        if not isinstance(length, (int, float)) or length <= 0:
            if known is not None and known.length > 0:  # N2c: Rekordbox could read it
                meta["length_s"] = r.meta["length_s"] = float(known.length)
                r.length_note = "This app could not read its length; the length shown is Rekordbox's."
            else:
                r.group, r.reason = NOT_FILED, "Its length could not be read (the file may be damaged), so it is not filed."
                continue
        r.info = file_info(f.path, meta)
        r.tag_genre = meta.get("genre") or None
        r.lib_copy = norm_key(f.path.parent) in sample_folders  # (only for step 4; replaced there)
        tracks.append(r)
    # 4. do I have it already (N3), before the sample rules (N2a): compared with the
    #    library files of its bucket
    kept: list[Row] = []
    for i, r in enumerate(tracks):
        check()
        progress(i, len(tracks), f"Comparing {r.path.name} with your library")
        in_sample_folder, r.lib_copy = r.lib_copy, None
        cands = [lt for lt in (index.candidates(r.info) if index is not None else [])
                 if norm_key(lt.path) != norm_key(r.path)]
        same = review = None
        others = []
        for lt in sorted(cands, key=lambda t: str(t.path)):
            verdict, why = pair_verdict(r.info, lt.info)
            if verdict == SAME and same is None:
                same = (lt, why)
            elif verdict == REVIEW and review is None:
                review = (lt, why)
            elif verdict == DIFFERENT:
                others.append(lt)
        if same:
            r.group, r.library_match = HAVE, str(same[0].path)
            r.reason = f"You already have this exact version: {same[0].path.name}."
            better = _better(r.info, same[0].info)
            if better:
                r.better = (f"This copy is better than yours ({better}). Swapping in a better copy is not "
                            "built yet, so it is not filed.")
            continue
        why_sample = _sample_reason(r, in_sample_folder)
        if why_sample:
            r.group, r.reason = SAMPLES, why_sample
            continue
        kept.append(r)
        mine = _length(r.info)
        by_length = sorted(others, key=lambda t: (_length(t.info) is None or mine is None,
                                                  abs((_length(t.info) or 0) - (mine or 0)), str(t.path)))
        # N3b-1: a name that differs by a version word is another version, whatever the length
        twin = next((t for t in by_length if mine is not None and _length(t.info) is not None
                     and abs(_length(t.info) - mine) <= SAME_MAX_S and not _version_words_differ(r.info, t.info)),
                    None)
        if review:
            r.group, r.library_match, r.lib_copy = POSSIBLE, str(review[0].path), review[0]
            r.reason = (f"Maybe the same as {review[0].path.name} in your library: "
                        f"{_plain_review(review[1], mine, _length(review[0].info))}.")
        elif twin is not None:  # N3b: the same length, a name that differs by a word: his eye
            r.group, r.library_match, r.lib_copy = POSSIBLE, str(twin.path), twin
            r.reason = (f"Maybe the same as {twin.path.name} in your library: the same length, but the names "
                        f"differ by {_differing_words(r.info, twin.info)}. Tick it only if it is another version.")
        elif by_length:  # N3c: the version closest in length
            r.lib_copy = by_length[0]
            r.another_version = (f"You have another version of this song: {by_length[0].path.name}. "
                                 "This one is new and stays new.")
    tracks = kept
    # within this scan: the same recording waiting twice keeps the better copy
    buckets: dict[tuple, list[Row]] = {}
    for r in tracks:
        if r.group in (NEW, POSSIBLE):
            k = song_key(r.info)
            if k is not None:
                buckets.setdefault(k, []).append(r)
    for group in buckets.values():
        group.sort(key=lambda r: tuple(-int(x) for x in quality_score(r.info)) + (str(r.path),))
        for j, r in enumerate(group):
            for better in group[:j]:
                if better.group == NEW and pair_verdict(r.info, better.info)[0] == SAME:
                    r.group, r.library_match = POSSIBLE, str(better.path)
                    r.reason = (f"The same recording as {better.path.name}, also waiting here; that copy "
                                "is the better one.")
                    break
    # 5. a genre for every row that could be filed
    for r in tracks:
        if r.group in TICKABLE:
            lib = r.lib_copy
            copy = (lib.genre, lib.path.name) if lib is not None and lib.genre else None
            p = propose_genre(r.tag_genre, r.meta.get("artist") or r.info.artist, genres, aliases, index,
                              library_copy=copy)
            r.genre, r.genre_rule, r.genre_why, r.guess = p["genre"], p["rule"], p["why"], p["guess"]
            r.ticked = r.group == NEW and r.genre is not None
    # 6. the copies he already has: which Rekordbox entry stays on the kept file (N8, L2 to
    #    L5); the audio is compared only where L2 could apply (L7), as a counted step
    have = [r for r in rows if r.group == HAVE and r.library_match]
    decided = decide([(r.id, r.path, Path(r.library_match)) for r in have], facts,
                     getattr(cache, "identity", None), progress=progress, check=check)
    for r in have:
        d = decided[r.id]
        r.clear_kind, r.clear_line, r.clear_warn = d.kind, d.line, d.warn
        r.clear_block = d.line if d.kind == BLOCK else None
    scan = Scan(id=uuid4().hex[:10], library=Path(library), rows=rows, archives=sorted(archives, key=str.casefold),
                genres=genres, looked_in=looked, notes=notes, elsewhere=elsewhere)
    assign_destinations(scan, index)
    progress(len(tracks), len(tracks), "Done")
    return scan


def _plain_review(reason: str, mine: float | None = None, theirs: float | None = None) -> str:
    """The rules' reason in plain words: "this one is 7 seconds longer" (G10)."""
    return plain_reason(reason, first=("your library copy", theirs), second=("this one", mine))


# --- where it goes (N5) -----------------------------------------------------------------------------
_INNER_EXT = re.compile(r"\.(?:mp3|mp4|m4a|m4v|wav|wma|wmv|aac|aif|aiff|flac|mov|ogg|opus|webm|mkv|avi)$", re.I)


def dest_name(path: Path, meta: dict) -> str:
    """The name the inbox gives a file (``naming.target_stem``: "Artist - Title" from
    the tags when both are present, else the file's own cleaned name; version words
    kept), in NFC, with the extension in lower case. An artist tag with no letters
    counts as missing, and a media extension left inside the name ("...wmv.mp3") is
    dropped (N5a)."""
    path = Path(path)
    stem = path.stem
    while _INNER_EXT.search(stem):
        stem = _INNER_EXT.sub("", stem)
    artist = meta.get("artist") or None
    if artist is not None and not _has_letters(artist):
        artist = None
    tm = TrackMeta(path=path.with_name((stem or path.stem) + path.suffix), artist=artist,
                   title=meta.get("title") or None)
    name = _INNER_EXT.sub("", target_stem(tm)) or target_stem(tm)
    return unicodedata.normalize("NFC", name + path.suffix.lower())


def assign_destinations(scan: Scan, index: LibraryIndex | None) -> None:
    """``<library>/<Genre>/<name>`` for every row with a genre, in row order, never
    onto a library file (on disk or in the index) or another row of this scan, and
    only into a genre folder that exists (N4a)."""
    reserved: set[str] = set(index.by_key) if index is not None else set()
    for r in scan.rows:
        r.dest = None
        if r.group not in TICKABLE or not r.genre:
            continue
        folder = genre_folder(scan.library, r.genre)
        if folder is None:
            continue
        dest = collision_free(folder / dest_name(r.path, r.meta), reserved)
        reserved.add(norm_key(dest))
        r.dest = dest


# --- changing a row -------------------------------------------------------------------------------
class RowError(ValueError):
    """A plain refusal (G10) for a change to a row."""


def set_genre(scan: Scan, row_id: str, genre: str, *, remember: bool, aliases: dict[str, str],
              index: LibraryIndex | None) -> dict:
    """He picks ``genre`` for a row. Returns what changed and, when the row's genre tag
    is a value the app has not seen, an offer to remember it (``offer_alias``)."""
    r = scan.row(row_id)
    if r is None:
        raise RowError("That row is not in the last scan. Press Scan to look again.")
    if r.group not in TICKABLE:
        raise RowError("This file is left alone, so it has no genre to choose.")
    if genre not in scan.genres.names:
        raise RowError(f'"{genre}" is not one of your genres. Pick one from the list.')
    r.genre, r.genre_rule, r.genre_why = genre, "you", "You chose it."
    if r.group == NEW:
        r.ticked = True
    remembered, also = None, []
    tag = r.tag_genre
    unseen = bool(tag) and scan.genres.match(tag) is None and alias_for(tag, aliases) is None
    if remember and tag and scan.genres.match(tag) is None:
        for t in [t for t in aliases if V.norm_text(t) == V.norm_text(tag)]:
            del aliases[t]
        aliases[tag] = genre
        remembered = {"tag": tag, "genre": genre}
        for o in scan.rows:
            if o is not r and o.group in TICKABLE and not o.genre and V.norm_text(o.tag_genre or "") == V.norm_text(tag):
                o.genre, o.genre_rule, o.genre_why = genre, "alias", f'You file "{tag}" tags under {genre}.'
                o.ticked = o.group == NEW
                also.append(o.id)
    assign_destinations(scan, index)
    offer = {"tag": tag, "genre": genre} if unseen and not remember else None
    return {"row": r.to_dict(), "offer_alias": offer, "remembered": remembered, "also": also}


def set_tick(scan: Scan, row_id: str, ticked: bool) -> dict:
    r = scan.row(row_id)
    if r is None:
        raise RowError("That row is not in the last scan. Press Scan to look again.")
    if r.group not in TICKABLE:
        raise RowError("This file is left alone, so it cannot be ticked." if r.group != HAVE else
                       "You already have this exact version, so it is not filed again.")
    if ticked and not r.genre:
        raise RowError("Pick a genre for this track first; then it can be ticked.")
    r.ticked = bool(ticked)
    return {"row": r.to_dict(), "counts": scan.counts()}


def set_clear(scan: Scan, row_id: str, ticked: bool) -> dict:
    """N8: tick a copy he already has to clear it into the holding folder."""
    r = scan.row(row_id)
    if r is None:
        raise RowError("That row is not in the last scan. Press Scan to look again.")
    if r.group != HAVE:
        raise RowError("Only copies you already have in your library can be cleared.")
    if ticked and r.clear_block:
        raise RowError(r.clear_block)
    r.clear = bool(ticked)
    return {"row": r.to_dict(), "counts": scan.counts()}


def set_clear_all(scan: Scan, ticked: bool) -> dict:
    """N8: one control ticks (or un-ticks) the whole "You already have these" group;
    a copy the Collection rule keeps is left un-ticked, and so is a copy whose entry
    holds cues that would stay behind (L4: he may tick that one himself)."""
    changed = []
    for r in scan.rows:
        if r.group == HAVE and (not ticked or not (r.clear_block or r.clear_warn)) and r.clear != bool(ticked):
            r.clear = bool(ticked)
            changed.append(r.id)
    return {"changed": changed, "counts": scan.counts(), "scan": scan.to_dict()}


# --- the preview ------------------------------------------------------------------------------------
@dataclass
class PreviewItem:
    """One ticked track: what filing (N6) will be asked to do with it."""
    row_id: str
    src: Path
    dest: Path
    genre: str
    playlist_id: str | None      # his genre playlist in Rekordbox, when there is one
    rb_track_id: str | None      # Rekordbox's track at ``src``, when it knows the file
    rekordbox: str               # the one plain line about Rekordbox

    def to_dict(self) -> dict:
        return {"row_id": self.row_id, "src": str(self.src), "src_name": self.src.name, "dest": str(self.dest),
                "dest_name": self.dest.name, "dest_folder": self.dest.parent.name, "genre": self.genre,
                "rekordbox": self.rekordbox, "known": self.rb_track_id is not None}


def rekordbox_line(known: bool, genre: str, *, has_rekordbox: bool, playlist: bool) -> str:
    if not has_rekordbox:
        return "No Rekordbox library on this Mac: only the file is filed."
    if known:
        return "Already in your Collection: its entry will follow the file."
    if playlist:
        return f"New to Rekordbox: will be added and put in {genre}."
    return f"New to Rekordbox: will be added to your Collection (there is no {genre} playlist to put it in)."


def preview(scan: Scan, facts, index: LibraryIndex | None) -> tuple[list[PreviewItem], list[str]]:
    """Every ticked row: source, destination, genre and the Rekordbox line. Rows whose
    file has gone or is now in iCloud are left out, with a sentence each."""
    assign_destinations(scan, index)
    items, problems = [], []
    for r in scan.rows:
        if not r.ticked:
            continue
        try:
            st = os.lstat(r.path)
        except OSError:
            problems.append(f"{r.path.name} is no longer there, so it was left out. Press Scan to look again.")
            continue
        if is_cloud_only(r.path, st):
            problems.append(f"{r.path.name} is now in iCloud, not on this Mac, so it was left out.")
            continue
        if r.dest is None:
            problems.append(f"{r.path.name}: there is no {r.genre} folder in your library, so it was left out.")
            continue
        t = facts.find(r.path) if facts is not None else None
        pid = scan.genres.playlists.get(r.genre)
        items.append(PreviewItem(r.id, r.path, r.dest, r.genre, pid, t.id if t else None,
                                 rekordbox_line(t is not None, r.genre, has_rekordbox=facts is not None,
                                                playlist=pid is not None)))
    return items, problems



@dataclass
class ClearItem:
    """One ticked copy he already has: what clearing (N8) will be asked to do with it."""
    row_id: str
    src: Path
    keep: Path                   # his library copy
    size: int
    rb_track_id: str | None      # Rekordbox's entry at ``src``
    rb_keep_id: str | None       # Rekordbox's entry of his library copy
    rekordbox: str               # the Rekordbox line (L5)
    kind: str = "file"           # clearing.TAKE, PLAIN or FILE
    proof: dict | None = None    # TAKE: the proof of the same audio (W14.10)
    spare: bool = False          # TAKE: his library copy's own entry becomes the spare entry
    warn: str | None = None      # L4: cues that would stay behind (he ticked it himself)
    lacking: int = 0             # L4: how many

    def to_dict(self) -> dict:
        return {"row_id": self.row_id, "src": str(self.src), "src_name": self.src.name,
                "src_folder": self.src.parent.name, "keep": str(self.keep),
                "keep_name": self.keep.name, "keep_folder": self.keep.parent.name, "size": self.size,
                "rekordbox": self.rekordbox, "known": self.rb_track_id is not None, "kind": self.kind,
                "takes": self.kind == TAKE, "warn": self.warn, "lacking": self.lacking}


def _changed(was: str, d, keep: Path, at: str) -> str:
    """Why a copy is left out because its decision is no longer the one shown (L7)."""
    done = "it was left out" if at == "preview" else "it was not cleared"
    if d.kind == BLOCK:
        return (d.line if at == "preview" else
                "Rekordbox knows this copy and not your library copy, so it was not cleared. Add your library copy "
                "to Rekordbox first.")
    if was == TAKE:
        why = d.why_not or "Rekordbox changed since"
        return (f"Its Rekordbox entry can no longer take your library copy ({keep.name}): {why}, so {done}. "
                "Scan again.")
    return f"Rekordbox or the files changed since the preview, so {done}. Build the preview again."


def clear_items(pairs, facts, identity=None, *, expect: dict | None = None, lacking: dict | None = None,
                promised: dict | None = None, at: str = "preview",
                progress=lambda *a: None) -> tuple[list[ClearItem], list[tuple[Path, str]]]:
    """``(row id, copy, library copy)`` ticked to be cleared -> what clearing does with each
    (``clearing.decide`` on the ticked set: L2 to L4), and ``(copy, why)`` for the ones left
    out: the Collection rule, and a copy whose decision is not the one ``expect`` (row id ->
    kind) says. At the preview only a copy that was to take its library copy is held to
    it (L7: a pair that no longer matches is left out); at apply every change is (L4a:
    nothing may change after the preview). ``promised`` (row id -> the preview's item) holds
    each copy to its whole preview line: its branch, the number of cues that would stay
    behind (more or fewer) and its warning (``clearing.not_as_shown``); ``lacking`` (row id
    -> the preview's count) holds the count alone. The rest are decided again without the
    ones left out, so nothing else changes."""
    expect, lacking, pairs, left = dict(expect or {}), dict(lacking or {}), list(pairs), []
    promised = dict(promised or {})
    for rid, shown in promised.items():
        expect.setdefault(rid, shown.kind)
    while True:
        decided = decide(pairs, facts, identity, progress=progress)
        off = []
        for rid, src, keep in pairs:
            d = decided[rid]
            if rid in expect and d.kind != expect[rid] and (at == "apply" or expect[rid] == TAKE):
                off.append((rid, src, _changed(expect[rid], d, keep, at)))
            elif at == "apply" and rid in promised:
                why = not_as_shown(d, promised[rid])
                if why:
                    off.append((rid, src, why))
            elif at == "apply" and rid in lacking and d.lacking != lacking[rid]:
                off.append((rid, src, more_behind(d.lacking) if d.lacking > lacking[rid]
                            else fewer_behind(d.lacking, lacking[rid])))
        if not off:
            break
        left += [(src, why) for _rid, src, why in off]
        gone = {rid for rid, _src, _why in off}
        pairs = [p for p in pairs if p[0] not in gone]
    items = []
    for rid, src, keep in pairs:
        d = decided[rid]
        if d.kind == BLOCK:
            left.append((src, _changed(BLOCK, d, keep, at)))
            continue
        t = facts.find(src) if facts is not None else None
        k = facts.find(keep) if facts is not None else None
        items.append(ClearItem(rid, src, keep, os.stat(src).st_size, t.id if t else None, k.id if k else None,
                               d.line, kind=d.kind, proof=d.proof, spare=d.spare, warn=d.warn,
                               lacking=d.lacking))
    return items, left


def clear_preview(scan: Scan, facts, identity=None) -> tuple[list[ClearItem], list[str]]:
    """Every copy ticked to be cleared, with his library copy and the Rekordbox line. A
    file that has gone, or is now in iCloud, is left out with a sentence. The decisions are
    made again for the copies ticked (which copy takes a library copy depends on them),
    and the audio is checked again through the cache (a file that changed is read again)."""
    pairs, problems = [], []
    for r in scan.rows:
        if not (r.clear and r.group == HAVE and r.library_match):
            continue
        keep = Path(r.library_match)
        bad = None
        for x in (r.path, keep):
            try:
                st = os.lstat(x)
            except OSError:
                bad = f"{x.name} is no longer there, so {r.path.name} was left out. Press Scan to look again."
                break
            if is_cloud_only(x, st):
                bad = f"{x.name} is now in iCloud, not on this Mac, so {r.path.name} was left out."
                break
        if bad:
            problems.append(bad)
            continue
        pairs.append((r.id, r.path, keep))
    items, left = clear_items(pairs, facts, identity, expect={r.id: r.clear_kind for r in scan.rows if r.clear})
    return items, problems + [f"{src.name}: {why}" for src, why in left]
