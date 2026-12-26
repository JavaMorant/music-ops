"""The Sets page's routes (rulings S1 to S9, P3, P4).

Proposing reads the window's snapshot facts only, so it works with the library drive
away (P4, G12); writing needs the drive (its runs folder) and a closed Rekordbox, and asks
the same shared status as every apply (``filing.guard_now``: the first-run latch, G14,
then the writer's guard, G7) on the route and again in its job. Every
route sits behind the one Host and Origin guard (G3). The old set builder's page and
routes are closed in the window (P3): nothing here reads a USB stick or writes outside
the app's own folder and the library's runs folder.
"""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from . import sets as S
from . import filing
from . import setwrite as W
from .jobs import JobBusy
from .olddoors import close_old_door
from .playfacts import fold_title

SETPLAN_CLOSED = ("The old set builder has closed because it read your files' tags and your USB sticks and saved "
                  "its plans outside the app: sets are made on the Sets page now, from what Rekordbox knows.")
SEARCH_LIMIT = 25
MUST_MAX = 30


class NewSet(BaseModel):
    name: str | None = None


class Inputs(BaseModel):
    name: str | None = None
    minutes: int | None = None
    minutes_each: float | None = None  # checked in the route, so that a refusal is a sentence (S9)
    crowd: str | None = None
    genres: list[tuple[str, float]] | None = None
    must: list[str] | None = None
    dial: int | None = None


class Propose(BaseModel):
    again: bool = False


class PlaceChange(BaseModel):
    entry: str
    locked: bool = True
    to: str | None = None


def _refuse(exc: S.SetError):
    raise HTTPException(409, str(exc))


