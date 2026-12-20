"""Closing old pages and routes in the window (rulings P3 and G15).

The old pages ran beside the window and still answer in ``webapp.app``. A page the
window replaces is closed here: its routes are taken out of the app (so their
code can never run from the window: no USB stick is read, nothing is written
under the old personal DJ folder, no file is moved without Rekordbox) and every
address under them answers 410 with a plain sentence that says where to go
instead. The page itself answers 410 with a small page in the window's look.

Every spelling of a closed address answers the same: another case, a trailing
slash, doubled slashes, percent-encoding. Pages are refused twice: by their address
in front of every route, and by the file the static pages would serve, so no
spelling that reaches the file on this disk (which ignores case) can load it.

``close_old_door`` (P3) closes a page and every route under an address. G15:
``close_the_old_pages`` closes, in the app that ``librarian app`` starts, every old
page and every route that none of the window's six pages calls (``CLOSED_PAGES``
and ``CLOSED_ROUTES``). Both run after ``webapp.app`` has registered the old routes
and before the static pages are mounted (``static_pages``).
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

GONE = 410
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]

# --- G15: what the app that `librarian app` starts closes ----------------------------------------
INDEX_CLOSED = ("The old plan page has closed because it moved files without updating Rekordbox: file new "
                "music on the New music page, and see or undo runs on the Runs page.")
DEDUPE_CLOSED = ("The old duplicates page has closed because its rules do not keep versions: use the "
                 "Duplicates page, which keeps intro edits, remixes and other versions.")
RUNS_CLOSED = "The old list of runs has closed: the Runs page lists every run and undoes the newest one."
UPLOAD_CLOSED = ("Putting files into the library's Inbox from the old plan page has closed because it could "
                 "replace a file: leave new music in Downloads and use the New music page.")
ORGANISE_CLOSED = ("Organising a folder or a USB stick from the old pages has closed: use the New music and "
                   "Duplicates pages.")
SETTINGS_CLOSED = "This address has closed: choose your library folder on the Home page."
REKORDBOX_CLOSED = "This address has closed: the Home page shows Rekordbox, with Refresh."
JOBS_CLOSED = "This address has closed: Home, and the page that started a job, show it while it runs."
INDEX_JOB_CLOSED = ("This address has closed: the New music and Duplicates pages read your library when you "
                    "press Scan.")

# page -> (sentence, the page to use instead, its name in the link)
CLOSED_PAGES = {
    "/index.html": (INDEX_CLOSED, "/newmusic.html", "New music"),
    "/dedupe.html": (DEDUPE_CLOSED, "/duplicates.html", "Duplicates"),
}
# route path (every method) -> sentence. A path ending in "/*" closes the address and all under it.
CLOSED_ROUTES = {
    "/api/config": INDEX_CLOSED,
    "/api/plan": INDEX_CLOSED,
    "/api/organize": INDEX_CLOSED,
    "/api/apply": INDEX_CLOSED,
    "/api/runs": RUNS_CLOSED,
    "/api/undo": RUNS_CLOSED,
    "/api/inbox/upload": UPLOAD_CLOSED,
    "/api/organise": ORGANISE_CLOSED,
    "/api/dedupe/*": DEDUPE_CLOSED,
    "/api/settings": SETTINGS_CLOSED,
    "/api/settings/library": SETTINGS_CLOSED,
    "/api/rekordbox": REKORDBOX_CLOSED,
    "/api/jobs": JOBS_CLOSED,
    "/api/jobs/{job_id}": JOBS_CLOSED,
    "/api/library/index": INDEX_JOB_CLOSED,
}


def close_the_old_pages(app: FastAPI) -> None:
    """G15, in the app ``librarian app`` starts: it serves the six pages and the routes they
    call, nothing else. (The old app, built without a window by the old pages' tests, keeps
    its routes and their first-run latch.)"""
    for page, (sentence, new_page, new_label) in CLOSED_PAGES.items():
        close_page(app, page, sentence=sentence, new_page=new_page, new_label=new_label)
    for path, sentence in CLOSED_ROUTES.items():
        if path.endswith("/*"):
            close_prefix(app, path[:-2], sentence)
        else:
            close_route(app, path, sentence)


# --- the means ----------------------------------------------------------------------------------
def close_old_door(app: FastAPI, *, page: str, api_prefix: str, sentence: str, new_page: str,
                   new_label: str) -> None:
    """Take the routes under ``api_prefix`` out of ``app`` and refuse ``page`` and every
    address under ``api_prefix`` with ``sentence`` (P3)."""
    close_prefix(app, api_prefix, sentence)
    close_page(app, page, sentence=sentence, new_page=new_page, new_label=new_label)


def close_prefix(app: FastAPI, api_prefix: str, sentence: str) -> None:
    """Every route at ``api_prefix`` or under it is taken out; all of it answers 410."""
    prefix = api_prefix.rstrip("/")
    _take_out(app, lambda path: path == prefix or path.startswith(prefix + "/"))
    _refuse_api(app, prefix, sentence)
    _refuse_api(app, prefix + "/{rest:path}", sentence)


def close_route(app: FastAPI, path: str, sentence: str) -> None:
    """The route at ``path`` (every method) is taken out; it answers 410 under any spelling."""
    _take_out(app, lambda p: p == path)
    _refuse_api(app, path, sentence)


def close_page(app: FastAPI, page: str, *, sentence: str, new_page: str, new_label: str) -> None:
    body = page_body(sentence, new_page, new_label)
    _take_out(app, lambda p: p == page)

    def refuse_page():
        return HTMLResponse(body, status_code=GONE)

    refuse_page.closed_sentence = sentence  # type: ignore[attr-defined]
    app.add_api_route(page, refuse_page, methods=METHODS, include_in_schema=False)
    _doors(app).pages[_norm(page)] = body


def page_body(sentence: str, new_page: str, new_label: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8" /><title>librarian</title>
<link rel="stylesheet" href="/window.css" /></head>
<body data-ws-prompt="off">
<header><span class="brand">librarian</span><nav class="tabs" id="nav" data-active=""></nav>
<span class="spacer"></span></header>
<main><h1>This page has closed</h1>
<p class="lede">{escape(sentence)}</p>
<p><a href="{escape(new_page)}" style="color:var(--accent)">Open {escape(new_label)}</a></p></main>
<script src="/nav.js"></script></body></html>
"""


