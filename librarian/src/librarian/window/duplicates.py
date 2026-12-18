"""Duplicates, up to the preview (rulings D1 to D3, G10, G12, G13).

``scan_duplicates`` runs the duplicate rules (``dedup_v2.plan_groups``) over the
library index, each file carrying its Rekordbox facts so the copy that stays is
chosen by D2. The result is a ``DupScan`` kept in memory with the time of the
scan, in three groups:

* true copies: per group the copy that stays and the copies to set aside,
  pre-ticked;
* "check these": doubtful pairs with the rules' plain reason, un-ticked;
* "two Rekordbox entries, one file": files that two or more Rekordbox tracks
  point at (paths compared the way the facts service compares them), for his
  information only.

The routes un-tick and tick copies, choose another copy to stay (refused when a
copy the Collection knows would be set aside in favour of one it does not know),
tick one of a doubtful pair, and build the preview: every file to set aside, the
copy that stays and one line about Rekordbox. Nothing here moves or writes a file:
setting aside (D4) is ``setaside.py``.
"""

from __future__ import annotations

import dataclasses
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from ..dedup_v2 import FileInfo, plan_groups
from .clearing import cues_behind, staying_entry
from .metacache import is_cloud_only
from .rbfacts import cues_lacking
from .rbfacts import key as rb_key

APPLY_LATER = "Build the preview, then set the ticked copies aside from it."
LINE_BOTH = "Its playlist places, plays, rating, My Tags and history move to the copy that stays."
ASIDE_FOLDER = "set-aside folder"
LINE_NOT_IN = "Not in your Collection."
LINE_NO_RB = "No Rekordbox library on this Mac: only the file is set aside."


# --- files ------------------------------------------------------------------------------------
@dataclass
class DupFile:
    """One library file as the page shows it, with what the rules were given."""
    id: str
    path: Path
    folder: str
    info: FileInfo = field(repr=False)
    meta: dict = field(default_factory=dict, repr=False)
    rb: dict | None = None           # Rekordbox's facts when Rekordbox knows the file
    facts_known: bool = False        # False when there is no Rekordbox library to ask

    @property
    def in_collection(self) -> bool:
        return self.rb is not None

    @property
    def size(self) -> int:
        return int(self.meta.get("size") or self.info.size or 0)

    @property
    def name(self) -> str:
        return self.path.name

    def to_dict(self) -> dict:
        rb, known = self.rb, self.facts_known
        m = self.meta
        return {"id": self.id, "name": self.path.name, "folder": self.folder, "path": str(self.path),
                "artist": m.get("artist"), "title": m.get("title"), "length_s": m.get("length_s"),
                "format": self.path.suffix.lstrip(".").upper() or "?", "bitrate": m.get("bitrate_kbps"),
                "lossless": bool(m.get("lossless")), "size": self.size,
                "in_collection": self.in_collection if known else None,
                "cues": (rb["cues"] if rb else 0) if known else None,
                "playlists": (rb["playlists"] if rb else 0) if known else None,
                "plays": (rb["plays"] if rb else 0) if known else None,
                "rating": (rb["rating"] if rb else 0) if known else None,
                "tagged": bool(self.info.tagged)}


@dataclass
class CopyGroup:
    """True copies: ``keep`` stays; the others are set aside when ticked."""
    id: str
    files: list[str]                 # file ids, best first by the rules (the rules' keeper first)
    keep: str
    suggested: str                   # the rules' own choice
    ticked: set[str] = field(default_factory=set)
    reason: str = ""

    def order(self) -> list[str]:
        return [self.keep] + [f for f in self.files if f != self.keep]

    def pre_ticked(self, scan: DupScan) -> set[str]:
        """D2b: the copies pre-ticked against the copy that stays now: those whose entries
        hold no cue the staying copy's entry lacks (L4)."""
        return {f for f in self.files if f != self.keep and not scan.cues_left(f, self.keep)}

    def to_dict(self, scan: DupScan) -> dict:
        held = {f: cues_behind(n, ASIDE_FOLDER) for f in self.order() if f != self.keep
                for n in [scan.cues_left(f, self.keep)] if n}
        return {"id": self.id, "kind": "copies", "files": self.order(), "keep": self.keep,
                "suggested": self.suggested, "ticked": [f for f in self.order() if f in self.ticked],
                "reason": self.reason, "freed": sum(scan.files[f].size for f in self.ticked),
                "title": scan.files[self.keep].name, "held": held}


