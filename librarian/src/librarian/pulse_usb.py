"""Read CDJ-stick play history and derive DJ-play analytics — combining BOTH
export formats on the stick:

  - Device Library (export.pdb)        — classic, via rekordcrate
  - Device Library Plus (exportLibrary.db) — newer SQLCipher DB (OPUS-QUAD /
    OMNIS-DUO / XDJ-AZ / CDJ-3000X), decrypted with the known fixed key.

The OPUS-QUAD only writes DL+, so for an Opus DJ that file IS the history. We
read both and merge by track (artist+title), since sets get split across them.
Histories carry play *order* but no timestamps, so per-track timing isn't
derivable — sequence-based insight (transitions, openers, genre flow) is.

A stick's database files are never opened in place (ruling W1): ``stick_copy``
copies them into a private temp folder with plain reads, and rekordcrate and
sqlcipher only ever run on that copy (opening on the stick left ``._`` files on it).
"""
from __future__ import annotations

import collections
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

RC = str(Path.home() / ".cargo" / "bin" / "rekordcrate")
SQLCIPHER = "/opt/homebrew/opt/sqlcipher/bin/sqlcipher"
DLPLUS_KEY = "r8gddnr4k847830ar6cqzbkk0el6qytmb3trbbx805jm74vez64i5o8fnrqryqls"
_STR = r'"((?:[^"\\]|\\.)*)"'
_SEP = "\x1f"


def available() -> bool:
    return Path(RC).exists()


def _unesc(s):
    return s.encode().decode("unicode_escape", errors="replace") if "\\" in s else s


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def find_usbs():
    out = []
    vols = Path("/Volumes")
    if vols.exists():
        for v in vols.iterdir():
            rb = v / "PIONEER" / "rekordbox"
            if (rb / "export.pdb").exists() or (rb / "exportLibrary.db").exists():
                out.append(v)
    return out


# --- copies: nothing on a stick is opened by a database program -------------
@contextlib.contextmanager
def stick_copy(db_file: Path):
    """Copy a stick's database file (with its -wal/-shm when present) into a private
    temp folder with plain reads; yield the copy's path; remove the folder after."""
    db_file = Path(db_file)
    folder = Path(tempfile.mkdtemp(prefix="librarian-stick-"))
    try:
        for suffix in ("", "-wal", "-shm"):
            src = db_file.with_name(db_file.name + suffix)
            if src.is_file():
                shutil.copyfile(src, folder / src.name)
        yield folder / db_file.name
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _assert_copy(path: Path) -> None:
    """The stick readers below run only on a ``stick_copy``."""
    tmp = os.path.realpath(tempfile.gettempdir()) + os.sep
    if not os.path.realpath(path).startswith(tmp):
        raise RuntimeError(f"internal: a stick database must be copied before it is read: {path}")


def rekordcrate_dump(pdb_copy: Path, *, timeout: int | None = None) -> str:
    """rekordcrate's dump of a COPIED export.pdb."""
    _assert_copy(pdb_copy)
    return subprocess.run([RC, "dump-pdb", str(pdb_copy)], capture_output=True, text=True,
                          timeout=timeout).stdout


# --- Device Library (export.pdb, via rekordcrate) -------------------------
def _pdb_sessions(pdb: Path):
    with stick_copy(pdb) as copy:
        return _parse_pdb_text(rekordcrate_dump(copy))


