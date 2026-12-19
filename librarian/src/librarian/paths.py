"""Small path helpers shared by the planner and engine."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

QUARANTINE_DIRNAME = "_quarantine"

# THE one list of track file types, shared by every scanner (and the web
# upload check). Lower-case, with the dot. .mp4 is here because DJ downloads are
# often AAC audio in an MP4 box; the video-only containers (.m4v, .mov, .mkv,
# .webm) are deliberately not, so music videos are never filed, ranked or
# quarantined as tracks.
AUDIO_EXTS = frozenset(
    {".mp3", ".wav", ".aiff", ".aif", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".mp4"}
)

# Folders the tool itself keeps inside a library; never scanned as tracks.
STATE_DIRNAMES = frozenset({QUARANTINE_DIRNAME})


def default_runs_dir(library_root: Path | None = None) -> Path:
    """Where undo journals + pre-apply backups live.

    Two invariants drive this: backups must live OUTSIDE the library (so they are
    never scanned, counted, or de-duplicated as library tracks), and every run
    must land in ONE place (so ``librarian runs``/``undo`` can find them all).

    Resolution order:
      1. ``$LIBRARIAN_RUNS_DIR`` if set (explicit override),
      2. a sibling of the library root — ``<root>/../.librarian-runs`` — when a
         root is known (for ``~/DJ/library`` this is ``~/DJ/.librarian-runs``,
         which is where the tool's runs already accumulate),
      3. the personal default ``~/DJ/.librarian-runs`` for the rootless
         ``undo``/``runs`` commands.
    """
    env = os.environ.get("LIBRARIAN_RUNS_DIR")
    if env:
        return Path(env).expanduser().absolute()
    if library_root is not None:
        return (Path(library_root).absolute().parent / ".librarian-runs")
    return (Path.home() / "DJ" / ".librarian-runs")


def db_runs_dir(library_root: Path) -> Path:
    """The runs folder of a run that updates Rekordbox's database (ruling W5):
    always the library's own ``<library>/../.librarian-runs``, with or without file
    moves. No override and no fallback to the home folder, so ``undo`` and
    ``runs`` for database runs always look in the same place."""
    return Path(library_root).absolute().parent / ".librarian-runs"

# Characters that can't (or shouldn't) appear in a path component.
_ILLEGAL = re.compile(r"[/\\:\x00-\x1f]")


def is_audio(path: Path) -> bool:
    """True when the extension is in the shared list (name rules not applied;
    scanners use :func:`is_track_file`)."""
    return path.suffix.lower() in AUDIO_EXTS


def is_track_file(
    path: Path, root: Path | None = None, *, extra_skip_dirs: frozenset[str] = frozenset()
) -> bool:
    """THE track-file test every scanner uses: is ``path`` a real track under ``root``?

    * the extension is in :data:`AUDIO_EXTS`;
    * the name does not start with ``.`` (this covers macOS ``._*`` AppleDouble
      sidecars, which carry an audio extension but hold no audio);
    * when ``root`` is given, ``path`` is below it and no folder between ``root``
      and the file is hidden (dot-prefixed, e.g. ``.librarian`` run backups) or
      a state folder (``_quarantine``, or a name in ``extra_skip_dirs``).

    Only the folders below ``root`` count, so a library that itself lives under a
    hidden folder is still scanned. Pure path logic: no file is opened.
    """
    if path.suffix.lower() not in AUDIO_EXTS or path.name.startswith("."):
        return False
    if root is None:
        return True
    try:
        folders = path.relative_to(root).parts[:-1]
    except ValueError:
        return False
    skip = STATE_DIRNAMES | extra_skip_dirs
    return not any(part.startswith(".") or part in skip for part in folders)


def audio_files(root: Path, *, extra_skip_dirs: frozenset[str] = frozenset()) -> list[Path]:
    """Every track file under ``root``, sorted (see :func:`is_track_file`): skips
    the quarantine dir, any ``extra_skip_dirs`` by name, any hidden folder such as
    ``.librarian`` (so the run backups and journals the tool stores there are
    never scanned, counted, or de-duplicated as library tracks) and macOS ``._*``
    AppleDouble sidecars."""
    return sorted(
        p
        for p in root.rglob("*")
        if is_track_file(p, root, extra_skip_dirs=extra_skip_dirs) and p.is_file()
    )


# Keep a margin under the common 255-byte per-component filesystem limit so a
# garbage/very-long tag can't make a move fail mid-apply.
_MAX_COMPONENT = 200


def sanitize_component(name: str) -> str:
    """Make ``name`` safe as a single path component (filename or folder)."""
    cleaned = _ILLEGAL.sub("-", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(". ")
    if len(cleaned) > _MAX_COMPONENT:
        cleaned = cleaned[:_MAX_COMPONENT].strip()
    return cleaned or "Unknown"


def norm_key(path: Path) -> str:
    """Case- and Unicode-normalised absolute path key. Must stay identical to
    ``engine._norm`` so a destination reserved by a planner is recognised as a
    collision by the engine's preflight (macOS stores NFD; tags are often NFC)."""
    return unicodedata.normalize("NFC", os.path.abspath(path)).casefold()


# Internal alias for the collision helpers below.
_norm = norm_key


def _samefile(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and a.samefile(b)
    except OSError:
        return False


def collision_free(dest: Path, reserved: set[str], ignore: Path | None = None) -> Path:
    """A destination free of any existing file *and* any already-chosen dest.

    ``reserved`` holds case-folded absolute paths already claimed in this plan.
    ``ignore`` is the file being moved — it may legitimately "occupy" the
    destination (a case-only rename of itself), so it doesn't count as a clash.
    Clashes get `` (2)``, `` (3)`` … appended before the extension.
    """

    def taken(p: Path) -> bool:
        if _norm(p) in reserved:
            return True
        if p.exists():
            return not (ignore is not None and _samefile(p, ignore))
        return False

    if not taken(dest):
        return dest
    stem, suffix = dest.stem, dest.suffix
    n = 2
    while True:
        candidate = dest.with_name(f"{stem} ({n}){suffix}")
        if not taken(candidate):
            return candidate
        n += 1


def quarantine_dest(library_root: Path, name: str, reserved: set[str]) -> Path:
    """A collision-free path for ``name`` inside the library's quarantine dir."""
    return collision_free(library_root / QUARANTINE_DIRNAME / name, reserved)


def short_folder(folder, *, library=None, holding=None, home=None) -> str:
    """A folder in short form for a sentence (G10: no whole paths inside sentences):
    "the set-aside folder", "the holding folder", "the top of your library",
    "House in your library", "~/Downloads", else the folder's own name."""
    folder = Path(folder)

    def rel(base) -> str | None:
        if base is None:
            return None
        a, b = norm_key(folder), norm_key(Path(base))
        if a == b:
            return "."
        if not a.startswith(b + os.sep):
            return None
        n = len(Path(a[len(b) + 1:]).parts)  # (the folder's own spelling, not the folded one)
        return str(Path(*Path(os.path.abspath(folder)).parts[-n:]))

    if library is not None and rel(Path(library) / QUARANTINE_DIRNAME) is not None:
        return "the set-aside folder"
    if rel(holding) is not None:
        return "the holding folder"
    r = rel(library)
    if r is not None:
        return "the top of your library" if r == "." else f"{r} in your library"
    r = rel(home if home is not None else Path.home())
    if r is not None:
        return "~" if r == "." else f"~/{r}"
    return folder.name or str(folder)