@dataclass
class Pair:
    """A doubtful pair: maybe the same recording. ``ticked`` is the copy he chose
    to set aside (the other stays), or None."""
    id: str
    a: str
    b: str
    reason: str
    ticked: str | None = None

    def other(self, fid: str) -> str:
        return self.b if fid == self.a else self.a

    def to_dict(self, scan: DupScan | None = None) -> dict:
        held = {} if scan is None else {f: cues_behind(n, ASIDE_FOLDER) for f in (self.a, self.b)
                                         for n in [scan.cues_left(f, self.other(f))] if n}
        return {"id": self.id, "kind": "pair", "a": self.a, "b": self.b, "reason": self.reason,
                "ticked": self.ticked, "held": held}


@dataclass
class Twin:
    """One file that two or more Rekordbox entries point at."""
    path: str
    folder: str
    in_library: bool
    entries: list[dict]

    def to_dict(self) -> dict:
        return {"path": self.path, "name": Path(self.path).name, "folder": self.folder,
                "in_library": self.in_library, "entries": self.entries}


@dataclass
class DupScan:
    id: str
    library: Path
    files: dict[str, DupFile]
    groups: list[CopyGroup]
    pairs: list[Pair]
    twins: list[Twin]
    facts_known: bool
    compared: int = 0
    cloud: int = 0
    finished: float = field(default_factory=time.time)
    left: dict = field(default_factory=dict)  # (a copy, the copy that stays) -> cues that would stay behind (L3)

    def cues_left(self, fid: str, keep: str) -> int:
        """How many cues of ``fid``'s entries the entry of ``keep`` lacks (L3, L4)."""
        return self.left.get((fid, keep), 0)

    def group(self, gid: str) -> CopyGroup | None:
        return next((g for g in self.groups if g.id == gid), None)

    def pair(self, pid: str) -> Pair | None:
        return next((p for p in self.pairs if p.id == pid), None)

    def aside(self) -> dict[str, str]:
        """Every ticked file -> the copy that stays for it (first claim wins; a
        valid scan never has two)."""
        out: dict[str, str] = {}
        for g in self.groups:
            for f in g.order():
                if f in g.ticked:
                    out.setdefault(f, g.keep)
        for p in self.pairs:
            if p.ticked:
                out.setdefault(p.ticked, p.other(p.ticked))
        return out

    def counts(self) -> dict:
        aside = self.aside()
        held = sum(1 for g in self.groups for f in g.files
                   if f != g.keep and f not in g.ticked and self.cues_left(f, g.keep))
        return {"groups": len(self.groups), "copies": sum(len(g.files) - 1 for g in self.groups),
                "pairs": len(self.pairs), "twins": len(self.twins), "ticked": len(aside),
                "freed": sum(self.files[f].size for f in aside), "compared": self.compared,
                "cloud": self.cloud, "held": held}

    def to_dict(self) -> dict:
        return {"id": self.id, "library": str(self.library), "finished": self.finished,
                "facts_known": self.facts_known, "counts": self.counts(),
                "files": {k: f.to_dict() for k, f in self.files.items()},
                "groups": [g.to_dict(self) for g in self.groups], "pairs": [p.to_dict(self) for p in self.pairs],
                "twins": [t.to_dict() for t in self.twins],
                "apply": {"enabled": False, "message": APPLY_LATER}}


# --- the scan (D1) ------------------------------------------------------------------------------
def _folder(path: Path, library: Path) -> str:
    try:
        rel = path.parent.relative_to(library)
    except ValueError:
        return str(path.parent)
    return str(rel) if str(rel) != "." else "(top of your library)"


def with_facts(info: FileInfo, meta: dict, rb: dict | None, facts_known: bool) -> FileInfo:
    """The duplicate-rules record with the Rekordbox facts D2 orders by. With no
    Rekordbox library they stay unknown (only the tags fact is set)."""
    tagged = bool(meta.get("artist")) and bool(meta.get("title"))
    if not facts_known:
        return dataclasses.replace(info, tagged=tagged)
    return dataclasses.replace(info, in_collection=rb is not None, cues=rb["cues"] if rb else 0,
                               playlists=rb["playlists"] if rb else 0, rating=rb["rating"] if rb else 0,
                               tagged=tagged)


