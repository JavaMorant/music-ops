"""The New music page's routes (N1 to N5 up to the preview; G5, G10, G12).

``install_newmusic(app, ctx)`` is called by ``routes.install``. Every route sits
behind the same Host and Origin guard (G3). With the library away every scan and
preview is refused with the plug-in sentence and nothing is created (G12).
"""

from __future__ import annotations

import threading
import time
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from . import filing
from . import settings as settings_mod
from .jobs import JobBusy
from .libindex import build_index, his_genres, stale
from .newmusic import RowError, clear_preview, preview, scan_new_music, set_clear, set_clear_all, set_genre, set_tick
from .newmusic import _pretty as pretty_folder

_LOCK = threading.Lock()  # one change to the last scan at a time


def current_genres(ctx):
    return his_genres(ctx.facts.current(), ctx.settings.genre_folder, ctx.library)


def ensure_index(ctx, h=None, *, rebuild: bool = False):
    """The library index, built again when asked or when it is stale."""
    facts = ctx.facts.current()
    genres = his_genres(facts, ctx.settings.genre_folder, ctx.library)
    if rebuild or stale(ctx.index, ctx.library, facts, ctx.settings.genre_folder):
        ctx.index = build_index(ctx.library, ctx.cache(), facts, genres,
                                genre_folder_name=ctx.settings.genre_folder,
                                progress=(lambda d, t, lab: h.progress(d, t, lab)) if h else (lambda *a: None),
                                check=h.check_cancel if h else (lambda: None))
    return ctx.index, facts, genres


def index_job(ctx):
    def run(h):
        index, _f, _g = ensure_index(ctx, h, rebuild=True)
        return index.summary()
    return run


def scan_job(ctx, *, rebuild: bool = False):
    def run(h):
        index, facts, genres = ensure_index(ctx, h, rebuild=rebuild)
        s = ctx.settings
        scan = scan_new_music(sources=list(s.sources), library=ctx.library, holding=s.holding, home=ctx.home,
                              facts=facts, cache=ctx.cache(), index=index, genres=genres,
                              aliases=s.aliases, progress=lambda d, t, lab: h.progress(d, t, lab),
                              check=h.check_cancel)
        with _LOCK:
            ctx.newmusic = scan
            ctx.newmusic_preview = None
        return {"scan_id": scan.id, "counts": scan.counts()}
    return run


def home_card(ctx) -> dict:
    """Home's New music card: the last scan's counts."""
    scan = ctx.newmusic
    if scan is None or ctx.library is None or scan.library != ctx.library:
        return {"ready": True, "scanned": False,
                "message": "Press Scan on the New music page to see what is waiting in your Downloads."}
    c = scan.counts()
    if not c["new"]:
        msg = "Nothing new is waiting."
    elif c["choose"]:
        msg = f"{c['choose']} still need{'s' if c['choose'] == 1 else ''} a genre before filing."
    else:
        msg = "Each one has a genre."
    return {"ready": True, "scanned": True, "finished": scan.finished, "counts": c, "message": msg}


class GenreRequest(BaseModel):
    genre: str
    remember: bool = False


class TickRequest(BaseModel):
    ticked: bool


class ApplyRequest(BaseModel):
    preview_id: str


def _ready(ctx) -> None:
    state, sentence = ctx.library_state()
    if state != "ready":
        raise HTTPException(409, sentence)


def _scan(ctx):
    scan = ctx.newmusic
    if scan is None or scan.library != ctx.library:
        raise HTTPException(409, "There is no scan yet. Press Scan to look for new music.")
    return scan


