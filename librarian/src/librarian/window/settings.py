"""The window's one settings file (ruling G2).

``<home>/Library/Application Support/Librarian/config.json`` holds the library
folder, the folders new music lands in, the holding folder and the port. On the
first start it is written with detected defaults: the library folder is the
folder most Rekordbox tracks live under (from a snapshot); with no Rekordbox
library it stays unset and the folder picker asks. Nothing here defaults to
the old personal DJ folder in the home folder.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

SUPPORT_PARTS = ("Library", "Application Support", "Librarian")
SETTINGS_NAME = "config.json"
DEFAULT_PORT = 8791
DEFAULT_GENRE_FOLDER = "DJ Library"  # the Rekordbox playlist folder that holds his genres (N4)
FORBIDDEN_PORTS = frozenset({8765})  # the old `serve` port: never the window's
VERSION = 1


def support_dir(home: Path) -> Path:
    """The app's own folder under the home folder (settings, metadata cache)."""
    return Path(home).joinpath(*SUPPORT_PARTS)


def settings_path(home: Path) -> Path:
    return support_dir(home) / SETTINGS_NAME


@dataclass
class Settings:
    library: Path | None
    sources: list[Path]
    holding: Path
    port: int = DEFAULT_PORT
    # The Rekordbox playlist folder whose playlists are his genres (N4).
    genre_folder: str = DEFAULT_GENRE_FOLDER
    # Remembered genre tags: a tag value as he saw it -> one of his genres (N4).
    aliases: dict[str, str] = field(default_factory=dict)
    path: Path | None = field(default=None, compare=False)
    # A plain sentence when the file on disk could not be used as it is.
    problem: str | None = field(default=None, compare=False)

    def to_dict(self) -> dict:
        return {
            "version": VERSION,
            "library": str(self.library) if self.library else None,
            "sources": [str(s) for s in self.sources],
            "holding": str(self.holding),
            "port": self.port,
            "genre_folder": self.genre_folder,
            "aliases": dict(sorted(self.aliases.items(), key=lambda kv: kv[0].casefold())),
        }


def defaults(home: Path, library: Path | None = None) -> Settings:
    home = Path(home)
    return Settings(library=library, sources=[home / "Downloads"],
                    holding=home / "Music" / "Librarian holding", port=DEFAULT_PORT)


def _port(value) -> tuple[int, str | None]:
    if isinstance(value, int) and not isinstance(value, bool) and 1024 <= value <= 65535 \
            and value not in FORBIDDEN_PORTS:
        return value, None
    return DEFAULT_PORT, (f"The port in your settings ({value!r}) cannot be used, so the app "
                          f"uses {DEFAULT_PORT}.")


def _from_dict(home: Path, data: dict) -> Settings:
    base = defaults(home)
    lib = data.get("library")
    sources = data.get("sources")
    holding = data.get("holding")
    port, problem = _port(data.get("port", DEFAULT_PORT))
    folder = data.get("genre_folder")
    aliases = data.get("aliases")
    return Settings(
        library=Path(lib).expanduser() if isinstance(lib, str) and lib else None,
        sources=[Path(s).expanduser() for s in sources if isinstance(s, str) and s]
        if isinstance(sources, list) else base.sources,
        holding=Path(holding).expanduser() if isinstance(holding, str) and holding else base.holding,
        port=port,
        genre_folder=folder.strip() if isinstance(folder, str) and folder.strip() else DEFAULT_GENRE_FOLDER,
        aliases={k: v for k, v in aliases.items() if isinstance(k, str) and isinstance(v, str) and k and v}
        if isinstance(aliases, dict) else {},
        problem=problem,
    )


def load(home: Path) -> Settings | None:
    """The saved settings, or None when there is no settings file yet. A file that
    cannot be read gives the defaults with ``problem`` set; the file is left alone."""
    path = settings_path(home)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a settings object")
    except (OSError, ValueError) as exc:
        s = defaults(home)
        s.path = path
        why = "the app is not allowed to open it" if isinstance(exc, PermissionError) else \
            "it could not be opened" if isinstance(exc, OSError) else "its contents are damaged"
        s.problem = (f"Your settings file could not be read ({why}), so the app is "
                     "using its defaults and has not changed the file. Choose your library folder again "
                     "to save new settings.")
        return s
    s = _from_dict(home, data)
    s.path = path
    return s


def save(settings: Settings, home: Path | None = None) -> Path:
    """Write the settings atomically (temp file, then rename)."""
    path = settings.path or settings_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(settings.to_dict(), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    settings.path = path
    settings.problem = None
    return path


STEP_UP_SHARE = 0.3  # the folders beside a genre must hold this share of the tracks above it


def _too_broad(folder: str, home: Path | None) -> bool:
    """Where everything lives, not a library: "/", /Volumes, a drive's own root
    (/Volumes/<drive>), /Users, /System/Volumes/Data and the home folder itself."""
    p = Path(folder)
    if folder in {"/", "/Volumes", "/Users", "/System", "/System/Volumes", "/System/Volumes/Data"}:
        return True
    if str(p.parent) in ("/Volumes", "/System/Volumes/Data/Volumes"):
        return True  # a drive's root
    return home is not None and folder == str(Path(home))


def detect_library(track_paths: Iterable[str], home: Path | None = None) -> Path | None:
    """The folder most Rekordbox tracks live under: the deepest folder that holds
    more than half of them. Never "/", "/Volumes", a drive's root, "/Users" or the
    home folder itself (those are where everything lives, not a library).

    When that folder is one genre that happens to hold most tracks (its tracks sit
    in it, not in folders of their own) and the folders beside it hold a large share
    (``STEP_UP_SHARE``) of the tracks of the folder above, the folder above is the
    library. A few stragglers beside a folder never move it up."""
    counts: Counter[str] = Counter()
    children: dict[str, set[str]] = {}  # folder -> its subfolders that hold tracks
    total = 0
    for p in track_paths:
        if not p:
            continue
        total += 1
        parents = list(Path(p).parents)
        for i, parent in enumerate(parents):
            counts[str(parent)] += 1
            if i:
                children.setdefault(str(parent), set()).add(str(parents[i - 1]))
    if not total:
        return None
    best: str | None = None
    for folder, n in counts.items():
        if n * 2 <= total or _too_broad(folder, home):
            continue
        if best is None or len(Path(folder).parts) > len(Path(best).parts):
            best = folder
    if best is None:
        return None
    up = str(Path(best).parent)
    beside = counts[up] - counts[best]  # tracks of the folder above that are not in ``best``
    if len(children.get(best, ())) < 2 and up != best and not _too_broad(up, home) \
            and len(children.get(up, ())) >= 2 and beside >= STEP_UP_SHARE * counts[up]:
        best = up
    return Path(best)


def load_or_create(home: Path, detect: Callable[[], Path | None] | None = None) -> tuple[Settings, bool]:
    """The settings, creating the file with detected defaults on the first start.
    Returns ``(settings, created)``."""
    found = load(home)
    if found is not None:
        return found, False
    library = None
    if detect is not None:
        try:
            library = detect()
        except Exception:  # detection is a convenience: the folder picker asks instead
            library = None
    s = defaults(home, library)
    save(s, home)
    return s, True
