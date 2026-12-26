"""The Sets page: what he gives, the proposal, changing it, and the drafts (rulings S3 to S6, S8).

A draft holds what he gave (a name, a length, the minutes of each track, the crowd,
his genres in order with a share each, must-plays by entry ID, one dial from
favourites to fresh) and the proposal (the places in order, each an entry ID, locked
or not). It is kept in memory and as a small file under Application Support
(``sets/<name>.json``), so a restart loses nothing; it is only the app's own note, and
nothing in Rekordbox or the library changes because of it (S6).

Proposing runs the existing engine (``setplan.search``) over the pool of
``setpool`` as a job with progress that can be cancelled (S8). Locks and must-plays
are kept by entry ID; proposing again keeps the locked tracks where they are and
changes the rest; swapping changes one place only; removing a track keeps it out of
the next proposals of that draft (S5). Every sentence is plain (G10).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import uuid4

from .. import camelot
from ..setplan.score import anchor_affinity, score_slot
from ..setplan.search import build_set, fits, slot_ctx, song_clash, song_marks
from ..setplan.spec import GigSpec
from . import setpool as SP
from .settings import support_dir

# S3: the crowd picks the engine's energy shape. The page never says the engine's own words.
CROWDS = [("warmup", "Warm-up", "warmup"), ("build", "Build", "build"), ("peak", "Peak time", "peak"),
          ("closing", "Closing", "closing"), ("twopeaks", "Two peaks", "journey")]
CROWD_ARC = {k: arc for k, _label, arc in CROWDS}
CROWD_WORDS = {k: label for k, label, _arc in CROWDS}
CROWD_HELP = {"warmup": "starts low and stays easy", "build": "starts low and climbs all the way",
              "peak": "up fast and kept high", "closing": "starts high and winds down",
              "twopeaks": "up, a breather in the middle, up again"}
MIN_MINUTES, MAX_MINUTES = 15, 360
# Minutes of each track (after the first run, S9): the values he can choose, and where a new set starts.
# A saved set without one of these values is read as 3, whatever a new set starts at (Draft.from_dict).
MINUTES_EACH = (1, 1.5, 2, 3)
NEW_SET_EACH = 2
BEAM = 4
SWAP_CHOICES = 5
NAME_MAX = 80

NO_FACTS = ("Rekordbox's library could not be read just now, so no set can be proposed. Press Refresh on the "
            "Home page, then try again.")
NO_PLAYS = ("What Rekordbox knows about your tracks could not be read just now. Press Refresh on the Home page, "
            "then try again.")
NO_REKORDBOX = "No Rekordbox library was found on this Mac, so the Sets page has nothing to choose from."
CHANGED = "The set has changed since the page showed it. Reload the page, then try again."
BUSY = "A set is being proposed. Wait for it to finish (or cancel it), then try again."


class SetError(Exception):
    """A refusal with a plain sentence (the routes answer 409 with it)."""


# --- the draft ----------------------------------------------------------------------------------
def each_in_list(value) -> float | None:
    """The value of ``MINUTES_EACH`` that ``value`` is (S9), or None when it is none of them."""
    return next((m for m in MINUTES_EACH if type(value) in (int, float) and value == m), None)


@dataclass
class Draft:
    id: str
    name: str
    minutes: int = 60
    minutes_each: float = 3                         # minutes of each track (after the first run, S9)
    crowd: str = "peak"
    genres: list = field(default_factory=list)      # [[genre name, share in per cent], ...] in his order
    must: list = field(default_factory=list)        # must-play entry IDs
    dial: int = 30                                  # 0 = favourites ... 100 = fresh
    places: list = field(default_factory=list)      # [{"id": entry ID, "locked": bool, "must": bool}]
    removed: list = field(default_factory=list)     # entry IDs he took out: kept out of the next proposals
    seen: list = field(default_factory=list)        # entry IDs proposed before (propose again avoids them)
    notes: list = field(default_factory=list)       # what the last proposal could not do
    seed: int = 0
    proposed: float | None = None
    written: dict | None = None                     # the last write: run id, playlist, where
    # the mark (after the check of the four rulings, S8): the run writing it now, saved before the
    # engine is called (run id, playlist, where, when); off once that run's outcome is known
    writing: dict | None = None
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {"version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, d: dict) -> Draft:
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        known["minutes_each"] = each_in_list(d.get("minutes_each")) or 3  # S9: not there, or not in the list
        return cls(**known)


def file_name(name: str) -> str:
    """The draft's file name: its own name made safe for a file (S6)."""
    s = unicodedata.normalize("NFC", name or "")
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")
    s = re.sub(r"[/:\\]", "-", s).strip().lstrip(".").strip()
    return (s[:NAME_MAX] or "set") + ".json"


