"""A minimal, real planner — enough to drive the engine end-to-end on the
library, deliberately conservative.

It does two safe things, each producing reviewable old -> new actions:

  * **Normalise filenames** — strip download-site junk like ``_spotdown.org`` and
    collapse whitespace, so names are clean and consistent.
  * **Quarantine provable copies** — a file whose name ends in a `` (1)``,
    `` (2)`` … copy marker is set aside in ``_quarantine/`` (never deleted)
    only when its original (the same name without the marker, same extension)
    sits in the same folder with the identical byte size. A marker file with no
    such original is left alone: it may be the only copy, or a different edit
    that merely carries a download counter.

The planner is stat-only: it reads no tags and no audio.

Heavier organisation — tag-driven ``Artist - Title`` renaming, BPM/key analysis,
audio-fingerprint dedupe, genre foldering — belongs to the later ``cleanup``
slice. The engine is the same; only the plan gets richer.
"""

from __future__ import annotations

import re
from pathlib import Path

from .model import MOVE, QUARANTINE, Action, Plan
from .paths import audio_files, collision_free, norm_key, quarantine_dest

_JUNK_SUBSTRINGS = ("_spotdown.org",)
# A trailing copy marker like " (1)" just before the extension.
_DUP_MARKER = re.compile(r"\s\(\d+\)$")


def normalize_stem(stem: str) -> str:
    """Clean a filename stem: drop junk substrings, collapse whitespace."""
    cleaned = stem
    for junk in _JUNK_SUBSTRINGS:
        cleaned = cleaned.replace(junk, "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _identical_size_original(path: Path) -> Path | None:
    """The original of a " (N)" file: same folder, same stem without the marker,
    same extension, identical byte size. ``None`` if there is no such file."""
    original = path.with_name(_DUP_MARKER.sub("", path.stem) + path.suffix)
    try:
        if original.is_file() and original.stat().st_size == path.stat().st_size:
            return original
    except OSError:
        pass
    return None


def build_plan(library_root: Path, rekordbox_xml: Path | None = None) -> Plan:
    """Produce a reviewable Plan for ``library_root`` (no filesystem changes)."""
    root = library_root.absolute()
    actions: list[Action] = []
    reserved: set[str] = set()

    # Sorted for a deterministic, reviewable plan. The shared scanner never
    # yields quarantined files, hidden folders or "._" AppleDouble sidecars.
    for path in audio_files(root):
        stem = path.stem
        if _DUP_MARKER.search(stem):
            original = _identical_size_original(path)
            if original is not None:
                # Provable copy -> quarantine (the original stays untouched).
                dest = quarantine_dest(root, path.name, reserved)
                reserved.add(norm_key(dest))
                actions.append(
                    Action(
                        QUARANTINE, path, dest,
                        reason=f"copy of {original.name} (copy marker, identical size)",
                    )
                )
            # No original of identical size: no action at all for this file.
            continue

        # Otherwise, normalise the name if it isn't already clean.
        new_stem = normalize_stem(stem)
        if new_stem and new_stem != stem:
            dest = collision_free(path.with_name(new_stem + path.suffix), reserved, ignore=path)
            reserved.add(norm_key(dest))
            actions.append(
                Action(MOVE, path, dest, reason="normalise filename (strip download junk)")
            )

    return Plan(library_root=root, actions=actions, rekordbox_xml=rekordbox_xml)