def install_sets(app: FastAPI, ctx) -> None:
    close_old_door(app, page="/setplan.html", api_prefix="/api/setplan", sentence=SETPLAN_CLOSED,
                   new_page="/sets.html", new_label="Sets")
    store, cache = S.SetStore(ctx.home), S.PoolCache()
    app.state.sets = store

    def pool_or_problem(must=()):
        try:
            return cache.get(ctx, must=must), None
        except S.SetError as exc:
            return None, str(exc)

    def draft(draft_id: str) -> S.Draft:
        d = store.get(draft_id)
        if d is None:
            raise HTTPException(404, "That set is not here any more. Reload the page.")
        return d

    def not_busy(draft_id: str) -> None:
        if draft_id in store.busy:
            raise HTTPException(409, S.BUSY)

    def full_view(d: S.Draft) -> dict:
        W.check_mark(ctx, store, d)  # S8: a mark is read from its run's record before any view of the draft
        pool, problem = pool_or_problem(d.must)
        pf = getattr(ctx.facts.facts, "play", None) if pool is not None else None
        v = S.view(d, pool, pf=pf, problem=problem)
        v["written_state"] = W.written_state(ctx, d)
        v["busy"] = d.id in store.busy
        return v

    @app.get("/api/sets")
    def sets_overview() -> dict:
        pool, problem = pool_or_problem()
        job = ctx.jobs.current()
        for d in store.all():  # S8.5: the list's "written" agrees with the draft's own view
            W.check_mark(ctx, store, d)
        return {
            "state": "ready" if pool is not None else "none", "message": problem,
            "genres": [g.name for g in pool.genres] if pool is not None else [],
            "crowds": [{"key": k, "label": label, "help": S.CROWD_HELP[k]} for k, label, _a in S.CROWDS],
            "drafts": [{"id": d.id, "name": d.name, "updated": d.updated, "tracks": len(d.places),
                        "written": bool(d.written)} for d in store.all()],
            "problems": list(store.problems),
            "job": job.to_dict() if job and job.kind in ("propose-set", "write-set") else None,
            "limits": {"minutes": [S.MIN_MINUTES, S.MAX_MINUTES], "must": MUST_MAX, "each": list(S.MINUTES_EACH)},
        }

    @app.post("/api/sets")
    def sets_new(req: NewSet) -> dict:
        return full_view(store.new(req.name))

    @app.get("/api/sets/search")
    def sets_search(q: str = "") -> dict:
        """Must-plays: a search over the Collection, one row per recording (P2)."""
        words = fold_title(q).split()
        if not words:
            return {"results": []}
        pool, problem = pool_or_problem()
        if pool is None:
            raise HTTPException(409, problem)
        pf = ctx.facts.facts.play
        out = []
        for rec in pf.folded().recordings.values():
            e = rec.entry
            text = fold_title(f"{e.artist or ''} {e.title or ''} {e.path.rsplit('/', 1)[-1]}")
            if all(w in text for w in words):
                c = pool.candidate(e.id)
                why = None if c is not None else pool.why.get(rec.id)
                if why == S.SP.LENGTH:  # a must-play is never left out for its length
                    why = pool.after_length.get(rec.id)
                out.append({"id": e.id, "title": e.title or e.path.rsplit("/", 1)[-1], "artist": e.artist or "",
                            "tempo": e.tempo, "key": e.key, "genre": c.genre if c is not None else (rec.genre or ""),
                            "length": e.length or None, "plays": rec.plays,
                            "problem": S.SP.reason_words(why, n=1) if why else None})
        out.sort(key=lambda r: (r["problem"] is not None, -(r["plays"] or 0), (r["artist"] or "").casefold()))
        return {"results": out[:SEARCH_LIMIT]}

    @app.get("/api/sets/{draft_id}")
    def sets_one(draft_id: str) -> dict:
        return full_view(draft(draft_id))

    @app.put("/api/sets/{draft_id}")
    def sets_inputs(draft_id: str, req: Inputs) -> dict:
        not_busy(draft_id)
        with store.lock:
            d = draft(draft_id)
            if req.name is not None:
                name = S.clean_name(req.name)
                if not name:
                    raise HTTPException(400, "Give the set a name.")
                if len(name) > S.NAME_MAX:
                    raise HTTPException(400, f"Keep the name under {S.NAME_MAX} characters.")
                if store.name_taken(name, but=d.id):
                    raise HTTPException(409, f'You already have a set named "{name}". Choose another name.')
                d.name = name
            if req.minutes is not None:
                if not S.MIN_MINUTES <= req.minutes <= S.MAX_MINUTES:
                    raise HTTPException(400, f"The length must be between {S.MIN_MINUTES} and {S.MAX_MINUTES} "
                                             "minutes.")
                d.minutes = req.minutes
            if req.minutes_each is not None:  # minutes of each track (after the first run, S9)
                each = S.each_in_list(req.minutes_each)
                if each is None:
                    raise HTTPException(400, "The minutes of each track must be 1, 1.5, 2 or 3.")
                d.minutes_each = each
            if req.crowd is not None:
                if req.crowd not in S.CROWD_ARC:
                    raise HTTPException(400, "Choose one of the five crowds.")
                d.crowd = req.crowd
            if req.genres is not None:
                pool, problem = pool_or_problem()
                names = {g.name for g in pool.genres} if pool is not None else set()
                seen, genres = set(), []
                for g, share in req.genres:
                    if g not in names:
                        raise HTTPException(400, f'"{g}" is not one of your genres. Reload the page.')
                    if g in seen or not 0 <= share <= 100:
                        raise HTTPException(400, "Give each genre once, with a share from 0 to 100.")
                    seen.add(g)
                    genres.append([g, round(float(share))])
                d.genres = genres
            if req.must is not None:
                must = list(dict.fromkeys(str(m) for m in req.must))
                if len(must) > MUST_MAX:
                    raise HTTPException(400, f"Choose at most {MUST_MAX} must-plays.")
                facts = ctx.facts.current()
                pf = getattr(facts, "play", None)
                unknown = [m for m in must if pf is None or m not in pf.entries]
                if unknown:
                    raise HTTPException(400, "A must-play is not in your Rekordbox Collection any more. "
                                             "Reload the page.")
                d.must = must
                d.removed = [r for r in d.removed if r not in must]
            if req.dial is not None:
                d.dial = max(0, min(100, int(req.dial)))
            store.save(d)
        return full_view(d)

    @app.post("/api/sets/{draft_id}/propose")
    def sets_propose(draft_id: str, req: Propose) -> dict:
        draft(draft_id)
        with store.lock:
            not_busy(draft_id)
            pool, problem = pool_or_problem()
            if pool is None:
                raise HTTPException(409, problem)
            store.busy.add(draft_id)
        try:
            job = ctx.jobs.start("propose-set", "Propose a set",
                                 S.propose_job(ctx, store, cache, draft_id, again=req.again))
        except JobBusy as exc:
            store.busy.discard(draft_id)
            raise HTTPException(409, str(exc))
        return job.to_dict()

    def change(draft_id: str, fn) -> dict:
        not_busy(draft_id)
        with store.lock:
            d = draft(draft_id)
            try:
                fn(d)
            except S.SetError as exc:
                _refuse(exc)
            store.save(d)
        return full_view(d)

    def _pool_for(d):
        pool, problem = pool_or_problem(d.must)
        if pool is None:
            raise HTTPException(409, problem)
        return pool

    @app.get("/api/sets/{draft_id}/places/{place}/choices")
    def sets_choices(draft_id: str, place: int, entry: str) -> dict:
        d = draft(draft_id)
        try:
            return {"choices": S.alternates(d, _pool_for(d), place, entry)}
        except S.SetError as exc:
            _refuse(exc)

    @app.post("/api/sets/{draft_id}/places/{place}/swap")
    def sets_swap(draft_id: str, place: int, req: PlaceChange) -> dict:
        d = draft(draft_id)
        pool = _pool_for(d)
        return change(draft_id, lambda d: S.swap(d, pool, place, req.entry, req.to or ""))

    @app.post("/api/sets/{draft_id}/places/{place}/lock")
    def sets_lock(draft_id: str, place: int, req: PlaceChange) -> dict:
        return change(draft_id, lambda d: S.lock(d, place, req.entry, req.locked))

    @app.post("/api/sets/{draft_id}/places/{place}/remove")
    def sets_remove(draft_id: str, place: int, req: PlaceChange) -> dict:
        return change(draft_id, lambda d: S.remove(d, place, req.entry))

    @app.get("/api/sets/{draft_id}/write")
    def sets_write_check(draft_id: str) -> dict:
        """S7: everything the write button needs, the guard included ("Check again")."""
        d = draft(draft_id)
        W.check_mark(ctx, store, d)
        pool, _problem = pool_or_problem(d.must)
        return W.write_view(ctx, d, pool)

    def _changes_on() -> None:  # G14: the shared status's latch, before anything else
        filing.refuse_while_latched(ctx)

    @app.post("/api/sets/{draft_id}/write", dependencies=[Depends(_changes_on)])
    def sets_write(draft_id: str) -> dict:
        d = draft(draft_id)
        W.check_mark(ctx, store, d)
        pool, problem = pool_or_problem(d.must)
        if pool is None:
            raise HTTPException(409, problem)
        view = W.write_view(ctx, d, pool)
        if not view["enabled"]:
            raise HTTPException(409, view["message"])
        lock = app.state.librarian.apply_lock
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Another change is being applied. Wait for it to finish, then try again.")
        with store.lock:
            if draft_id in store.busy:
                lock.release()
                raise HTTPException(409, S.BUSY)
            store.busy.add(draft_id)
        try:
            job = ctx.jobs.start("write-set", "Write the set into Rekordbox",
                                 W.write_job(ctx, store, cache, draft_id, lock))
        except JobBusy as exc:
            lock.release()
            store.busy.discard(draft_id)
            raise HTTPException(409, str(exc))
        return job.to_dict()