def _parse_pdb_text(txt: str):
    artists, genres = {}, {}
    for m in re.finditer(r"Artist\(Artist \{(.*?)\}\)", txt):
        b = m.group(1)
        i, n = re.search(r"\bid: ArtistId\((\d+)\)", b), re.search(r"name: DeviceSQLString\(" + _STR + r"\)", b)
        if i and n:
            artists[int(i.group(1))] = _unesc(n.group(1))
    for m in re.finditer(r"Genre\(Genre \{(.*?)\}\)", txt):
        b = m.group(1)
        i, n = re.search(r"\bid: GenreId\((\d+)\)", b), re.search(r"name: DeviceSQLString\(" + _STR + r"\)", b)
        if i and n:
            genres[int(i.group(1))] = _unesc(n.group(1))
    tr = {}
    for m in re.finditer(r"Track\(Track \{(.*?)\}\)", txt):
        b = m.group(1)
        i = re.search(r", id: TrackId\((\d+)\)", b)
        t = re.search(r"title: DeviceSQLString\(" + _STR + r"\)", b)
        a = re.search(r", artist_id: ArtistId\((\d+)\)", b)
        g = re.search(r"genre_id: GenreId\((\d+)\)", b)
        if i and t:
            ttl = _unesc(t.group(1))
            tr[int(i.group(1))] = (f"{artists.get(int(a.group(1)) if a else 0, '')} - {ttl}".strip(" -"),
                                   genres.get(int(g.group(1)) if g else 0, ""), 0.0, ttl)
    by_pl, seen = collections.defaultdict(list), set()
    for m in re.finditer(r"HistoryEntry \{ track_id: TrackId\((\d+)\), playlist_id: HistoryPlaylistId\((\d+)\), entry_index: (\d+) \}", txt):
        tid, pid, idx = int(m[1]), int(m[2]), int(m[3])
        if (pid, idx) in seen:
            continue
        seen.add((pid, idx))
        by_pl[pid].append((idx, tid))
    sessions, meta = [], {}
    for pid in sorted(by_pl):
        seq = [tr[t][0] for _, t in sorted(by_pl[pid]) if t in tr]
        for _, t in by_pl[pid]:
            if t in tr:
                meta[_norm(tr[t][0])] = {"genre": tr[t][1], "bpm": tr[t][2], "title": tr[t][3]}
        if seq:
            sessions.append({"fmt": "DL", "id": pid, "name": f"DL set #{pid}", "tracks": seq})
    return sessions, meta


# --- Device Library Plus (exportLibrary.db, SQLCipher) --------------------
def dlplus_available() -> bool:
    return Path(SQLCIPHER).exists()


def _sqlcipher(db_path: Path, sql: str):
    _assert_copy(db_path)
    inp = (f"PRAGMA key='{DLPLUS_KEY}';\nPRAGMA cipher_compatibility=4;\n"
           f".mode list\n.separator '{_SEP}'\n{sql}\n")
    out = subprocess.run([SQLCIPHER, str(db_path)], input=inp,
                         capture_output=True, text=True, timeout=180).stdout
    rows = []
    for ln in out.splitlines():
        if ln == "ok" or not ln:
            continue
        rows.append(ln.split(_SEP))
    return rows


def _dlplus_sessions(db_path: Path):
    rows = _sqlcipher(db_path,
        "SELECT hc.history_id, c.title, COALESCE(a.name,''), COALESCE(g.name,''), c.bpmx100 "
        "FROM history_content hc JOIN content c ON c.content_id=hc.content_id "
        "LEFT JOIN artist a ON a.artist_id=c.artist_id_artist "
        "LEFT JOIN genre g ON g.genre_id=c.genre_id ORDER BY hc.history_id, hc.sequenceNo;")
    names = {r[0]: r[1] for r in _sqlcipher(db_path, "SELECT history_id, name FROM history;") if len(r) >= 2}
    by_hist, meta = collections.defaultdict(list), {}
    for r in rows:
        if len(r) < 5:
            continue
        hid, title, artist, genre, bpm = r
        label = f"{artist} - {title}".strip(" -")
        by_hist[hid].append(label)
        meta[_norm(label)] = {"genre": genre, "bpm": (int(bpm) / 100 if bpm.strip().isdigit() else 0.0),
                              "title": title, "path": ""}
    _merge_dlplus_paths(db_path, meta)
    return [{"fmt": "DL+", "id": int(h), "name": names.get(h, f"DL+ set #{h}"), "tracks": by_hist[h]}
            for h in sorted(by_hist, key=int)], meta


def _merge_dlplus_paths(db_path: Path, meta: dict):
    """Best-effort: attach each track's on-stick file path. Column names vary by
    rekordbox version, so try a few and never let a miss break session reading."""
    for col in ("folderPath", "fileName", "FilePath"):
        try:
            rows = _sqlcipher(db_path,
                f"SELECT COALESCE(a.name,''), c.title, c.{col} FROM content c "
                "LEFT JOIN artist a ON a.artist_id=c.artist_id_artist;")
        except Exception:
            continue
        hit = False
        for r in rows:
            if len(r) < 3 or not r[2]:
                continue
            k = _norm(f"{r[0]} - {r[1]}".strip(" -"))
            if k in meta and not meta[k].get("path"):
                meta[k]["path"] = r[2]
                hit = True
        if hit:
            return