def closed_sentence(route) -> str | None:
    """The sentence a closed route answers with, or None for a route that is open."""
    return getattr(getattr(route, "endpoint", None), "closed_sentence", None)


def static_pages(app: FastAPI, directory: Path) -> StaticFiles:
    """The static pages, with every closed page refused by the file it would serve."""
    return _Pages(directory=str(directory), html=True, doors=_doors(app))


# --- inside -------------------------------------------------------------------------------------
@dataclass
class _Doors:
    pages: dict[str, str] = field(default_factory=dict)  # normalised address -> the closed page
    apis: list[tuple[re.Pattern, str]] = field(default_factory=list)  # address pattern -> sentence

    def page_by_file(self, full_path) -> str | None:
        name = Path(str(full_path)).name.casefold()
        for addr, body in self.pages.items():
            if addr.rsplit("/", 1)[-1] == name:
                return body
        return None


def _take_out(app: FastAPI, old) -> None:
    app.router.routes[:] = [r for r in app.router.routes
                            if isinstance(r, Mount) or not old(getattr(r, "path", ""))]


def _refuse_api(app: FastAPI, path: str, sentence: str) -> None:
    def refuse_api():
        return JSONResponse(status_code=GONE, content={"detail": sentence})

    refuse_api.closed_sentence = sentence  # type: ignore[attr-defined]
    app.add_api_route(path, refuse_api, methods=METHODS, include_in_schema=False)
    _doors(app).apis.append((_pattern(path), sentence))


def _pattern(path: str) -> re.Pattern:
    """A route path as a pattern over normalised addresses: ``{x:path}`` is anything,
    ``{x}`` one part."""
    out, pos = [], 0
    for m in re.finditer(r"\{([^}:]+)(:path)?\}", path):
        out.append(re.escape(path[pos:m.start()].casefold()))
        out.append(".*" if m.group(2) else "[^/]+")
        pos = m.end()
    out.append(re.escape(path[pos:].casefold()))
    return re.compile("".join(out))


def _norm(path: str) -> str:
    """One spelling for every spelling of an address: percent-encoding undone (twice
    over too), runs of slashes made one, dot parts and a trailing slash dropped, case folded."""
    p = path or "/"
    for _ in range(3):
        q = unquote(p)
        if q == p:
            break
        p = q
    p = re.sub(r"/+", "/", p)
    p = posixpath.normpath(p) if p != "/" else "/"
    return p.casefold()


def _doors(app: FastAPI) -> _Doors:
    """The app's closed doors, with the one guard in front of every route that answers
    for them under any spelling (installed with the first door)."""
    doors = getattr(app.state, "closed_doors", None)
    if doors is not None:
        return doors
    doors = app.state.closed_doors = _Doors()

    from ..webapp.security import check_request

    def open_route(norm: str) -> bool:
        """Is this address one an open route answers (then its own spelling decides)?"""
        for r in app.router.routes:
            if isinstance(r, Mount) or closed_sentence(r) is not None:
                continue
            rx = getattr(r, "path_regex", None)
            if rx is not None and rx.match(norm):
                return True
        return False

    def answer(path: str):
        norm = _norm(path)
        body = doors.pages.get(norm)
        if body is not None:
            return HTMLResponse(body, status_code=GONE)
        if open_route(norm):
            return None
        for rx, sentence in doors.apis:
            if rx.fullmatch(norm):
                return JSONResponse(status_code=GONE, content={"detail": sentence})
        return None

    @app.middleware("http")
    async def closed_doors_any_spelling(request, call_next):
        got = answer(request.scope.get("path", ""))
        if got is None:
            return await call_next(request)
        refusal = check_request(request.headers)  # G3 first: this runs in front of the guard
        if refusal is not None:
            return JSONResponse(status_code=403, content={"detail": refusal})
        return got

    return doors


class _Pages(StaticFiles):
    """StaticFiles that never serves a closed page, whatever address reached its file. Every
    page, script and stylesheet it serves says "Cache-Control: no-cache": the browser asks the
    server each time (a 304 to a matching If-None-Match or If-Modified-Since keeps the header),
    so after an update the pages are the ones the running server has (after the recheck)."""

    def __init__(self, *args, doors: _Doors, **kwargs):
        super().__init__(*args, **kwargs)
        self._doors = doors

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        body = self._doors.page_by_file(full_path)
        if body is not None:
            return HTMLResponse(body, status_code=GONE)
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "no-cache"
        return response
