"""The numbers behind the History page (rulings H1 to H7), as plain functions over
the play facts (``playfacts``). Read-only (H8): nothing here changes anything.

Every view counts a recording once (P2) and shows it through its shown entry, with
the recording's genre (P2c: his filing, the Genre of its entry inside the library).
Windows are counted in sessions, not days (H2).
"""

from __future__ import annotations

import math
from collections import Counter

from .playfacts import LIBRARY, HistoryList, PlayEntry, PlayFacts, Recording

COLLECTION_START = "2026-06-21"  # the day his Collection was rebuilt: plays before it are not known
WINDOWS = {"10": 10, "30": 30, "all": None}
RECENT, BEFORE = 10, 20          # H4: the last 10 sessions against the 20 before them
MOST_TRENDS = 15                 # H4: fifteen of each at most
TOP_GENRES = 12                  # H6: the top twelve, then "Other"
BAND = 5                         # H6: tempo bands of five
NO_GENRE, OTHER, NO_TEMPO = "No genre", "Other", "No tempo"

NOTE = ("Rekordbox has your play history since June 2026 only. A session's date is the day its USB stick "
        "was read into Rekordbox, not the night you played it.")
NOT_PLAYED_NOTE = ("Only music you got on or after 21 June 2026 is listed. Plays from before then are not known, "
                   "so older music is left out.")
WINDOW_WORDS = "Choose the last 10 sessions, the last 30 sessions, or everything."


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


# --- H1, H2: sessions and windows -----------------------------------------------------------------
def sessions(pf: PlayFacts) -> list[HistoryList]:
    """H1: the history lists that have entries, oldest first (by date, then the number in brackets)."""
    return [h for h in pf.lists if h.items]


def empty_lists(pf: PlayFacts) -> int:
    return sum(1 for h in pf.lists if not h.items)


def empty_note(n: int) -> str | None:
    """H1: said once, with why."""
    if not n:
        return None
    if n == 1:
        return ("Rekordbox also has 1 empty history list. The tracks it listed are no longer in your Collection "
                "(it was rebuilt in June 2026), so it is not counted as a session.")
    return (f"Rekordbox also has {n:,} empty history lists. The tracks they listed are no longer in your "
            "Collection (it was rebuilt in June 2026), so they are not counted as sessions.")


def window(all_sessions: list[HistoryList], which: str) -> list[HistoryList]:
    """The last 10 sessions, the last 30, or every one (H2). Raises KeyError for another word."""
    n = WINDOWS[which]
    return list(all_sessions) if n is None else list(all_sessions[-n:])


def window_label(which: str, have: int) -> str:
    n = WINDOWS[which]
    if n is None:
        return f"Everything ({plural(have, 'session')})"
    if have < n:
        return f"Last {n} sessions (you have {have})"
    return f"Last {n} sessions"


# --- shared -----------------------------------------------------------------------------------
def track(rec: Recording) -> dict:
    """A recording as the page shows it: through its shown entry (P2)."""
    e = rec.entry
    return {"id": e.id, "title": e.title or _file_name(e), "artist": e.artist, "genre": rec.genre,
            "tempo": e.tempo, "key": e.key, "length": e.length, "counter": rec.plays,
            "copies": len(rec.entries)}


def _file_name(e: PlayEntry) -> str:
    return e.path.rsplit("/", 1)[-1]


def _plays(pf: PlayFacts, sess: list[HistoryList]) -> tuple[Counter, dict[str, set]]:
    """Plays per recording over ``sess``, and the sessions each was in."""
    f = pf.folded()
    plays: Counter = Counter()
    where: dict[str, set] = {}
    for h in sess:
        for eid in h.items:
            rid = f.of.get(eid)
            if rid is None:
                continue
            plays[rid] += 1
            where.setdefault(rid, set()).add(h.id)
    return plays, where


def _sort_title(rec: Recording) -> str:
    return (rec.entry.title or "").casefold()