def read_stick(vol: Path):
    """Live sessions (DL + DL+) auto-snapshotted to the laptop archive so a format
    can't wipe history. Returns the archive-backed set (recovered + all-time)."""
    rb = vol / "PIONEER" / "rekordbox"
    live, meta = [], {}
    if (rb / "export.pdb").exists():
        s, m = _pdb_sessions(rb / "export.pdb")
        live += s
        meta.update(m)
    if (rb / "exportLibrary.db").exists() and dlplus_available():
        with stick_copy(rb / "exportLibrary.db") as copy:
            s, m = _dlplus_sessions(copy)
        live += s
        meta.update(m)
    from . import history_archive
    history_archive.snapshot(vol.name, live, meta)   # persist live history every read
    arch = history_archive.load(vol.name)            # recovered + all-time accumulated
    for k, v in arch["meta"].items():
        meta.setdefault(k, v)
    sessions = arch["sessions"] or live
    fmts = sorted({s.get("fmt", "DL") for s in sessions}) or ["DL"]
    return sessions, meta, fmts


def _loaded_count(vol: Path) -> int:
    """Tracks loaded on the stick (not the play history)."""
    rb = vol / "PIONEER" / "rekordbox"
    if (rb / "exportLibrary.db").exists() and dlplus_available():
        try:
            with stick_copy(rb / "exportLibrary.db") as copy:
                r = _sqlcipher(copy, "SELECT count(*) FROM content;")
            if r and r[0] and r[0][0].strip().isdigit():
                return int(r[0][0])
        except Exception:
            pass
    return 0


def usb_insights(vol: Path, last_n: int = 50, source: str = "all") -> dict:
    sess, meta, fmts = read_stick(vol)
    if source in ("DL", "DL+"):
        sess = [s for s in sess if s["fmt"] == source]
    sessions = [s["tracks"] for s in sess]  # to label-lists for the analytics
    recent = sessions[-last_n:] if last_n else sessions
    recent_ids = {_norm(t) for s in recent for t in s}
    plays = collections.Counter(_norm(t) for s in sessions for t in s)
    recent_plays = collections.Counter(_norm(t) for s in recent for t in s)
    recent_sets = collections.Counter(k for s in recent for k in {_norm(t) for t in s})
    all_sets = collections.Counter(k for s in sessions for k in {_norm(t) for t in s})
    disp = {}
    for s in sessions:
        for t in s:
            disp.setdefault(_norm(t), t)

    def lbl(k):
        return disp.get(k, k)

    trans = collections.Counter()  # transitions over the last 10 sets only
    trans_window = sessions[-10:]
    for s in trans_window:
        ks = [_norm(t) for t in s]
        for a, b in zip(ks, ks[1:]):
            if a != b:
                trans[(a, b)] += 1
    genre_flow = collections.Counter()
    for s in recent:
        ks = [_norm(t) for t in s]
        for a, b in zip(ks, ks[1:]):
            ga = meta.get(a, {}).get("genre", "")
            gb = meta.get(b, {}).get("genre", "")
            if ga and gb and ga != gb:
                genre_flow[(ga, gb)] += 1

    openers = collections.Counter(_norm(s[0]) for s in recent if s)
    closers = collections.Counter(_norm(s[-1]) for s in recent if s)
    cold = [{"label": lbl(k), "plays": plays[k], "sets": all_sets[k]}
            for k, _ in plays.most_common() if k not in recent_ids][:12]
    gl = collections.Counter(meta.get(k, {}).get("genre", "") for k in recent_ids if meta.get(k, {}).get("genre"))
    lengths = [len(s) for s in recent if s]
    bpms = [meta[k]["bpm"] for k in recent_ids if meta.get(k, {}).get("bpm")]

    total_sets = len(sessions)
    crowd = [{"label": lbl(k), "sets": all_sets[k], "pct": round(100 * all_sets[k] / max(1, total_sets))}
             for k, _ in all_sets.most_common(15)]
    one_hit = [{"label": lbl(k)} for k, n in plays.items() if n == 1][:15]
    grams = collections.Counter()  # repeated 3-track runs across all sets
    for s in sessions:
        ks = [_norm(t) for t in s]
        for i in range(len(ks) - 2):
            grams[(ks[i], ks[i + 1], ks[i + 2])] += 1
    sig_runs = [{"tracks": [lbl(a), lbl(b), lbl(c)], "count": n}
                for (a, b, c), n in grams.most_common(6) if n > 1]

    return {
        "name": vol.name,
        "formats": fmts,
        "source": source,
        "live": (vol / "PIONEER" / "rekordbox").exists(),
        "loaded": _loaded_count(vol),
        "tracks": len(plays),
        "plays": sum(plays.values()),
        "sessions": len(sessions),
        "window": len(recent),
        "trans_window": len(trans_window),
        "avg_per_set": round(sum(lengths) / max(1, len(lengths)), 1),
        "set_lengths": {"min": min(lengths) if lengths else 0, "max": max(lengths) if lengths else 0},
        "bpm_range": ({"low": round(min(bpms)), "high": round(max(bpms))} if bpms else None),
        "distinct_played": len(plays),
        "coverage_note": f"{len(plays)} distinct tracks played across {len(sessions)} sets",
        "hot": [{"label": lbl(k), "plays": n, "sets": recent_sets[k]} for k, n in recent_plays.most_common(15)],
        "cold": cold,
        "transitions": [{"from": lbl(a), "to": lbl(b), "count": n}
                        for (a, b), n in trans.most_common(8) if n > 1],
        "genre_flow": [{"from": a, "to": b, "count": n} for (a, b), n in genre_flow.most_common(8)],
        "openers": [{"label": lbl(k), "count": n} for k, n in openers.most_common(6)],
        "closers": [{"label": lbl(k), "count": n} for k, n in closers.most_common(6)],
        "genre_lean": [{"genre": g, "count": c} for g, c in gl.most_common(8)],
        "crowd_pleasers": crowd,
        "one_hit_wonders": one_hit,
        "signature_runs": sig_runs,
    }


