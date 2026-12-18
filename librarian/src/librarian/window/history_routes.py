"""The History page's routes (rulings H1 to H8, P3).

Everything here reads the window's snapshot facts (``ctx.facts``) and nothing
else: no USB stick, no file in the library. So the page works with the library
drive away (P4, G12). Nothing here changes anything (H8): every route is a GET.
The old Pulse page and its routes are closed in the window (P3).
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from . import history as H
from .olddoors import close_old_door
from .rbfacts import NONE, READY

PULSE_CLOSED = ("The old Pulse page has closed because it read USB sticks and wrote files outside the app: your "
                "play history is on the History page now, read from Rekordbox.")
NO_PLAYS = ("Your play history could not be read from Rekordbox just now. Press Refresh on the Home page, "
            "then open History again.")
NO_SESSIONS = ("Rekordbox has no play history yet. A session appears here after Rekordbox reads the history "
               "from your USB stick.")


def _play(ctx):
    """``(play facts, None)`` placed against the library and source folders, or
    ``(None, {"state", "message"})`` with a plain sentence when there are none."""
    facts = ctx.facts.current()
    if facts is None:
        st = ctx.facts.status()
        return None, {"state": st["state"] if st["found"] else NONE, "message": st["message"]}
    pf = getattr(facts, "play", None)
    if pf is None:
        return None, {"state": "failed", "message": NO_PLAYS}
    pf.locate(ctx.library, ctx.settings.sources)
    return pf, None


def _which(window: str) -> str:
    if window not in H.WINDOWS:
        raise HTTPException(400, H.WINDOW_WORDS)
    return window


def install_history(app: FastAPI, ctx) -> None:
    close_old_door(app, page="/pulse.html", api_prefix="/api/pulse", sentence=PULSE_CLOSED,
                   new_page="/history.html", new_label="History")

    @app.get("/api/history")
    def history_overview(window: str = "30") -> dict:
        which = _which(window)
        pf, none = _play(ctx)
        if none:
            return {**none, "note": H.NOTE}
        all_s = H.sessions(pf)
        win = H.window(all_s, which)
        empty = H.empty_lists(pf)
        plays = sum(len(h.items) for h in win)
        played = len({pf.folded().of[i] for h in win for i in h.items if i in pf.folded().of})
        return {
            "state": READY, "message": None if all_s else NO_SESSIONS, "note": H.NOTE,
            "empty_lists": empty, "empty_note": H.empty_note(empty),
            "sessions": len(all_s),
            "window": {"key": which, "label": H.window_label(which, len(all_s)), "sessions": len(win),
                       "plays": plays, "recordings": played,
                       "from": win[0].date if win else None, "to": win[-1].date if win else None},
            "windows": [{"key": k, "label": H.window_label(k, len(all_s))} for k in H.WINDOWS],
        }

    @app.get("/api/history/most")
    def history_most(window: str = "30", limit: int = 50) -> dict:
        which = _which(window)
        pf, none = _play(ctx)
        if none:
            return {**none, "tracks": []}
        win = H.window(H.sessions(pf), which)
        return {"state": READY, "tracks": H.most_played(pf, win, limit=min(max(limit, 1), 500))}

    @app.get("/api/history/trends")
    def history_trends() -> dict:
        pf, none = _play(ctx)
        if none:
            return {**none, "risers": [], "fallers": [], "needed": None}
        return {"state": READY, **H.trends(pf, H.sessions(pf))}

    @app.get("/api/history/sessions")
    def history_sessions(window: str = "30") -> dict:
        which = _which(window)
        pf, none = _play(ctx)
        if none:
            return {**none, "sessions": []}
        return {"state": READY, "sessions": H.session_rows(pf, H.window(H.sessions(pf), which))}

    @app.get("/api/history/sessions/{session_id}")
    def history_session(session_id: str) -> dict:
        pf, none = _play(ctx)
        if none:
            raise HTTPException(409, none["message"])
        d = H.session_detail(pf, session_id)
        if d is None:
            raise HTTPException(404, "That session is not in Rekordbox any more. Reload the page.")
        return {"state": READY, **d}

    @app.get("/api/history/mix")
    def history_mix(window: str = "30") -> dict:
        which = _which(window)
        pf, none = _play(ctx)
        if none:
            return {**none, "total": 0, "genres": [], "tempos": []}
        return {"state": READY, **H.mix(pf, H.window(H.sessions(pf), which))}

    @app.get("/api/history/not-played")
    def history_not_played() -> dict:
        pf, none = _play(ctx)
        if none:
            return {**none, "count": 0, "groups": [], "note": H.NOT_PLAYED_NOTE}
        if ctx.library is None:
            return {"state": "unset", "message": "Choose the folder that holds your library on the Home page "
                    "first: this list only shows music inside it.", "count": 0, "groups": [],
                    "note": H.NOT_PLAYED_NOTE}
        return {"state": READY, **H.not_played(pf)}
