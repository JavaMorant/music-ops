"""The plan model: an Action is one reversible file operation, a Plan is a list
of them. Everything the engine executes is described here first, in full, before
a single byte moves on disk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Action kinds. MOVE and QUARANTINE are mechanically a *move* (no copy, no
# re-encode, no delete); the kind only records intent for the review table and the
# report. COPY_IN (window ruling N6) is the one action that crosses volumes: a file
# from outside the library is copied in, flushed, checked by SHA-256, and only then
# is the original moved into ``<holding>/<run id>/`` (never deleted). HOLD (window
# ruling N8) moves a file from outside the library that he already has in it into the
# holding folder: a plain move on one drive, the same kind filing uses for originals.
MOVE = "move"            # rename / relocate a track within the library
QUARANTINE = "quarantine"  # set a duplicate or reject aside (never deleted)
COPY_IN = "copy_in"      # file new music: copy in, check, then the original to holding
HOLD = "hold"            # clear a copy he already has: into the holding folder (never deleted)

ACTION_KINDS = (MOVE, QUARANTINE, COPY_IN, HOLD)
# What a proof of "the same audio at the same place" holds for each file (window ruling
# L7, writer ruling W14.10): its size and modified time on disk when it was worked out,
# where the audio data starts, its length and its SHA-256.
PROOF_FIELDS = ("size", "mtime_ns", "audio_start", "audio_length", "sha256")
PROOF_FILES = ("src", "library_copy")


@dataclass(frozen=True)
class Action:
    """One file operation: move ``src`` to ``dest`` because of ``reason``.

    Paths are absolute. ``src`` and ``dest`` must differ. The engine guarantees
    this never overwrites an existing file, so an Action never destroys data.
    ``holding`` (COPY_IN and HOLD only, and required there) is the holding folder: a
    copy-in's original goes into ``<holding>/<run id>/`` once its copy is proved; a
    HOLD's ``dest`` lies inside it.

    ``library_copy`` and ``proof`` (HOLD only, both or neither; window ruling L2, writer
    ruling W14.10): the cleared copy's Rekordbox entry takes this library copy (edit 10)
    instead of following the file into the holding folder. ``proof`` is
    ``{"src": {...}, "library_copy": {...}}``, each with ``PROOF_FIELDS``.
    """

    kind: str
    src: Path
    dest: Path
    reason: str
    holding: Path | None = None
    library_copy: Path | None = None
    proof: dict | None = field(default=None, hash=False)

    def __post_init__(self) -> None:
        if self.kind not in ACTION_KINDS:
            raise ValueError(f"unknown action kind: {self.kind!r}")
        if self.src == self.dest:
            raise ValueError(f"action src and dest are identical: {self.src}")
        if (self.kind in (COPY_IN, HOLD)) != (self.holding is not None):
            raise ValueError("a copy-in or hold action, and only those, names a holding folder")
        if (self.library_copy is not None or self.proof is not None) and (
                self.kind != HOLD or self.library_copy is None or not isinstance(self.proof, dict)):
            raise ValueError("only a hold names a library copy, and then with the proof of the same audio")

    def to_dict(self) -> dict:
        d = {
            "kind": self.kind,
            "src": str(self.src),
            "dest": str(self.dest),
            "reason": self.reason,
        }
        if self.holding is not None:
            d["holding"] = str(self.holding)
        if self.library_copy is not None:
            d["library_copy"] = str(self.library_copy)
            d["proof"] = {k: dict(v) if isinstance(v, dict) else v for k, v in self.proof.items()}
        return d

    @classmethod
    def from_dict(cls, data: dict) -> Action:
        return cls(
            kind=data["kind"],
            src=Path(data["src"]),
            dest=Path(data["dest"]),
            reason=data["reason"],
            holding=Path(data["holding"]) if data.get("holding") else None,
            library_copy=Path(data["library_copy"]) if data.get("library_copy") else None,
            proof=data.get("proof"),
        )


@dataclass(frozen=True)
class RekordboxAddition:
    """A brand-new track to ADD to the rekordbox COLLECTION (and, optionally, a
    "New This Week" playlist) — what the inbox pipeline imports.

    ``location`` is the track's FINAL filed path (the matching ``Action.dest``),
    because additions are written *after* every move completes. Any metadata
    field may be None; we never guess — in particular ``tonality`` is written
    only when the source file was actually tagged with a key.
    """

    location: Path
    name: str
    artist: str | None = None
    genre: str | None = None
    total_time: int | None = None    # seconds
    average_bpm: str | None = None
    tonality: str | None = None      # musical key — only if present, never guessed
    bitrate_kbps: int | None = None
    kind: str | None = None          # e.g. "MP3 File"

    def to_dict(self) -> dict:
        return {
            "location": str(self.location),
            "name": self.name,
            "artist": self.artist,
            "genre": self.genre,
            "total_time": self.total_time,
            "average_bpm": self.average_bpm,
            "tonality": self.tonality,
            "bitrate_kbps": self.bitrate_kbps,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, d: dict) -> RekordboxAddition:
        return cls(
            location=Path(d["location"]),
            name=d["name"],
            artist=d.get("artist"),
            genre=d.get("genre"),
            total_time=d.get("total_time"),
            average_bpm=d.get("average_bpm"),
            tonality=d.get("tonality"),
            bitrate_kbps=d.get("bitrate_kbps"),
            kind=d.get("kind"),
        )


# Tag fields the librarian is willing to WRITE. Deliberately small: identity
# fields only. Musical key and BPM are never written here — they're trusted from
# rekordbox/tags and never guessed, so they can't be clobbered by a tag repair.
WRITABLE_TAGS = ("artist", "title", "genre")


@dataclass
class TagEdit:
    """A reversible change to a file's metadata tags (the file is *not* moved).

    ``fields`` maps a writable tag name to the NEW value to set. The OLD values
    are read straight off the file and journaled at apply time — not stored here —
    so undo restores exactly what was there, even if the plan was hand-edited.
    """

    path: Path
    fields: dict[str, str]
    reason: str = ""

    def __post_init__(self) -> None:
        bad = [k for k in self.fields if k not in WRITABLE_TAGS]
        if bad:
            raise ValueError(f"not writable tag field(s): {bad} (allowed: {', '.join(WRITABLE_TAGS)})")

    def to_dict(self) -> dict:
        return {"path": str(self.path), "fields": dict(self.fields), "reason": self.reason}

    @classmethod
    def from_dict(cls, d: dict) -> TagEdit:
        return cls(path=Path(d["path"]), fields=dict(d["fields"]), reason=d.get("reason", ""))


@dataclass
class Plan:
    """A reviewable set of actions over one library root.

    ``rekordbox_xml``, when set, is an exported rekordbox collection whose track
    Locations must be rewritten to follow the moves so playlists, hot cues and
    memory cues survive.

    ``location_redirects`` is where rekordbox should be pointed for each old
    path — usually a file's new path, but for a quarantined *duplicate* it's the
    kept copy's location (so cues land on the track that stays in the library,
    not on the reject). When None, the engine derives a redirect straight from
    each action's src -> dest.

    ``rekordbox_additions`` are new tracks to add to the collection (the inbox
    case); ``rekordbox_playlist`` is the playlist node they join. Both None for
    cleanup/plan, which only move existing files.
    """

    library_root: Path
    actions: list[Action]
    rekordbox_xml: Path | None = None
    location_redirects: dict[Path, Path] | None = None
    rekordbox_additions: list[RekordboxAddition] | None = None
    rekordbox_playlist: str | None = None
    # In-place tag repairs (artist/title/genre). None for move-only plans.
    tag_edits: list[TagEdit] | None = None
    # Rekordbox's own database (rulings W9, W14). When ``rekordbox_db`` is set the
    # run updates master.db through ``rb_db``: every file an action moves takes all
    # of its rows with it (relinks are derived from the actions, quarantine moves
    # included, never listed here), and ``rb_edits`` holds the explicit edits as
    # ``rb_edits.edit_to_dict`` records: genre, playlist_add, playlist_create,
    # track_add, and edits 6 to 9 (repoint, merge_stats, mytag_move, history_move). They
    # are applied after the relinks, in order. Edit 10 is never listed: a HOLD that names
    # its ``library_copy`` makes it, in place of that file's relink, before the relinks.
    rekordbox_db: bool = False
    rb_edits: list[dict] | None = None

    def to_dict(self) -> dict:
        return {
            "library_root": str(self.library_root),
            "rekordbox_xml": str(self.rekordbox_xml) if self.rekordbox_xml else None,
            "tag_edits": [t.to_dict() for t in self.tag_edits] if self.tag_edits else None,
            "location_redirects": (
                {str(k): str(v) for k, v in self.location_redirects.items()}
                if self.location_redirects
                else None
            ),
            "rekordbox_additions": (
                [a.to_dict() for a in self.rekordbox_additions]
                if self.rekordbox_additions
                else None
            ),
            "rekordbox_playlist": self.rekordbox_playlist,
            "rekordbox_db": self.rekordbox_db,
            "rb_edits": [dict(e) for e in self.rb_edits] if self.rb_edits else None,
            "actions": [a.to_dict() for a in self.actions],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Plan:
        redirects = data.get("location_redirects")
        additions = data.get("rekordbox_additions")
        tag_edits = data.get("tag_edits")
        return cls(
            library_root=Path(data["library_root"]),
            actions=[Action.from_dict(a) for a in data["actions"]],
            rekordbox_xml=Path(data["rekordbox_xml"]) if data.get("rekordbox_xml") else None,
            location_redirects=(
                {Path(k): Path(v) for k, v in redirects.items()} if redirects else None
            ),
            rekordbox_additions=(
                [RekordboxAddition.from_dict(a) for a in additions] if additions else None
            ),
            rekordbox_playlist=data.get("rekordbox_playlist"),
            tag_edits=[TagEdit.from_dict(t) for t in tag_edits] if tag_edits else None,
            rekordbox_db=bool(data.get("rekordbox_db", False)),
            rb_edits=[dict(e) for e in data["rb_edits"]] if data.get("rb_edits") else None,
        )