def _crates_from(sessions: list[list[str]], meta: dict, *, last_n: int = 50, top: int = 40) -> list[dict]:
    """Play-history crates from a stick's sessions — pure, so it's testable.
    Each crate is ``{name, tracks:[{label, path}]}`` in play-priority order."""
    recent = sessions[-last_n:] if last_n else sessions
    recent_ids = {_norm(t) for s in recent for t in s}
    plays = collections.Counter(_norm(t) for s in sessions for t in s)
    recent_plays = collections.Counter(_norm(t) for s in recent for t in s)
    all_sets = collections.Counter(k for s in sessions for k in {_norm(t) for t in s})
    disp: dict[str, str] = {}
    for s in sessions:
        for t in s:
            disp.setdefault(_norm(t), t)

    def trk(k):
        return {"label": disp.get(k, k), "path": meta.get(k, {}).get("path", "")}

    openers = collections.Counter(_norm(s[0]) for s in recent if s)
    closers = collections.Counter(_norm(s[-1]) for s in recent if s)

    # Average position-in-set (0 = opener … 1 = closer) → Peak-Time = mid-to-late.
    pos: dict[str, list[float]] = collections.defaultdict(list)
    for s in sessions:
        if len(s) < 2:
            continue
        for i, t in enumerate(s):
            pos[_norm(t)].append(i / (len(s) - 1))
    avg_pos = {k: sum(v) / len(v) for k, v in pos.items()}
    peak = [k for k in sorted(avg_pos, key=lambda k: -plays[k])
            if len(pos[k]) >= 2 and 0.55 <= avg_pos[k] <= 0.9][:top]

    # Rising = played faster in the recent window than its all-time pace.
    frac = len(recent) / max(1, len(sessions))
    rising = sorted((k for k in recent_plays
                     if recent_plays[k] >= 2 and recent_plays[k] > plays[k] * frac * 1.4),
                    key=lambda k: recent_plays[k] - plays[k] * frac, reverse=True)[:top]

    # Workhorses = high volume AND spread across many sets.
    workhorses = sorted((k for k in plays if plays[k] >= 3 and all_sets[k] >= 2),
                        key=lambda k: plays[k] * all_sets[k], reverse=True)[:top]

    # Forgotten Gems = a real favourite (3+ plays) that's gone quiet lately.
    gems = [k for k, n in plays.most_common() if n >= 3 and k not in recent_ids][:top]

    spec = [
        ("⭐ Most Played", [k for k, _ in plays.most_common(top)]),
        ("🔥 Hot Right Now", [k for k, _ in recent_plays.most_common(top)]),
        ("📈 Rising", rising),
        ("🛡 Workhorses", workhorses),
        ("🏆 Crowd-Pleasers", [k for k, _ in all_sets.most_common(top)]),
        ("🚀 Peak-Time", peak),
        ("❄️ Going Cold", [k for k, _ in plays.most_common() if k not in recent_ids][:top]),
        ("💎 Forgotten Gems", gems),
        ("▶ Openers", [k for k, _ in openers.most_common(20)]),
        ("⏹ Closers", [k for k, _ in closers.most_common(20)]),
    ]
    crates = [{"name": name, "tracks": [trk(k) for k in keys]} for name, keys in spec if keys]

    # Signature Runs = your repeated 3-track sequences, each a tiny ordered crate.
    grams: collections.Counter = collections.Counter()
    for s in sessions:
        ks = [_norm(t) for t in s]
        for i in range(len(ks) - 2):
            grams[(ks[i], ks[i + 1], ks[i + 2])] += 1
    runs = [g for g, n in grams.most_common(5) if n > 1]
    for i, run in enumerate(runs, 1):
        crates.append({"name": f"🔗 Signature Run {i}", "tracks": [trk(k) for k in run]})

    return crates