# --- H3: most played --------------------------------------------------------------------------
def most_played(pf: PlayFacts, sess: list[HistoryList], limit: int = 50) -> list[dict]:
    """Per recording: plays in the window, the sessions it was in, its all-time counter,
    genre, tempo and key. Sorted by plays in the window, then the counter."""
    f = pf.folded()
    plays, where = _plays(pf, sess)
    recs = [f.recordings[rid] for rid in plays]
    recs.sort(key=lambda r: (-plays[r.id], -r.plays, _sort_title(r), r.id))
    return [{**track(r), "plays": plays[r.id], "sessions": len(where[r.id])} for r in recs[:limit]]


# --- H4: risers and fallers -------------------------------------------------------------------
def trends(pf: PlayFacts, all_sessions: list[HistoryList]) -> dict:
    """The last 10 sessions against the 20 before them. A riser was played in at least
    two of the last 10 and at least twice as often per session as before; a faller was
    played in at least three of the 20 before and in none of the last 10."""
    have = len(all_sessions)
    need = RECENT + BEFORE
    if have < need:
        more = need - have
        return {"risers": [], "fallers": [], "needed": more,
                "message": (f"Risers and fallers compare your last {RECENT} sessions with the {BEFORE} before "
                            f"them. You have {plural(have, 'session')} so far, so "
                            f"{plural(more, 'more is', 'more are')} needed.")}
    recent, before = all_sessions[-RECENT:], all_sessions[-need:-RECENT]
    f = pf.folded()
    rp, rw = _plays(pf, recent)
    bp, bw = _plays(pf, before)
    risers, fallers = [], []
    for rid, n in rp.items():
        b = bp.get(rid, 0)
        if len(rw[rid]) >= 2 and n * len(before) >= 2 * b * len(recent):
            risers.append(rid)
    for rid, b in bp.items():
        if len(bw[rid]) >= 3 and rid not in rp:
            fallers.append(rid)

    def row(rid):
        r = f.recordings[rid]
        return {**track(r), "recent_plays": rp.get(rid, 0), "recent_sessions": len(rw.get(rid, ())),
                "before_plays": bp.get(rid, 0), "before_sessions": len(bw.get(rid, ()))}

    risers.sort(key=lambda rid: (-len(rw[rid]), -rp[rid], bp.get(rid, 0), -f.recordings[rid].plays,
                                 _sort_title(f.recordings[rid]), rid))
    fallers.sort(key=lambda rid: (-len(bw[rid]), -bp[rid], -f.recordings[rid].plays,
                                  _sort_title(f.recordings[rid]), rid))
    return {"risers": [row(r) for r in risers[:MOST_TRENDS]], "fallers": [row(r) for r in fallers[:MOST_TRENDS]],
            "needed": 0, "message": None}


# --- H5: sessions -----------------------------------------------------------------------------
def _shown(pf: PlayFacts, eid: str) -> tuple[PlayEntry, str | None] | None:
    """The entry a history entry is shown through, with its genre (P2c)."""
    rec = pf.folded().recording(eid)
    if rec is not None:
        return rec.entry, rec.genre
    e = pf.entries.get(eid)
    return (e, e.genre) if e is not None else None


def session_rows(pf: PlayFacts, sess: list[HistoryList]) -> list[dict]:
    """Newest first: the date read in, the number of tracks, the tempo range, the top three genres."""
    out = []
    for h in reversed(sess):
        shown = [x for x in (_shown(pf, i) for i in h.items) if x is not None]
        tempos = [e.tempo for e, _g in shown if e.tempo]
        genres = Counter(g for _e, g in shown if g)
        top = sorted(genres.items(), key=lambda kv: (-kv[1], kv[0].casefold()))[:3]
        out.append({"id": h.id, "name": h.name, "date": h.date, "tracks": len(h.items),
                    "tempo_low": min(tempos) if tempos else None, "tempo_high": max(tempos) if tempos else None,
                    "genres": [g for g, _n in top]})
    return out


