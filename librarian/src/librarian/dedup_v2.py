"""Stage 2 — recording-level dedup that preserves distinct versions.

Per the design spec: collapse exact copies and alternate-source rips of the SAME
recording (audio / music-video / lyrics), keeping the best-quality audio copy;
NEVER collapse a distinct version (intro / extended / radio / remix / instrumental
/ acapella / live / VIP / flip / clean / dirty / any unknown qualifier word).

A wrong merge loses a version the DJ plays; a missed duplicate costs a few
megabytes. So every signal may only SPLIT a candidate group, never widen one,
and for two files the engine reaches exactly one verdict:

  * same      — same artist identity, same core title,
                identical version signature, both lengths known and within
                SAME_MAX_S. Only this verdict produces a drop (QUARANTINE).
  * review    — not provably different and not provably the same: lengths
                SAME_MAX_S..REVIEW_MAX_S apart or unknown; signatures that differ
                only by a soft qualifier (feat / prod / original mix / year);
                generic titles with different sizes or filenames; audio against a
                video container. Carried on the group as ``review``; never an action.
  * different — a hard signature difference, lengths more than REVIEW_MAX_S
                apart, or a different artist / core title. Never related.

The version signature and the length always come from the file itself (its own
tag title, else its filename), never from an AcoustID canonical title, and so
does the artist identity. An MBID may only split: two files whose MBIDs differ
(or only one of which has one) are at most review. It never stands in for the
artist, the core title, the signature or the length.

Keep selection within a group: in Rekordbox's Collection → more cues → rating →
in more playlists → has artist and title tags (the Rekordbox facts are optional
and count as "no" when unknown) → lossless → audio-only over video → bitrate →
size → original name over a "(1)"/" copy" name → not in a raw-download folder →
path. Drops are NEVER deleted — the engine routes them to
quarantine through the reversible plan/apply/undo path.
"""

from __future__ import annotations

import collections
import math
from dataclasses import dataclass, field
from pathlib import Path

from . import versions as V

LOSSLESS_EXTS = {".wav", ".aiff", ".aif", ".flac", ".alac"}
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".webm"}
SAME_MAX_S = 2.0      # lengths within this of the cluster anchor may be "same"
REVIEW_MAX_S = 15.0   # beyond this two files are different versions
_JUNK = ("todownload", "download", "collab mock", "found.0", "discjockey",
         "pamiredo", "pamito", "minisound", "fightnight", "combini", "_from-",
         "sample-library")


def _norm(s: str) -> str:
    return V.norm_text(s)


def _is_junk(path: Path) -> bool:
    p = str(path).lower()
    return any(j in p for j in _JUNK)


@dataclass(frozen=True)
class FileInfo:
    path: Path
    artist: str
    title: str
    mbid: str | None = None
    bitrate: int = 0
    size: int = 0
    rating: int = 0
    length_s: float | None = None     # None or 0 = unknown (never "same")
    tag_title: str | None = None      # the file's own title tag, when known
    title_source: str = "tags"        # where ``title`` came from: tags|filename|acoustid
    own_artist: str | None = None     # the file's own artist when ``artist`` came from a lookup
    # Rekordbox's facts (D2), optional: None = unknown, which ranks as "no". With none
    # of them set the copy that stays is chosen exactly as before they existed.
    in_collection: bool | None = None  # Rekordbox's Collection has a track at this path
    cues: int | None = None            # its cue count (hot cues and memory cues)
    playlists: int | None = None       # how many playlists it sits in
    tagged: bool | None = None         # the file has both an artist and a title tag

    @property
    def lossless(self) -> bool:
        return self.path.suffix.lower() in LOSSLESS_EXTS

    @property
    def video(self) -> bool:
        return self.path.suffix.lower() in VIDEO_EXTS


@dataclass(frozen=True)
class ReviewCandidate:
    """A file that MAY duplicate ``against`` but is not provably the same. It
    stays in the library (it is also the keeper of its own group)."""
    file: FileInfo
    against: FileInfo
    reason: str


@dataclass
class DupGroup:
    key: tuple
    keep: FileInfo
    drops: list[FileInfo] = field(default_factory=list)
    reason: str = ""
    review: list[ReviewCandidate] = field(default_factory=list)


@dataclass(frozen=True)
class _Facts:
    fi: FileInfo
    scope: tuple | None   # identity + core + hard signature; None = unique
    klass: tuple          # scope + everything "same" also needs to share
    sig: V.Signature
    length: float | None
    generic: bool


def own_title(fi: FileInfo) -> str:
    """The title the version signature is read from: the file's own tag title,
    else its filename-parsed title — never an AcoustID canonical title."""
    if fi.tag_title:
        return fi.tag_title
    if fi.title_source == "tags":
        return fi.title or V.title_from_stem(fi.path.stem)
    return V.title_from_stem(fi.path.stem)