def usb_crates(vol: Path, *, last_n: int = 50, top: int = 40) -> list[dict]:
    """Play-history crates for a stick, ready to export as importable playlists."""
    sess, meta, _fmts = read_stick(vol)
    return _crates_from([s["tracks"] for s in sess], meta, last_n=last_n, top=top)


def follows(vol: Path, query: str, *, last_n: int = 80) -> list[dict]:
    """'What do I play after X' — next-track distribution after any track whose
    label contains the query, across recent sets."""
    sess, _meta, _fmts = read_stick(vol)
    qn = _norm(query)
    if not qn:
        return []
    nxt, disp = collections.Counter(), {}
    for s in (sess[-last_n:] if last_n else sess):
        ks = [_norm(t) for t in s["tracks"]]
        for t in s["tracks"]:
            disp.setdefault(_norm(t), t)
        for i in range(len(ks) - 1):
            if qn in ks[i] and ks[i + 1] != ks[i]:
                nxt[ks[i + 1]] += 1
    return [{"label": disp.get(k, k), "count": n} for k, n in nxt.most_common(10)]


def set_detail(vol: Path, key: str) -> dict | None:
    """One set by its stable key, with per-track genre + BPM (for a share card)."""
    sess, meta, _fmts = read_stick(vol)
    for s in sess:
        if f"{vol.name}|{s['fmt']}|{s['id']}" == key:
            tracks = []
            for t in s["tracks"]:
                m = meta.get(_norm(t), {})
                tracks.append({"label": t, "genre": m.get("genre", ""),
                               "bpm": round(m.get("bpm", 0) or 0)})
            return {"key": key, "fmt": s["fmt"], "auto_name": s["name"],
                    "n": len(s["tracks"]), "tracks": tracks}
    return None


def stick_sets(vol: Path, *, limit: int = 60) -> list[dict]:
    """Most-recent sets on a stick, each with its tracklist in play order and a
    stable key (for naming / linking a recording in a sidecar)."""
    sess, meta, _fmts = read_stick(vol)
    out = []
    for s in reversed(sess):  # newest first
        out.append({
            "key": f"{vol.name}|{s['fmt']}|{s['id']}",
            "fmt": s["fmt"], "auto_name": s["name"],
            "n": len(s["tracks"]), "tracks": s["tracks"],
            "bpms": [round(meta.get(_norm(t), {}).get("bpm", 0) or 0) for t in s["tracks"]],
        })
        if len(out) >= limit:
            break
    return out
