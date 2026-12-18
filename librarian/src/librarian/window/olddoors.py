"""Closing an old page and its routes in the window (ruling P3).

The old pages ran beside the window and still answer in ``webapp.app``. A page the
window replaces is closed here: its routes are taken out of the app (so their
code can never run from the window: no USB stick is read, nothing is written
under the old personal DJ folder) and every address under them answers 410 with
a plain sentence that says where to go instead. The page itself answers 410 with
a small page in the window's look, under any spelling of its address.

Call ``close_old_door`` from a page's ``install_*`` function, which runs after
``webapp.app`` has registered the old routes and before the static pages are mounted.
"""

from __future__ import annotations

from html import escape

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

GONE = 410


def close_old_door(app: FastAPI, *, page: str, api_prefix: str, sentence: str, new_page: str,
                   new_label: str) -> None:
    """Take the routes under ``api_prefix`` out of ``app`` and refuse ``page`` and every
    address under ``api_prefix`` with ``sentence``."""
    prefix = api_prefix.rstrip("/")

    def old(route) -> bool:
        path = getattr(route, "path", "")
        return path == prefix or path.startswith(prefix + "/") or path == page

    app.router.routes[:] = [r for r in app.router.routes if not old(r)]

    def refuse_api():
        return JSONResponse(status_code=GONE, content={"detail": sentence})

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    app.add_api_route(prefix, refuse_api, methods=methods, include_in_schema=False)
    app.add_api_route(prefix + "/{rest:path}", refuse_api, methods=methods, include_in_schema=False)

    body = f"""<!DOCTYPE html>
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

    def refuse_page():
        return HTMLResponse(body, status_code=GONE)

    app.add_api_route(page, refuse_page, methods=["GET"], include_in_schema=False)
    _refuse_any_spelling(app, page, body)


def _refuse_any_spelling(app: FastAPI, page: str, body: str) -> None:
    """The static pages are served from a disk that ignores case, so ``/Pulse.html`` or
    ``/pulse.html/`` would still load the old page: refuse every spelling of a closed page."""
    closed = getattr(app.state, "closed_pages", None)
    if closed is None:
        closed = app.state.closed_pages = {}

        from ..webapp.security import check_request

        @app.middleware("http")
        async def closed_page_any_spelling(request, call_next):
            got = closed.get(request.url.path.rstrip("/").casefold())
            if got is not None and request.method in ("GET", "HEAD"):
                refusal = check_request(request.headers)  # G3 first: this runs in front of the guard
                if refusal is not None:
                    return JSONResponse(status_code=403, content={"detail": refusal})
                return HTMLResponse(got, status_code=GONE)
            return await call_next(request)
    closed[page.rstrip("/").casefold()] = body