def _length(fi: FileInfo) -> float | None:
    x = fi.length_s
    if x is None or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0:
        return None
    return float(x)


def _facts(fi: FileInfo) -> _Facts:
    title = own_title(fi)
    d = V.describe(title, fi.path.stem)
    sig = d.signature
    if d.core is None:
        return _Facts(fi, None, ("unique", str(fi.path)), sig, _length(fi), True)
    # The artist identity is the file's own (tag, else filename), never an
    # AcoustID canonical artist; the MBID only splits (it sits in ``klass``).
    artist, credits = V.split_artist(fi.own_artist if fi.own_artist is not None
                                     else fi.artist)
    soft = tuple(sorted(set(sig.soft) | (set(credits) if artist else set())))
    sig = V.Signature(sig.words, sig.numbers, soft, sig.pairs)
    scope = ("vt", artist, d.core) + sig.hard
    klass = scope + (soft, fi.video, fi.mbid or "",
                     d.stem if artist is None else None,      # R6: no artist → same file name
                     fi.size if d.generic else None)          # R6: generic → same byte size
    return _Facts(fi, scope, klass, sig, _length(fi), d.generic)


def dedup_key(fi: FileInfo) -> tuple:
    """The key a file's dedup group is reported under (identity + signature)."""
    f = _facts(fi)
    if f.scope is None:
        return ("unique", str(fi.path), f.sig.text())
    if fi.mbid:
        return ("mbid", fi.mbid, f.sig.text())
    return ("vt", f.scope[1] or "", f.scope[2], f.sig.text())


def _is_copy_name(path: Path) -> bool:
    return V.has_copy_marker(path.stem)


def quality_score(fi: FileInfo) -> tuple:
    """Higher is better. The copy that stays (D2): in Rekordbox's Collection; has
    more cues (D2a: the count; unknown counts as none); higher rating; in more
    playlists; has artist and title tags; then audio quality (lossless, audio-only
    over a video container, bitrate, size); then the original filename over a
    "(1)"/" copy"; then copies outside raw-download folders. ``_rank`` adds the path
    as the stable last tiebreak. An unknown Rekordbox fact (None) counts as "no", so
    without them the order is rating, then quality, as before."""
    return (bool(fi.in_collection), fi.cues or 0, fi.rating, fi.playlists or 0, bool(fi.tagged),
            fi.lossless, not fi.video, fi.bitrate, fi.size,
            not _is_copy_name(fi.path), 0 if _is_junk(fi.path) else 1)


def _rank(fi: FileInfo) -> tuple:
    return tuple(-int(x) for x in quality_score(fi)) + (str(fi.path),)


def _fmt(x: float | None) -> str:
    return "unknown" if x is None else f"{x:.1f}s"


def _why(a: _Facts, b: _Facts) -> str:
    """Plain reason two files are review, not same (b relative to a)."""
    bits = []
    if a.length is None or b.length is None:
        bits.append(f"length unknown ({_fmt(a.length)} vs {_fmt(b.length)})")
    elif abs(a.length - b.length) > SAME_MAX_S:
        bits.append(f"length differs by {abs(a.length - b.length):.1f}s")
    if a.sig.soft != b.sig.soft:
        bits.append("differs only by a credit/original-mix/year qualifier")
    if a.fi.video != b.fi.video:
        bits.append("audio vs video container")
    if (a.fi.mbid or "") != (b.fi.mbid or ""):
        bits.append("AcoustID recordings differ or are unknown")
    if a.scope and a.scope[0] == "vt" and b.scope and b.scope[0] == "vt":
        if a.klass[-2] != b.klass[-2]:
            bits.append("no artist and different filenames")
        if a.klass[-1] != b.klass[-1]:
            bits.append("generic title and different file sizes")
    return "possible duplicate: " + ("; ".join(bits) or "not provably the same")


def _close(a: float | None, b: float | None) -> bool:
    return a is None or b is None or abs(a - b) <= REVIEW_MAX_S