SAME_REASON = "The same recording: same artist, title and version, and the lengths match."
_WORDS = [  # the duplicate rules' reasons, in G10 words
    ("differs only by a credit/original-mix/year qualifier",
     'the titles differ only by a credit, "original mix" or a year'),
    ("audio vs video container", "one of them is a video file"),
    ("AcoustID recordings differ or are unknown", "the audio fingerprints differ or are unknown"),
    ("no artist and different filenames", "no artist tag, and the file names differ"),
    ("generic title and different file sizes", "a very common title, and the file sizes differ"),
    ("not provably the same", "not provably the same"),
]


def _plain(reason: str) -> str:
    """The rules' reason for a doubtful pair, in plain words."""
    bits = []
    for b in reason.removeprefix("possible duplicate: ").split("; "):
        if b.startswith("length unknown"):
            b = "a length could not be read"
        b = dict(_WORDS).get(b, b)
        bits.append(b)
    r = "; ".join(bits)
    return r[:1].upper() + r[1:]


def _label(scan: DupScan, fid: str, among) -> str:
    """The file's name, with its folder when another file here has the same name."""
    f = scan.files[fid]
    twin = any(o != fid and scan.files[o].name.casefold() == f.name.casefold() for o in among)
    return f"{f.name} (in {f.folder})" if twin else f.name


def two_entries_one_file(facts, library: Path | None) -> list[Twin]:
    """Files two or more Rekordbox entries point at, paths compared as the facts
    service compares them (NFC, case folded)."""
    if facts is None:
        return []
    by: dict[str, list] = {}
    for t in facts.by_id.values():
        if t.path:
            by.setdefault(rb_key(t.path), []).append(t)
    lib = rb_key(library) if library is not None else None
    out = []
    for k, ts in by.items():
        if len(ts) < 2:
            continue
        ts = sorted(ts, key=lambda t: (len(t.id), t.id))
        p = Path(ts[0].path)
        inside = lib is not None and (k.startswith(lib.rstrip(os.sep) + os.sep))
        out.append(Twin(str(p), _folder(p, library) if inside else str(p.parent), inside,
                        [{"id": t.id, "title": t.title, "artist": t.artist, "plays": t.plays, "cues": t.cues,
                          "playlists": t.playlists, "rating": t.rating} for t in ts]))
    out.sort(key=lambda t: t.path.casefold())
    return out


def scan_duplicates(index, facts, *, progress: Callable[[int, int, str], None] = lambda *a: None,
                    check: Callable[[], None] = lambda: None) -> DupScan:
    """The duplicate rules over the library index. Only files whose (artist, core
    title) bucket holds two or more are compared: the rules never relate files of
    different buckets, so the groups are the same as for the whole library at once.
    Files in iCloud and not on this Mac are never compared (G13)."""
    library = Path(index.library)
    known = index.facts_read_at is not None
    files: dict[str, DupFile] = {}
    groups: list[CopyGroup] = []
    pairs: list[Pair] = []
    # in artist and title order, the way he reads his library
    buckets = [b for _k, b in sorted(index.buckets.items(), key=lambda kv: tuple(str(x or "") for x in kv[0]))
               if sum(1 for t in b if not t.cloud) >= 2]
    compared = 0

    def fid(t, info) -> str:
        k = str(t.path)
        if k not in ids:
            ids[k] = f"f{len(files) + 1}"
            files[ids[k]] = DupFile(ids[k], t.path, _folder(t.path, library), info, t.meta, t.rb, known)
        return ids[k]

    ids: dict[str, str] = {}
    left: dict[tuple[str, str], int] = {}
    for i, bucket in enumerate(buckets):
        check()
        live = sorted((t for t in bucket if not t.cloud), key=lambda t: str(t.path))
        progress(i, len(buckets), f"Comparing {live[0].path.name}")
        compared += len(live)
        infos = {str(t.path): with_facts(t.info, t.meta, t.rb, known) for t in live}
        track = {str(t.path): t for t in live}
        for g in plan_groups(list(infos.values())):
            if g.drops:
                members = [g.keep] + list(g.drops)
                fids = [fid(track[str(m.path)], m) for m in members]
                for x in fids:
                    for y in fids:
                        if x != y:
                            left[(x, y)] = _cues_left(facts, files[x].path, files[y].path)
                groups.append(CopyGroup(f"g{len(groups) + 1}", fids, fids[0], fids[0],
                                        {f for f in fids[1:] if not left[(f, fids[0])]}, SAME_REASON))
            for r in g.review:
                a = fid(track[str(r.against.path)], r.against)
                b = fid(track[str(r.file.path)], r.file)
                left[(a, b)] = _cues_left(facts, files[a].path, files[b].path)
                left[(b, a)] = _cues_left(facts, files[b].path, files[a].path)
                pairs.append(Pair(f"p{len(pairs) + 1}", a, b, _plain(r.reason)))
    progress(len(buckets), len(buckets), "Done")
    return DupScan(id=uuid4().hex[:10], library=library, files=files, groups=groups, pairs=pairs,
                   twins=two_entries_one_file(facts, library), facts_known=known, compared=compared,
                   cloud=sum(1 for t in index.tracks if t.cloud), left={k: v for k, v in left.items() if v})