def install_newmusic(app: FastAPI, ctx) -> None:
    @app.get("/api/newmusic")
    def newmusic_state() -> dict:
        state, sentence = ctx.library_state()
        job = ctx.jobs.current()
        # With the library away the last scan is not shown (G12): nothing on it can be done.
        scan = ctx.newmusic if state == "ready" and ctx.newmusic is not None \
            and ctx.newmusic.library == ctx.library else None
        pv = ctx.newmusic_preview
        shown = pv["view"] if pv and scan is not None and pv.get("scan_id") == scan.id else None
        try:
            genres = current_genres(ctx).to_dict() if state == "ready" else None
        except Exception:
            genres = None
        result = ctx.newmusic_result if state == "ready" else None
        return {"state": state, "message": sentence if state != "ready" else "", "result": result,
                "sources": [str(p) for p in ctx.settings.sources],
                "sources_shown": [pretty_folder(p, ctx.home) for p in ctx.settings.sources], "genre_folder": ctx.settings.genre_folder,
                "genres": genres, "scan": scan.to_dict() if scan else None, "preview": shown,
                "job": job.to_dict() if job else None}

    @app.post("/api/newmusic/scan")
    def newmusic_scan(rebuild: bool = False) -> dict:
        _ready(ctx)
        try:
            job = ctx.jobs.start("scan-new-music", "Look for new music", scan_job(ctx, rebuild=rebuild))
        except JobBusy as exc:
            raise HTTPException(409, str(exc))
        return job.to_dict()

    @app.post("/api/library/index")
    def library_index() -> dict:
        _ready(ctx)
        try:
            job = ctx.jobs.start("index-library", "Read your library", index_job(ctx))
        except JobBusy as exc:
            raise HTTPException(409, str(exc))
        return job.to_dict()

    @app.post("/api/newmusic/rows/{row_id}/genre")
    def newmusic_genre(row_id: str, req: GenreRequest) -> dict:
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            try:
                out = set_genre(scan, row_id, req.genre, remember=req.remember, aliases=ctx.settings.aliases,
                                index=ctx.index)
            except RowError as exc:
                raise HTTPException(409, str(exc))
            ctx.newmusic_preview = None
            if out["remembered"] and ctx.persist:
                settings_mod.save(ctx.settings, ctx.home)
            out["counts"] = scan.counts()
            out["scan"] = scan.to_dict()
        if out["remembered"]:
            r = out["remembered"]
            n = len(out["also"])
            out["message"] = (f'Remembered: "{r["tag"]}" tags go under {r["genre"]}.'
                              + (f" {n} more row{'s' if n != 1 else ''} picked it up." if n else ""))
        return out

    @app.post("/api/newmusic/rows/{row_id}/tick")
    def newmusic_tick(row_id: str, req: TickRequest) -> dict:
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            try:
                out = set_tick(scan, row_id, req.ticked)
            except RowError as exc:
                raise HTTPException(409, str(exc))
            ctx.newmusic_preview = None
        return out

    @app.post("/api/newmusic/rows/{row_id}/clear")
    def newmusic_clear(row_id: str, req: TickRequest) -> dict:
        """N8: tick a copy he already has, to clear it into the holding folder."""
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            try:
                out = set_clear(scan, row_id, req.ticked)
            except RowError as exc:
                raise HTTPException(409, str(exc))
            ctx.newmusic_preview = None
        return out

    @app.post("/api/newmusic/clear-all")
    def newmusic_clear_all(req: TickRequest) -> dict:
        """N8: the one control that ticks the whole "You already have these" group."""
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            out = set_clear_all(scan, req.ticked)
            ctx.newmusic_preview = None
        return out

    @app.post("/api/newmusic/preview")
    def newmusic_preview() -> dict:
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            facts = ctx.facts.current()
            items, problems = preview(scan, facts, ctx.index)
            clears, more = clear_preview(scan, facts, ctx.cache().identity)
            pid = uuid4().hex[:12]
            n, m = len(items), len(clears)
            bits = []
            if n:
                bits.append(f"{n} track{'s' if n != 1 else ''} would be filed")
            if m:
                bits.append(f"{m} cop{'ies' if m != 1 else 'y'} you already have would be cleared from your "
                            "Downloads into the holding folder (never deleted)")
            view = {"id": pid, "scan_id": scan.id, "count": n, "items": [i.to_dict() for i in items],
                    "clear_count": m, "clears": [c.to_dict() for c in clears],
                    "clear_size": sum(c.size for c in clears), "problems": problems + more,
                    "message": ("; ".join(bits) + "." if bits
                                else "Nothing is ticked. Tick the tracks to file, then build the preview again."),
                    "apply": filing.apply_view(n + m, filing.guard_now(ctx))}
            # Kept until a row changes or the next scan: a reopened page shows it again,
            # and filing starts from its items.
            ctx.newmusic_preview = {"id": pid, "scan_id": scan.id, "items": items, "clears": clears,
                                    "made": time.time(), "view": view}
        return view

    def _changes_on() -> None:  # G14: the shared status's latch, before anything else
        filing.refuse_while_latched(ctx)

    @app.post("/api/newmusic/apply", dependencies=[Depends(_changes_on)])
    def newmusic_apply(req: ApplyRequest) -> dict:
        """File the preview's tracks (N6): a job, under the apply lock, that checks the
        preview again first. Refused plainly when the preview is not the current one, and
        while the first-run latch is off (G14)."""
        _ready(ctx)
        with _LOCK:
            pv, scan = ctx.newmusic_preview, ctx.newmusic
            if pv is None or scan is None or pv["id"] != req.preview_id or pv["scan_id"] != scan.id:
                raise HTTPException(409, "The preview has changed since it was shown. Build the preview again, "
                                         "then file.")
            items, clears = list(pv["items"]), list(pv.get("clears") or [])
        if not items and not clears:
            raise HTTPException(409, "Nothing is ticked. Tick the tracks to file, then build the preview again.")
        lock = app.state.librarian.apply_lock
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Another change is being applied. Wait for it to finish, then try again.")
        try:
            job = ctx.jobs.start("file-new-music", "File new music",
                                 filing.file_job(ctx, scan, items, lock, clears=clears, preview_id=pv["id"]))
        except JobBusy as exc:
            lock.release()
            raise HTTPException(409, str(exc))
        return job.to_dict()