def clean_name(name) -> str:
    s = " ".join(unicodedata.normalize("NFC", str(name or "")).split())
    return "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")


class SetStore:
    """The drafts, in memory and under Application Support (``sets/<name>.json``)."""

    def __init__(self, home: Path) -> None:
        self.dir = support_dir(home) / "sets"
        self.lock = threading.RLock()
        self.drafts: dict[str, Draft] = {}
        self.files: dict[str, Path] = {}
        self.busy: set[str] = set()      # drafts a job is working on
        self.problems: list[str] = []
        self.unreadable: set[str] = set()  # file names (case folded) of saved sets that could not be read
        self._loaded = False

    def load(self) -> None:
        with self.lock:
            if self._loaded:
                return
            self._loaded = True
            if not self.dir.is_dir():
                return
            for p in sorted(self.dir.glob("*.json")):
                try:
                    d = Draft.from_dict(json.loads(p.read_text(encoding="utf-8")))
                except (OSError, ValueError, TypeError) as exc:
                    self.problems.append(f"The saved set {p.name} could not be read ({type(exc).__name__}); "
                                         "it was left as it is.")
                    self.unreadable.add(p.name.casefold())
                    continue
                self.drafts[d.id] = d
                self.files[d.id] = p

    def all(self) -> list[Draft]:
        self.load()
        return sorted(self.drafts.values(), key=lambda d: d.updated, reverse=True)

    def get(self, draft_id: str) -> Draft | None:
        self.load()
        return self.drafts.get(str(draft_id))

    def name_taken(self, name: str, *, but: str | None = None) -> bool:
        """Another set has this name, or a saved set that could not be read has its file name."""
        self.load()
        key = file_name(name).casefold()
        return key in self.unreadable or any(file_name(d.name).casefold() == key
                                             for d in self.drafts.values() if d.id != but)

    def new(self, name: str | None = None) -> Draft:
        with self.lock:
            self.load()
            base = clean_name(name) or time.strftime("Set %d %b")
            pick, n = base, 2
            while self.name_taken(pick):
                pick, n = f"{base} ({n})", n + 1
            d = Draft(id=uuid4().hex[:10], name=pick, minutes_each=NEW_SET_EACH)
            self.drafts[d.id] = d
            self.save(d)
            return d

    def save(self, d: Draft) -> Path:
        """Write the draft atomically; a renamed draft's file is renamed (never deleted)."""
        with self.lock:
            d.updated = time.time()
            self.dir.mkdir(parents=True, exist_ok=True)
            target = self.dir / file_name(d.name)
            old = self.files.get(d.id)
            if target.name.casefold() != (old.name.casefold() if old is not None else None) and (
                    target.name.casefold() in self.unreadable or self.name_taken(d.name, but=d.id)):
                raise SetError(f'You already have a set named "{d.name}". Choose another name.')
            if old is not None and old != target and old.exists() and not target.exists():
                os.replace(old, target)
            tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(d.to_dict(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, target)
            self.files[d.id] = target
            return target


# --- the pool for a draft -----------------------------------------------------------------------
class PoolCache:
    """One pool per Rekordbox read, library and source folders, built once without
    must-plays; a set's must-plays are put on top of it (``setpool.with_must``), so moving
    between routes with and without must-plays never builds it again."""

    KEEP = 8  # pools with must-plays kept at once

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.key = None
        self.pool: SP.Pool | None = None
        self.musts: dict[tuple, SP.Pool] = {}

    def get(self, ctx, must=()) -> SP.Pool:
        facts = ctx.facts.current()
        if facts is None:
            st = ctx.facts.status()
            raise SetError(NO_REKORDBOX if not st["found"] else NO_FACTS)
        pf = getattr(facts, "play", None)
        if pf is None:
            raise SetError(NO_PLAYS)
        key = (id(facts), facts.read_at, str(ctx.library), tuple(str(s) for s in ctx.settings.sources),
               ctx.settings.genre_folder)
        mkey = tuple(sorted({str(m) for m in must}))
        with self.lock:
            if self.key != key or self.pool is None:
                genres, _note = SP.his_set_genres(facts, ctx.settings.genre_folder, ctx.library,
                                                  [e.path for e in pf.entries.values()])
                self.pool = SP.build_pool(pf, facts, library=ctx.library, sources=ctx.settings.sources,
                                          genres=genres)
                self.key, self.musts = key, {}
            if not mkey:
                return self.pool
            got = self.musts.get(mkey)
            if got is None:
                if len(self.musts) >= self.KEEP:
                    self.musts.clear()
                got = self.musts[mkey] = SP.with_must(self.pool, mkey)
            return got


# --- the words (G10) ----------------------------------------------------------------------------
def key_words(a, b) -> str:
    """How the key moves from the track before, as a DJ says it."""
    if a is None or b is None:
        return "no key to compare"
    if a == b:
        return "same key"
    (na, la), (nb, lb) = a, b
    up = (nb - na) % 12
    if la == lb and up == 1:
        return "one key up"
    if la == lb and up == 11:
        return "one key down"
    if la == lb and up == 2:
        return "two keys up, a lift"
    if na == nb:
        return "to the relative major" if lb == "B" else "to the relative minor"
    if up in (1, 11):
        return "a close key"
    return "keys clash: mix it short"


def tempo_words(a: float | None, b: float | None) -> str:
    if a is None or b is None:
        return "no tempo to compare"
    m = min((1.0, 2.0, 0.5), key=lambda k: abs(a * k - b))
    if m == 2.0 and abs(a * 2 - b) < abs(a - b):
        return "double time"
    if m == 0.5 and abs(a / 2 - b) < abs(a - b):
        return "half time"
    d = round(b - a)
    return "same tempo" if d == 0 else f"{d} faster" if d > 0 else f"{-d} slower"


def follow_words(prev, cand, follows: dict) -> str:
    """Why a track follows the one before (S4): "same key, 2 faster"."""
    if prev is None:
        return "opens the set"
    words = f"{key_words(prev.camelot, cand.camelot)}, {tempo_words(prev.bpm, cand.bpm)}"
    n = (follows.get(prev.norm_key) or {}).get(cand.norm_key, 0)
    if n:
        words += f"; you played it straight after that one {n} time{'s' if n != 1 else ''}"
    return words


def _mins(seconds: float) -> str:
    t = int(round(seconds))
    h, m = divmod(t // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def track_words(c) -> str:
    return f"{c.artist} – {c.title}" if c.artist else c.title


# --- proposing (S5, S8) ------------------------------------------------------------------------
def spec_of(d: Draft) -> GigSpec:
    total = sum(max(0.0, float(s)) for _g, s in d.genres) or 0.0
    journey = [(g, float(s) / total) for g, s in d.genres if float(s) > 0] if total else []
    return GigSpec(minutes=int(d.minutes), tracks_per_hour=int(60 / d.minutes_each), journey=journey,
                   arc=CROWD_ARC.get(d.crowd, "peak"), freshness=max(0, min(100, int(d.dial))) / 100.0,
                   seed=d.seed or None)


def _title_of(pool: SP.Pool, pf, entry_id: str) -> str:
    c = pool.candidate(entry_id)
    if c is not None:
        return track_words(c)
    e = pf.entries.get(str(entry_id)) if pf is not None else None
    if e is not None:
        return f"{e.artist} – {e.title}" if e.artist and e.title else (e.title or Path(e.path).name)
    return "A track"


def propose(d: Draft, pool: SP.Pool, *, again: bool, step=None, pf=None) -> dict:
    """Propose the set for draft ``d`` (changed in place). With ``again`` the locked
    tracks keep their places and the tracks proposed before are avoided while the
    pool allows. Returns what it did, in counts."""
    spec = spec_of(d)
    n = spec.n_slots()
    pinned: dict[int, str] = {}
    locked_gone = []
    for i, p in enumerate(d.places):
        c = pool.candidate(p["id"]) if p.get("locked") else None
        if c is not None:
            pinned[i] = c.entry_id
        elif p.get("locked"):
            locked_gone.append(p["id"])
    must = []
    for m in d.must:
        c = pool.candidate(m)
        if c is not None and c.entry_id not in must:
            must.append(c.entry_id)
    fixed = set(pinned.values()) | set(must)
    removed = {id(c) for c in (pool.candidate(x) for x in d.removed) if c is not None}
    chosen = {g for g, s in d.genres if float(s) > 0}
    cands = [c for c in pool.candidates
             if c.entry_id in fixed or (id(c) not in removed and (not chosen or c.genres & chosen))]
    # Proposing again: a track proposed before takes a place only when nothing new fits it.
    seen = {c.entry_id for c in (pool.candidate(x) for x in d.seen) if c is not None} - fixed if again else set()
    if seen and all(c.entry_id in seen or c.entry_id in fixed for c in cands):
        seen, d.seen = set(), []  # every track has had its turn: start over
    plan = build_set(cands, spec, pool.follows, beam_width=BEAM, pinned=pinned, must=must, step=step,
                     prefer_not=seen)
    d.places = [{"id": s.candidate.entry_id, "locked": s.kind == "locked", "must": s.kind == "must-play"}
                for s in plan.slots]
    d.seen = sorted(set(d.seen) | {p["id"] for p in d.places if not p["locked"] and not p["must"]})
    notes = []
    for p in locked_gone:
        rec = pf.folded().of.get(str(p)) if pf is not None else None
        why = pool.why.get(rec or "", SP.GONE)
        notes.append(f"Locked track {_title_of(pool, pf, p)} cannot be used now: {SP.reason_words(why, n=1)}. "
                     "Another track took its place.")
    for m in d.must:
        why = pool.must_missing.get(str(m))
        if why:
            notes.append(f"Must-play {_title_of(pool, pf, m)} cannot be in a set: {SP.reason_words(why, n=1)}.")
    placed = {p["id"] for p in d.places}
    for u in plan.unmatched:
        c = pool.candidate(u)
        if c is None:
            continue
        if c.entry_id in pinned.values():
            if c.entry_id not in placed:  # S9: a locked must-play can be in the set all the same
                notes.append(f"Locked track {track_words(c)} did not fit in a set of {n} tracks, so it is out.")
        else:
            notes.append(f"Must-play {track_words(c)} did not fit: there are more must-plays and locked tracks "
                         "than places.")
    for g, share in d.genres:
        if float(share) <= 0:
            continue
        have = sum(1 for c in pool.candidates if g in c.genres and id(c) not in removed)
        need = round(n * float(share) / max(1.0, sum(float(s) for _g, s in d.genres)))
        if have < need:
            notes.append(f"{g}: only {have} track{'s' if have != 1 else ''} can be used, for about {need} places.")
    if len(plan.slots) < n:
        notes.append(f"The set has {len(plan.slots)} tracks, not {n}: not enough tracks fit what you asked for.")
    d.notes = notes
    d.proposed = time.time()
    return {"tracks": len(plan.slots), "asked": n}


def _set_cands(d: Draft, pool: SP.Pool) -> list:
    return [pool.candidate(p["id"]) for p in d.places]


def view(d: Draft, pool: SP.Pool | None, *, pf=None, problem: str | None = None) -> dict:
    """The draft as the page shows it (S3, S4)."""
    rows, total, prev = [], 0.0, None
    cands = _set_cands(d, pool) if pool is not None else [None] * len(d.places)
    for i, (p, c) in enumerate(zip(d.places, cands)):
        if c is None:
            title = _title_of(pool, pf, p["id"]) if pool is not None else "A track"
            rec = pf.folded().of.get(str(p["id"])) if pf is not None else None
            why = pool.why.get(rec or "", SP.GONE) if pool is not None else SP.GONE
            rows.append({"place": i + 1, "id": p["id"], "title": title, "artist": "", "tempo": None, "key": None,
                         "genre": "", "length": None, "plays": None, "locked": bool(p.get("locked")),
                         "must": bool(p.get("must")), "why": "",
                         "problem": f"This track cannot be used now: {SP.reason_words(why, n=1)}. Swap or remove it."})
            prev = None
            continue
        total += c.length_s or 0
        rows.append({"place": i + 1, "id": c.entry_id, "title": c.title, "artist": c.artist, "tempo": c.bpm,
                     "key": c.key_name, "genre": c.genre, "length": c.length_s, "plays": c.plays,
                     "locked": bool(p.get("locked")), "must": bool(p.get("must")),
                     "why": follow_words(prev, c, pool.follows), "problem": None})
        prev = c
    n = len(rows)
    out = {"id": d.id, "name": d.name, "minutes": d.minutes, "minutes_each": d.minutes_each,
           "crowd": d.crowd, "genres": d.genres,
           "must": [{"id": m, "title": _title_of(pool, pf, m) if pool is not None else m} for m in d.must],
           "dial": d.dial, "rows": rows, "notes": list(d.notes), "proposed": d.proposed, "written": d.written,
           "removed": len(d.removed), "problem": problem}
    if n:
        per = round(d.minutes / n, 1)
        per = int(per) if per == int(per) else per
        out["total"] = {"tracks": n, "seconds": total,
                        "words": (f"{n} track{'s' if n != 1 else ''} for {d.minutes} minutes: about {per} min of "
                                  f"each as you mix. Played in full they last {_mins(total)}.")}
    if pool is not None:
        out["left_out"] = pool.left_out_rows()
        out["pool"] = len(pool.candidates)
    return out


def _check(d: Draft, i: int, entry_id: str) -> dict:
    if not (0 <= i < len(d.places)) or str(d.places[i]["id"]) != str(entry_id):
        raise SetError(CHANGED)
    return d.places[i]


def lock(d: Draft, i: int, entry_id: str, locked: bool) -> None:
    _check(d, i, entry_id)["locked"] = bool(locked)


def remove(d: Draft, i: int, entry_id: str) -> None:
    p = _check(d, i, entry_id)
    d.places.pop(i)
    if str(p["id"]) not in d.removed:
        d.removed.append(str(p["id"]))
    d.must = [m for m in d.must if str(m) != str(p["id"])]


def alternates(d: Draft, pool: SP.Pool, i: int, entry_id: str, *, k: int = SWAP_CHOICES) -> list[dict]:
    """Five tracks that could take place ``i`` (S5): in that place's genre, not in the set,
    never a second version of a song in the set, never one he removed; best first."""
    _check(d, i, entry_id)
    cands = _set_cands(d, pool)
    spec = spec_of(d)
    n = len(d.places)
    others = [c for j, c in enumerate(cands) if j != i and c is not None]
    taken = {c.entry_id for c in others} | {str(entry_id)}
    songs = set().union(*(song_marks(c) for c in others))
    removed = {id(c) for c in (pool.candidate(x) for x in d.removed) if c is not None}
    prev = next((c for c in reversed(cands[:i]) if c is not None), None)
    nxt = next((c for c in cands[i + 1:] if c is not None), None)
    max_plays = max((c.plays for c in pool.candidates), default=1)
    recent = [c.artist.lower() for c in cands[max(0, i - 6):i] if c is not None and c.artist]
    ctx, block, _rising = slot_ctx(i, max(n, 2), pool.candidates, spec, pool.follows, {}, max_plays, recent)
    scored = []
    for c in pool.candidates:
        if c.entry_id in taken or id(c) in removed or song_clash(c, songs):
            continue
        if not fits(c, block, {}):
            continue
        s, _ = score_slot(c, prev, ctx)
        if nxt is not None:
            s += anchor_affinity(c, nxt, mode=spec.harmonic)
        scored.append((s, c))
    scored.sort(key=lambda r: (-r[0], r[1].entry_id))
    out = []
    for _s, c in scored[:k]:
        lead = f"; into the next: {key_words(c.camelot, nxt.camelot)}" if nxt is not None else ""
        out.append({"id": c.entry_id, "title": c.title, "artist": c.artist, "tempo": c.bpm, "key": c.key_name,
                    "genre": c.genre, "length": c.length_s, "plays": c.plays,
                    "why": follow_words(prev, c, pool.follows) + lead})
    return out


def swap(d: Draft, pool: SP.Pool, i: int, entry_id: str, to: str) -> None:
    """Put track ``to`` at place ``i``; only that place changes. The new track is locked,
    so proposing again keeps it."""
    choices = {a["id"] for a in alternates(d, pool, i, entry_id, k=len(pool.candidates))}
    c = pool.candidate(to)
    if c is None or c.entry_id not in choices:
        raise SetError("That track cannot go in this place now. Reload the page and choose again.")
    out = pool.candidate(entry_id)  # swapped out: no longer a must-play (by any of its entries)
    d.must = [m for m in d.must if str(m) != str(entry_id) and (out is None or pool.candidate(m) is not out)]
    d.places[i] = {"id": c.entry_id, "locked": True, "must": False}


def propose_job(ctx, store: SetStore, cache: PoolCache, draft_id: str, *, again: bool):
    """S8: proposing as a job, with progress, that can be cancelled between places. The
    draft changes only when the proposal is finished."""

    def run(h):
        try:
            h.progress(0, 0, "Reading what Rekordbox knows")
            with store.lock:
                d = store.get(draft_id)
                if d is None:
                    raise SetError("That set is not here any more. Reload the page.")
                work = Draft.from_dict(json.loads(json.dumps(d.to_dict())))
            pool = cache.get(ctx, must=work.must)
            h.check_cancel()
            pf = getattr(ctx.facts.facts, "play", None)
            n = spec_of(work).n_slots()
            done = propose(work, pool, again=again, pf=pf,
                           step=lambda i, t: (h.check_cancel(), h.progress(i, t, f"Choosing track {i + 1} of {t}")))
            h.check_cancel()
            with store.lock:
                d = store.get(draft_id)
                d.places, d.seen, d.notes, d.proposed = work.places, work.seen, work.notes, work.proposed
                store.save(d)
            h.progress(n, n, "Done")
            return {"draft": draft_id, **done}
        finally:
            with store.lock:
                store.busy.discard(draft_id)
    return run


__all__ = ["Draft", "SetStore", "PoolCache", "SetError", "CROWDS", "propose", "view", "lock", "remove",
           "alternates", "swap", "propose_job", "follow_words", "key_words", "tempo_words", "spec_of"]