def _cues_left(facts, aside: Path, keep: Path) -> int:
    """The cues of the entries at ``aside`` that the entry staying at ``keep`` lacks (L3),
    the staying entry chosen as the writer chooses it. 0 without Rekordbox facts."""
    if facts is None:
        return 0
    mine = facts.find_all(aside)
    if not mine:
        return 0
    staying = staying_entry(facts.find_all(keep))
    other = staying.cue_list if staying is not None else []
    return sum(len(cues_lacking(t.cue_list, other)) for t in mine)


# --- changing the ticks ---------------------------------------------------------------------------
class DupError(ValueError):
    """A plain refusal (G10) for a change on the Duplicates page."""


def _collection_refusal(scan: DupScan, aside: str, keep: str) -> str | None:
    a, k = scan.files[aside], scan.files[keep]
    if a.in_collection and not k.in_collection:
        an, kn = _label(scan, aside, [keep]), _label(scan, keep, [aside])
        return (f"{an} is in your Rekordbox Collection and {kn} is not, so {an} cannot be set aside "
                f"in favour of it. Keep {an} as the copy that stays, or add {kn} to Rekordbox first.")
    return None


def problems(scan: DupScan) -> str | None:
    """The first reason the ticks as they stand cannot be set aside, else None."""
    claimed: dict[str, str] = {}
    for g in scan.groups:
        for f in g.order():
            if f in g.ticked:
                claimed.setdefault(f, g.keep)
    for p in scan.pairs:
        if p.ticked:
            k = p.other(p.ticked)
            if p.ticked in claimed and claimed[p.ticked] != k:
                n, o = _label(scan, p.ticked, [claimed[p.ticked]]), _label(scan, claimed[p.ticked], [p.ticked])
                return (f"{n} is already ticked to be set aside in favour of {o}. "
                        "Un-tick it there first.")
            claimed[p.ticked] = k
    for f, k in claimed.items():
        why = _collection_refusal(scan, f, k)
        if why:
            return why
        if k in claimed:
            return (f"{_label(scan, k, [f])} is the copy that stays for {_label(scan, f, [k])}, so it cannot be set "
                    "aside too. Un-tick one of them first.")
    return None


def _guarded(scan: DupScan, change: Callable[[], None], undo: Callable[[], None]) -> None:
    change()
    why = problems(scan)
    if why:
        undo()
        raise DupError(why)


def tick_copy(scan: DupScan, gid: str, fid: str, ticked: bool) -> dict:
    g = scan.group(gid)
    if g is None:
        raise DupError("That group is not in the last scan. Press Scan to look again.")
    if fid not in g.files:
        raise DupError("That file is not in this group. Reload the page.")
    if fid == g.keep:
        raise DupError("This is the copy that stays, so it is never set aside. Choose another copy to stay first.")
    before = set(g.ticked)

    def change():
        (g.ticked.add if ticked else g.ticked.discard)(fid)

    _guarded(scan, change, lambda: setattr(g, "ticked", before))
    return {"group": g.to_dict(scan), "counts": scan.counts()}


def choose_keeper(scan: DupScan, gid: str, fid: str) -> dict:
    """``fid`` stays; the copy that stayed until now is ticked to be set aside."""
    g = scan.group(gid)
    if g is None:
        raise DupError("That group is not in the last scan. Press Scan to look again.")
    if fid not in g.files:
        raise DupError("That file is not in this group. Reload the page.")
    if fid == g.keep:
        return {"group": g.to_dict(scan), "counts": scan.counts()}
    new = scan.files[fid]
    known = [f for f in g.order() if f != fid and scan.files[f].in_collection]
    if not new.in_collection and known:
        nn, kn = _label(scan, fid, g.files), _label(scan, known[0], g.files)
        raise DupError(f"{nn} is not in your Rekordbox Collection and {kn} is, so "
                       f"{kn} cannot be set aside in favour of it. Keep a copy your Collection "
                       "knows as the copy that stays.")
    old_keep, old_ticked = g.keep, set(g.ticked)

    def change():  # D2b: the pre-ticking again, against the copy that stays now
        g.keep = fid
        g.ticked = g.pre_ticked(scan)

    def undo():
        g.keep, g.ticked = old_keep, old_ticked

    _guarded(scan, change, undo)
    return {"group": g.to_dict(scan), "counts": scan.counts()}