def session_detail(pf: PlayFacts, hid: str) -> dict | None:
    """One session's tracks in the order they were played, with tempo and key."""
    h = next((x for x in pf.lists if x.id == str(hid) and x.items), None)
    if h is None:
        return None
    f = pf.folded()
    rows = []
    for n, eid in enumerate(h.items, 1):
        rec = f.recording(eid)
        if rec is None:
            continue
        rows.append({"n": n, **track(rec)})
    return {"id": h.id, "name": h.name, "date": h.date, "tracks": rows}


# --- H6: the mix ------------------------------------------------------------------------------
def _share(n: int, total: int) -> float:
    return round(100.0 * n / total, 1) if total else 0.0


def mix(pf: PlayFacts, sess: list[HistoryList]) -> dict:
    """The share of plays per genre (the top twelve, then Other) and plays per tempo band of five."""
    genres: Counter = Counter()
    bands: Counter = Counter()
    no_genre = no_tempo = total = 0
    for h in sess:
        for eid in h.items:
            x = _shown(pf, eid)
            if x is None:
                continue
            e, genre = x
            total += 1
            if genre:
                genres[genre] += 1
            else:
                no_genre += 1
            if e.tempo:
                bands[int(math.floor(e.tempo / BAND)) * BAND] += 1
            else:
                no_tempo += 1
    ranked = sorted(genres.items(), key=lambda kv: (-kv[1], kv[0].casefold()))
    g_rows = [{"name": g, "plays": n, "share": _share(n, total)} for g, n in ranked[:TOP_GENRES]]
    rest = sum(n for _g, n in ranked[TOP_GENRES:])
    if rest:
        g_rows.append({"name": OTHER, "plays": rest, "share": _share(rest, total),
                       "genres": len(ranked) - TOP_GENRES})
    if no_genre:
        g_rows.append({"name": NO_GENRE, "plays": no_genre, "share": _share(no_genre, total)})
    t_rows = []
    if bands:
        for b in range(min(bands), max(bands) + BAND, BAND):
            t_rows.append({"name": f"{b}–{b + BAND - 1}", "low": b, "plays": bands.get(b, 0),
                           "share": _share(bands.get(b, 0), total)})
    if no_tempo:
        t_rows.append({"name": NO_TEMPO, "low": None, "plays": no_tempo, "share": _share(no_tempo, total)})
    return {"total": total, "genres": g_rows, "tempos": t_rows}


# --- H7: not played yet -----------------------------------------------------------------------
def not_played(pf: PlayFacts, *, since: str = COLLECTION_START, per_group: int = 100) -> dict:
    """Recordings none of whose entries has a play (a counter of zero and no history), any of
    whose entries is inside the library (P2b), that he got on or after ``since`` (the shown
    entry's own date; the date added when that is missing). Newest first, grouped by genre."""
    f = pf.folded()
    picked = [r for r in f.recordings.values()
              if r.plays == 0 and r.history == 0 and (r.entry.got or "") >= since
              and any(pf.entries[i].place == LIBRARY for i in r.entries)]
    groups: dict[str, list[Recording]] = {}
    for r in picked:
        groups.setdefault(r.genre or NO_GENRE, []).append(r)
    out = []
    for g, recs in groups.items():
        recs.sort(key=lambda r: (_neg_date(r.entry.got), _sort_title(r), r.id))
        out.append({"genre": g, "count": len(recs), "newest": recs[0].entry.got,
                    "tracks": [{**track(r), "got": r.entry.got} for r in recs[:per_group]],
                    "more": max(0, len(recs) - per_group)})
    out.sort(key=lambda d: (d["genre"] == NO_GENRE, -d["count"], d["genre"].casefold()))
    return {"count": len(picked), "groups": out, "since": since, "note": NOT_PLAYED_NOTE}


def _neg_date(d: str | None) -> tuple:
    """Newest first for YYYY-MM-DD strings."""
    return tuple(-ord(c) for c in (d or ""))
