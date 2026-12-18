"""The Duplicates page's routes (D1 to D3 up to the preview; G5, G10, G12).

``install_duplicates(app, ctx)`` is called by ``routes.install``. Every route sits
behind the same Host and Origin guard (G3). With the library away every scan,
change and preview is refused with the plug-in sentence and nothing is created
(G12); the last scan is not shown until the drive is back.

Setting aside (D4) starts from ``ctx.duplicates_preview["items"]`` (the
``duplicates.AsideItem`` list of the last preview; its id is the preview's id) as a
job under the apply lock (``setaside.setaside_job``); its result is kept in
``ctx.duplicates_result`` until the next one or an undo.
"""

from __future__ import annotations

import threading
import time
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from . import filing, setaside
from .duplicates import DupError, choose_keeper, preview, scan_duplicates, tick_copy, tick_pair
from .jobs import JobBusy
from .nm_routes import ensure_index
from .words import size_words

_LOCK = threading.Lock()  # one change to the last scan at a time


def scan_job(ctx, *, rebuild: bool = False):
    def run(h):
        index, facts, _genres = ensure_index(ctx, h, rebuild=rebuild)
        scan = scan_duplicates(index, facts, progress=lambda d, t, lab: h.progress(d, t, lab),
                               check=h.check_cancel)
        with _LOCK:
            ctx.duplicates = scan
            ctx.duplicates_preview = None
        return {"scan_id": scan.id, "counts": scan.counts()}
    return run


def home_card(ctx) -> dict:
    """Home's Duplicates card: the last scan's counts."""
    scan = ctx.duplicates
    if scan is None or ctx.library is None or scan.library != ctx.library:
        return {"ready": True, "scanned": False,
                "message": "Press Scan on the Duplicates page to find true copies in your library."}
    c = scan.counts()
    if not c["groups"] and not c["pairs"]:
        msg = "No duplicates found."
    elif c["ticked"]:
        msg = (f"{c['ticked']} cop{'y' if c['ticked'] == 1 else 'ies'} ticked to set aside (never deleted), "
               f"{size_words(c['freed'])} in all. The space is freed when you empty the set-aside folder.")
    else:
        msg = "Nothing is ticked to set aside."
    return {"ready": True, "scanned": True, "finished": scan.finished, "counts": c, "message": msg}


class TickRequest(BaseModel):
    file_id: str
    ticked: bool


class KeepRequest(BaseModel):
    file_id: str


class ApplyRequest(BaseModel):
    preview_id: str


def _ready(ctx) -> None:
    state, sentence = ctx.library_state()
    if state != "ready":
        raise HTTPException(409, sentence)


def _scan(ctx):
    scan = ctx.duplicates
    if scan is None or scan.library != ctx.library:
        raise HTTPException(409, "There is no scan yet. Press Scan to look for duplicates.")
    return scan


def install_duplicates(app: FastAPI, ctx) -> None:
    @app.get("/api/duplicates")
    def duplicates_state() -> dict:
        state, sentence = ctx.library_state()
        job = ctx.jobs.current()
        scan = ctx.duplicates if state == "ready" and ctx.duplicates is not None \
            and ctx.duplicates.library == ctx.library else None
        pv = ctx.duplicates_preview
        shown = pv["view"] if pv and scan is not None and pv.get("scan_id") == scan.id else None
        return {"state": state, "message": sentence if state != "ready" else "",
                "scan": scan.to_dict() if scan else None, "preview": shown,
                "result": ctx.duplicates_result if state == "ready" else None,
                "job": job.to_dict() if job else None}

    @app.post("/api/duplicates/scan")
    def duplicates_scan(rebuild: bool = False) -> dict:
        _ready(ctx)
        try:
            job = ctx.jobs.start("scan-duplicates", "Look for duplicates", scan_job(ctx, rebuild=rebuild))
        except JobBusy as exc:
            raise HTTPException(409, str(exc))
        return job.to_dict()

    def _change(fn, *args) -> dict:
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            try:
                out = fn(scan, *args)
            except DupError as exc:
                raise HTTPException(409, str(exc))
            ctx.duplicates_preview = None
        return out

    @app.post("/api/duplicates/groups/{group_id}/tick")
    def duplicates_tick(group_id: str, req: TickRequest) -> dict:
        return _change(tick_copy, group_id, req.file_id, req.ticked)

    @app.post("/api/duplicates/groups/{group_id}/keep")
    def duplicates_keep(group_id: str, req: KeepRequest) -> dict:
        return _change(choose_keeper, group_id, req.file_id)

    @app.post("/api/duplicates/pairs/{pair_id}/tick")
    def duplicates_pair_tick(pair_id: str, req: TickRequest) -> dict:
        return _change(tick_pair, pair_id, req.file_id, req.ticked)

    @app.post("/api/duplicates/preview")
    def duplicates_preview() -> dict:
        _ready(ctx)
        with _LOCK:
            scan = _scan(ctx)
            try:
                items, problems = preview(scan)
            except DupError as exc:
                raise HTTPException(409, str(exc))
            pid = uuid4().hex[:12]
            n = len(items)
            total = sum(i.size for i in items)
            view = {"id": pid, "scan_id": scan.id, "count": n, "size": total,
                    "items": [i.to_dict(scan) for i in items], "problems": problems,
                    "message": (f"{n} file{'s' if n != 1 else ''} would be set aside (never deleted), "
                                f"{size_words(total)} in all. The space is freed when you empty the set-aside "
                                "folder." if n
                                else "Nothing is ticked. Tick the copies to set aside, then build the preview again."),
                    "apply": filing.apply_view(n, filing.guard_now(ctx), doing="setting aside")}
            # Kept until a tick changes or the next scan: a reopened page shows it again,
            # and setting aside starts from its items.
            ctx.duplicates_preview = {"id": pid, "scan_id": scan.id, "items": items, "made": time.time(),
                                      "view": view}
        return view

    def _changes_on() -> None:  # G14: the shared status's latch, before anything else
        filing.refuse_while_latched(ctx)

    @app.post("/api/duplicates/apply", dependencies=[Depends(_changes_on)])
    def duplicates_apply(req: ApplyRequest) -> dict:
        """Set the preview's copies aside (D4): a job, under the apply lock, that checks
        the ticks and the preview again first. Refused plainly when the preview is not
        the current one, and while the first-run latch is off (G14)."""
        _ready(ctx)
        with _LOCK:
            pv, scan = ctx.duplicates_preview, ctx.duplicates
            if pv is None or scan is None or pv["id"] != req.preview_id or pv["scan_id"] != scan.id:
                raise HTTPException(409, "The preview has changed since it was shown. Build the preview again, "
                                         "then set aside.")
            items = list(pv["items"])
        if not items:
            raise HTTPException(409, "Nothing is ticked. Tick the copies to set aside, then build the preview again.")
        lock = app.state.librarian.apply_lock
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Another change is being applied. Wait for it to finish, then try again.")
        try:
            job = ctx.jobs.start("set-aside-duplicates", "Set duplicates aside",
                                 setaside.setaside_job(ctx, scan, items, lock, preview_id=pv["id"]))
        except JobBusy as exc:
            lock.release()
            raise HTTPException(409, str(exc))
        return job.to_dict()
