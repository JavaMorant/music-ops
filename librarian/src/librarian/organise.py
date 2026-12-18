"""The Organise engine — ties the four stages into reviewable plans.

    identify → dedup v2 → classify → output

Pure/dry-run by default: it reads files and computes plans but mutates nothing.
All disk changes go through the existing reversible engine (apply_plan/journal/undo).
On the master library (~/DJ) we hold every apply for review (plans-only).

Genre source:
  * AcoustID key present (run_ai) → classify v2 on real identity (accurate).
  * no key                       → deterministic OLD-folder → NEW-bucket migration
                                    (rough; refined for free by re-running with a key).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import classify_v2, dedup_v2, identity as idmod, versions
from .dedup_v2 import FileInfo
from .metadata import read_meta
from .model import MOVE, QUARANTINE, Action, Plan
from .paths import audio_files, collision_free, norm_key, quarantine_dest, sanitize_component

# Existing ~/DJ/library folders → the user's 23-bucket taxonomy. Used only when
# no AcoustID key is available (a rough migration; the AI pass supersedes it).
FOLDER_MIGRATION = {
    "Afro House": "Afrohouse", "Afrobeats": "Afrobeats", "Amapiano": "Amapiano",
    "Dance - DnB": "DnB", "Dance - EDM": "General House", "Dance - Tech House": "General House",
    "Edits - Afro Amapiano": "Afro edits", "Edits - Brazilian Phonk": "Other edits",
    "Edits - House": "Other edits", "Edits - Jersey Club": "Jersey Club",
    "Edits - Pop Throwback": "Other edits", "Funk & Disco": "Disco House", "House": "General House",
    "K-Pop": "Pop", "Latin & Brazilian": "Latin", "Pop - 2015+": "Pop", "Pop - pre2015": "Pop",
    "R&B - Modern": "RnB", "R&B - Throwback": "RnB", "Rap - Afro Swing": "Afroswing",
    "Rap - Grime & UK": "UK Rap", "Rap - Trap Hard": "Hype mosh pits", "Rap - Trap Melodic": "US Rap",
    "Rap - UK Drill": "UK Rap", "Rap - US Modern": "US Rap", "Rap - US Throwback": "US Rap",
}
# Folders with no clean 1:1 bucket — always need the AI pass to place accurately.
AMBIGUOUS_FOLDERS = {"Other", "Dancehall", "Rap - Other"}


@dataclass
class OrganiseResult:
    root: Path
    total: int
    dedup: dict
    keepers: list = field(default_factory=list)         # FileInfo
    dup_groups: list = field(default_factory=list)      # DupGroup (keep + drops linkage)
    review: list = field(default_factory=list)          # ReviewCandidate: possible dups, kept
    genres: dict = field(default_factory=dict)          # key -> genre
    reorg_actions: int = 0
    needs_ai: int = 0
    unclassified: int = 0   # keepers the AI pass returned no genre for (left in place)
    used_ai: bool = False


def _stem_artist(path: Path) -> str:
    """The artist part of an "Artist - Title" filename stem, else ""."""
    stem = versions.clean_stem(path.stem)
    return stem.split(" - ", 1)[0].strip() if " - " in stem else ""


def _file_info(path: Path, ident: idmod.Identity) -> FileInfo:
    """FileInfo for dedup. The identity (maybe AcoustID) gives artist/title/MBID
    for display and classification; the dedup identity (own artist), the
    version signature's own title and the LENGTH always come from the file
    itself (its tags, else its filename), never from the lookup."""
    tag_title, tag_artist, length = None, None, None
    try:
        m = read_meta(path)
        br = m.bitrate_kbps or 0
        artist = ident.artist or m.artist or ""
        title = ident.title or m.title or path.stem
        tag_title = m.title or None
        tag_artist = m.artist or None
        length = m.length_s
    except Exception:
        br, artist, title = 0, ident.artist, ident.title or path.stem
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    looked_up = ident.source == "acoustid"
    source = "tags" if tag_title else "acoustid" if looked_up else "filename"
    own_artist = (tag_artist or _stem_artist(path)) if looked_up else None
    return FileInfo(path=path, artist=artist, title=title,
                    mbid=ident.mbid, bitrate=br, size=size, rating=0,
                    length_s=length, tag_title=tag_title, title_source=source,
                    own_artist=own_artist)


def _genre_for(fi: FileInfo, genres: dict, used_ai: bool) -> str | None:
    """Resolved bucket for a keeper: AI verdict if available, else folder migration."""
    if used_ai:
        return genres.get(classify_v2.track_key(fi.artist, fi.title, fi.mbid))
    return FOLDER_MIGRATION.get(fi.path.parent.name)


def organise(
    root: Path,
    *,
    key: str | None = None,
    run_ai: bool = False,
    cache_dir: Path | None = None,
    classify_call=classify_v2.call_anthropic,
) -> OrganiseResult:
    root = Path(root).absolute()
    cache_dir = Path(cache_dir or (root / ".librarian" / "organise"))
    paths = audio_files(root)

    # Stage 1 — identify (degrades without key)
    identities = idmod.identify(
        paths, key=key, cache=idmod.IdentityCache(cache_dir / "identity.json"))
    infos = [_file_info(p, identities[p]) for p in paths]

    # Stage 2 — dedup v2 (recording-level, version-preserving)
    groups = dedup_v2.plan_groups(infos)
    keepers = [g.keep for g in groups]

    # Stage 3 — classify. run_ai drives classification independently of the
    # AcoustID key: the key only improves IDENTITY (junk filenames). A library
    # with clean tags classifies accurately without one.
    genres: dict = {}
    used_ai = bool(run_ai)
    if used_ai:
        tracks = [{"key": classify_v2.track_key(k.artist, k.title, k.mbid),
                   "artist": k.artist, "title": k.title,
                   "filename": k.path.name, "genre": ""} for k in keepers]
        canon = {g.casefold(): g for g in classify_v2.GENRES}
        genres = {kk: canon.get(r.genre.casefold(), r.genre)
                  for kk, r in classify_v2.classify(
                      tracks, cache=classify_v2.ClassifyCache(cache_dir / "classify.json"),
                      call=classify_call).items()}

    reorg = sum(1 for fi in keepers
                if (b := _genre_for(fi, genres, used_ai)) and fi.path.parent.name != b)
    needs_ai = sum(1 for fi in keepers
                   if not used_ai and (fi.path.parent.name in AMBIGUOUS_FOLDERS
                                       or fi.path.parent.name not in FOLDER_MIGRATION))
    # When the AI pass ran, a keeper with no resolved genre (a failed/absent
    # classify verdict) would otherwise vanish silently from the reorg plan, the
    # playlists, AND every printed count. Count it so the accounting stays honest
    # (these are left in place, not force-filed into a junk bucket).
    unclassified = sum(1 for fi in keepers
                       if used_ai and not _genre_for(fi, genres, used_ai))
    return OrganiseResult(root=root, total=len(paths), dedup=dedup_v2.summarise(groups),
                          keepers=keepers, dup_groups=groups,
                          review=[r for g in groups for r in g.review], genres=genres,
                          reorg_actions=reorg, needs_ai=needs_ai,
                          unclassified=unclassified, used_ai=used_ai)


def build_dedup_plan(root: Path, groups, rekordbox_xml: Path | None = None) -> Plan:
    """Reversible QUARANTINE plan for dedup drops (never deletes).

    Only drops (verdict "same") become actions. Review candidates are never
    actions: they stay where they are for the user to check.

    Each dropped duplicate is moved to quarantine, but its rekordbox cues are
    redirected to the KEPT copy of the same recording — so hot/memory cues land
    on the surviving track in the library, not on the reject in _quarantine.
    """
    root = Path(root).absolute()
    reserved: set[str] = set()
    actions = []
    redirects: dict[Path, Path] = {}
    for g in groups:
        for drop in g.drops:
            dest = quarantine_dest(root, drop.path.name, reserved)
            reserved.add(norm_key(dest))
            actions.append(Action(QUARANTINE, drop.path, dest, "recording-level duplicate"))
            redirects[drop.path] = g.keep.path
    return Plan(library_root=root, actions=actions, rekordbox_xml=rekordbox_xml,
                location_redirects=redirects)


def _safe(name: str) -> str:
    import re
    return re.sub(r"\s+", " ", re.sub(r"[^\w .&!-]", " ", name)).strip() or "crate"


def build_usb_playlists(
    result: OrganiseResult,
    out_dir: Path,
    *,
    ratings: dict | None = None,
    low_rating_max: int = 1,
) -> dict:
    """Guest-USB output: one rekordbox-importable .m3u8 per genre bucket + a
    'Low _ Unrated' playlist (rating <= ``low_rating_max``, which wins over genre).
    Writes nothing to the stick's pdb; the owner imports these into rekordbox.

    ``ratings`` maps a keeper's path → 0-5 stars (from the stick's pdb). Missing =
    unrated (0). Returns a per-bucket summary.
    """
    ratings = ratings or {}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    buckets: dict[str, list] = {}
    for fi in result.keepers:
        genre = _genre_for(fi, result.genres, result.used_ai)
        if not genre:
            continue
        rating = ratings.get(str(fi.path), ratings.get(fi.path, 0))
        bucket = "Low _ Unrated" if rating <= low_rating_max else genre
        buckets.setdefault(bucket, []).append(fi)

    summary = {}
    for bucket, items in buckets.items():
        items.sort(key=lambda fi: ((fi.artist or "").lower(), (fi.title or "").lower()))
        m3u, txt = ["#EXTM3U"], []
        for fi in items:
            label = f"{fi.artist} - {fi.title}".strip(" -") or fi.path.stem
            m3u.append(f"#EXTINF:-1,{label}")
            m3u.append(str(fi.path))
            txt.append(label)
        base = _safe(bucket)
        (out_dir / f"{base}.m3u8").write_text("\n".join(m3u) + "\n", encoding="utf-8")
        (out_dir / f"{base}.txt").write_text("\n".join(txt) + "\n", encoding="utf-8")
        summary[bucket] = len(items)
    return {"folder": str(out_dir), "playlists": len(summary), "by_bucket": summary}


def read_usb_ratings(mount: Path) -> dict:
    """{on-stick absolute path → 0-5 rating} read from the stick's export.pdb.
    Empty if no pdb / rekordcrate unavailable."""
    import re
    import subprocess

    from . import pulse_usb
    mount = Path(mount)
    pdb = mount / "PIONEER" / "rekordbox" / "export.pdb"
    if not pdb.exists() or not pulse_usb.available():
        return {}
    try:  # read a copy, never the stick's own file (ruling W1)
        with pulse_usb.stick_copy(pdb) as copy:
            txt = pulse_usb.rekordcrate_dump(copy, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return {}
    out: dict = {}
    for m in re.finditer(r"Track\(Track \{(.*?)\}\)", txt):
        b = m.group(1)
        fp = re.search(r'file_path: DeviceSQLString\("((?:[^"\\]|\\.)*)"\)', b)
        rt = re.search(r"rating: (\d+)", b)
        if fp:
            out[str(mount / fp.group(1).lstrip("/"))] = int(rt.group(1)) if rt else 0
    return out


def build_reorg_plan(result: OrganiseResult, rekordbox_xml: Path | None = None) -> Plan:
    """Reversible MOVE plan filing each keeper into its (new) genre bucket."""
    root = result.root
    reserved: set[str] = set()
    actions = []
    for fi in result.keepers:
        bucket = _genre_for(fi, result.genres, result.used_ai)
        if not bucket or fi.path.parent.name == bucket:
            continue
        dest = collision_free(root / sanitize_component(bucket) / fi.path.name,
                              reserved, ignore=fi.path)
        reserved.add(norm_key(dest))
        actions.append(Action(MOVE, fi.path, dest, f"file into {bucket}/"))
    return Plan(library_root=root, actions=actions, rekordbox_xml=rekordbox_xml,
                location_redirects={a.src: a.dest for a in actions})