def plan_groups(infos: list[FileInfo]) -> list[DupGroup]:
    """Group files into dedup groups; each group keeps the best, lists its drops
    (verdict "same") and its review candidates. Every file is the keeper of
    exactly one group or a drop of exactly one group; a review candidate is the
    keeper of its own group and is listed for review in at most one other.
    The result does not depend on input order."""
    facts = [_facts(fi) for fi in sorted(infos, key=lambda f: str(f.path))]
    groups: list[DupGroup] = []
    by_scope: dict[tuple, dict[tuple, list[_Facts]]] = collections.defaultdict(
        lambda: collections.defaultdict(list))
    for f in facts:
        if f.scope is None:
            groups.append(DupGroup(dedup_key(f.fi), f.fi))
        else:
            by_scope[f.scope][f.klass].append(f)

    for scope in sorted(by_scope, key=repr):
        clusters: list[tuple[_Facts, DupGroup]] = []   # (anchor, group) per cluster
        for klass in sorted(by_scope[scope], key=repr):
            members = sorted(by_scope[scope][klass],
                             key=lambda f: (f.length is None, f.length or 0.0, _rank(f.fi)))
            mine: list[tuple[_Facts, list[_Facts]]] = []
            singles: list[tuple[_Facts, int]] = []      # (file, index of cluster in ``mine``)
            for f in members:
                if not mine:
                    mine.append((f, [f]))
                    continue
                if f.length is None or mine[0][0].length is None:
                    singles.append((f, 0))
                    continue
                known = [(abs(f.length - a.length), i) for i, (a, _) in enumerate(mine)
                         if a.length is not None]
                dist, i = min(known)
                if dist <= SAME_MAX_S:
                    mine[i][1].append(f)
                elif dist <= REVIEW_MAX_S:
                    singles.append((f, i))
                else:
                    mine.append((f, [f]))
            made = []
            for anchor, cl in mine:
                ranked = sorted(cl, key=lambda f: _rank(f.fi))
                keep, drops = ranked[0], ranked[1:]
                g = DupGroup(dedup_key(keep.fi), keep.fi, [d.fi for d in drops])
                if drops:
                    ver = keep.sig.text()
                    g.reason = (f"recording-level dup of '{keep.fi.title}'"
                                + (f" (version: {ver})" if ver else ""))
                made.append((anchor, g))
                groups.append(g)
            for f, i in singles:
                anchor, g = made[i]
                g.review.append(ReviewCandidate(f.fi, g.keep, _why(anchor, f)))
                groups.append(DupGroup(dedup_key(f.fi), f.fi))
            clusters.extend(made)

        # Across classes of one scope (soft qualifier, container, filename or
        # size differ): link each cluster to the best-ranked earlier one whose
        # anchor length is within REVIEW_MAX_S (or unknown).
        clusters.sort(key=lambda c: _rank(c[1].keep))
        for n, (anchor, g) in enumerate(clusters):
            for other_anchor, other in clusters[:n]:
                if other_anchor.klass != anchor.klass and _close(other_anchor.length,
                                                                 anchor.length):
                    other.review.append(ReviewCandidate(g.keep, other.keep,
                                                        _why(other_anchor, anchor)))
                    break
    groups.sort(key=lambda g: str(g.keep.path))
    return groups


SAME, REVIEW, DIFFERENT = "same", "review", "different"


def pair_verdict(a: FileInfo, b: FileInfo) -> tuple[str, str]:
    """For two files, exactly one of "same", "review" or "different", with a plain
    reason. The answer is read from ``plan_groups([a, b])``, so the rules live in
    one place: "same" when one is a drop of the other, "review" when one is listed
    for review against the other, else "different". The order of the two never
    matters. When "different" but the artist and core title match, the reason
    says "another version of the same song"."""
    if a.path == b.path:
        raise ValueError("pair_verdict compares two different files")
    groups = plan_groups([a, b])
    if any(g.drops for g in groups):
        return SAME, "the same recording: same artist, title and version, and the lengths match"
    for g in groups:
        for r in g.review:
            return REVIEW, r.reason
    fa, fb = _facts(a), _facts(b)
    if fa.scope is None or fb.scope is None:
        return DIFFERENT, "a different song (one of them has no title to compare)"
    if fa.scope[1:3] != fb.scope[1:3]:
        return DIFFERENT, "a different song (the artist or the title differs)"
    if fa.scope != fb.scope:
        ver = " vs ".join(f"'{t}'" if t else "the plain version" for t in (fa.sig.text(), fb.sig.text()))
        return DIFFERENT, f"another version of the same song ({ver})"
    return DIFFERENT, (f"another version of the same song (lengths {_fmt(fa.length)} and "
                       f"{_fmt(fb.length)} are more than {REVIEW_MAX_S:.0f}s apart)")


def summarise(groups: list[DupGroup]) -> dict:
    keepers = [g.keep for g in groups]
    drops = [d for g in groups for d in g.drops]
    versions_kept = sum(1 for g in groups if g.key and g.key[-1])
    reclaim = sum(d.size for d in drops)
    return {
        "total": len(keepers) + len(drops),
        "unique_keepers": len(keepers),
        "drops": len(drops),
        "review": sum(len(g.review) for g in groups),
        "distinct_versions_kept": versions_kept,
        "reclaim_bytes": reclaim,
    }