def tick_pair(scan: DupScan, pid: str, fid: str, ticked: bool) -> dict:
    """Tick one copy of a doubtful pair to set it aside (the other stays)."""
    p = scan.pair(pid)
    if p is None:
        raise DupError("That pair is not in the last scan. Press Scan to look again.")
    if fid not in (p.a, p.b):
        raise DupError("That file is not in this pair. Reload the page.")
    before = p.ticked
    if not ticked:
        if p.ticked == fid:
            p.ticked = None
        return {"pair": p.to_dict(scan), "counts": scan.counts()}

    def change():
        p.ticked = fid

    _guarded(scan, change, lambda: setattr(p, "ticked", before))
    return {"pair": p.to_dict(scan), "counts": scan.counts()}


# --- the preview ------------------------------------------------------------------------------------
@dataclass
class AsideItem:
    """One ticked file: what setting aside (D4) will be asked to do with it."""
    file_id: str
    src: Path
    keep_id: str
    keep: Path
    size: int
    source: str                    # the group or pair id it was ticked in
    rb_track_id: str | None        # Rekordbox's track at ``src``
    rb_keep_id: str | None         # Rekordbox's track at ``keep``
    rekordbox: str                 # the one plain line about Rekordbox
    warn: str | None = None        # L4: cues that would stay behind (he ticked it himself)
    lacking: int = 0               # L4: how many

    def to_dict(self, scan: DupScan) -> dict:
        return {"file": scan.files[self.file_id].to_dict(), "keep": scan.files[self.keep_id].to_dict(),
                "size": self.size, "source": self.source, "rekordbox": self.rekordbox, "warn": self.warn,
                "both_in_collection": self.rb_track_id is not None and self.rb_keep_id is not None}


def rekordbox_line(aside_in: bool, keep_in: bool, *, has_rekordbox: bool) -> str:
    if not has_rekordbox:
        return LINE_NO_RB
    if aside_in and keep_in:
        return LINE_BOTH
    return LINE_NOT_IN


def preview(scan: DupScan) -> tuple[list[AsideItem], list[str]]:
    """Every ticked file with the copy that stays and the Rekordbox line. Refused
    (DupError) when the ticks contradict each other; a file that has gone, or is now
    in iCloud, is left out with a sentence."""
    why = problems(scan)
    if why:
        raise DupError(why)
    source: dict[str, str] = {}
    for g in scan.groups:
        for f in g.ticked:
            source.setdefault(f, g.id)
    for p in scan.pairs:
        if p.ticked:
            source.setdefault(p.ticked, p.id)
    items, probs = [], []
    for fid, kid in scan.aside().items():
        f, k = scan.files[fid], scan.files[kid]
        bad = None
        for x in (f, k):
            try:
                st = os.lstat(x.path)
            except OSError:
                bad = f"{x.name} is no longer there, so {f.name} was left out. Press Scan to look again."
                break
            if is_cloud_only(x.path, st):
                bad = f"{x.name} is now in iCloud, not on this Mac, so {f.name} was left out."
                break
        if bad:
            probs.append(bad)
            continue
        n = scan.cues_left(fid, kid) if scan.facts_known and f.in_collection and k.in_collection else 0
        items.append(AsideItem(fid, f.path, kid, k.path, f.size, source[fid],
                               f.rb["id"] if f.rb else None, k.rb["id"] if k.rb else None,
                               rekordbox_line(f.in_collection, k.in_collection, has_rekordbox=scan.facts_known),
                               warn=cues_behind(n, ASIDE_FOLDER) if n else None, lacking=n))
    order = {g.id: i for i, g in enumerate(scan.groups)}
    order.update({p.id: len(order) + i for i, p in enumerate(scan.pairs)})
    items.sort(key=lambda it: (order.get(it.source, 0), str(it.src)))
    return items, probs
