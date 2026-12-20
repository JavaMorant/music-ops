"""The window's routes: Home, Runs, jobs, the Rekordbox facts and guard, Quit.

``install(app, ctx)`` adds them to the FastAPI app made by ``webapp.app.create_app``
(before the static pages are mounted). Every route is behind the one Host and
Origin guard in ``webapp.security`` (ruling G3). Every message is a plain
sentence that says what to do next (ruling G10).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from ..paths import AUDIO_EXTS, db_runs_dir
from . import settings as settings_mod
from .jobs import JobBusy, JobRunner
from .metacache import CACHE_NAME, MetaCache, is_cloud_only
from .dup_routes import home_card as dup_home_card
from .dup_routes import install_duplicates
from .nm_routes import home_card as nm_home_card
from .nm_routes import install_newmusic
from .rbfacts import RbFacts

PLUG_IN = "Plug in the drive that holds your library."
CHOOSE_LIBRARY = "Choose the folder that holds your library to get started."
RUNS_AWAY = "Your runs are listed here when the library is plugged in."
APP_NAME = "librarian-window"


@dataclass
class WindowContext:
    """Everything the window's routes share. ``rb_live``/``probes`` are for tests."""

    home: Path
    settings: settings_mod.Settings
    facts: RbFacts
    jobs: JobRunner = field(default_factory=JobRunner)
    rb_live: Path | None = None
    probes: object = None
    persist: bool = True  # save settings when the library folder changes
    quit: Callable[[], None] | None = None
    last_seen: float = field(default_factory=time.monotonic)
    started: float = field(default_factory=time.time)
    library_check: dict | None = None  # the last "Check library" result
    index: object = None  # libindex.LibraryIndex: the library's files and their Rekordbox facts
    newmusic: object = None  # newmusic.Scan: the last New music scan
    newmusic_preview: dict | None = None  # the last preview: {"id", "scan_id", "items": [PreviewItem]}
    newmusic_result: dict | None = None  # the last filing's result (N7), until the next filing or undo
    duplicates: object = None  # duplicates.DupScan: the last Duplicates scan
    duplicates_preview: dict | None = None  # the last preview: {"id", "scan_id", "items": [AsideItem]}
    duplicates_result: dict | None = None  # the last setting aside's result (D4), until the next one or undo
    apply_lock: object = None  # the app's one apply lock (held while a change is applied or undone)
    _cache: MetaCache | None = None

    @classmethod
    def create(cls, home: Path, *, settings: settings_mod.Settings | None = None,
               rb_live: Path | None = None, probes=None, persist: bool = True) -> WindowContext:
        facts = RbFacts(home, live=rb_live, probes=probes)
        if settings is None:
            def detect():
                f = facts.current()
                return settings_mod.detect_library((t.path for t in f.tracks.values()), home) if f else None
            if persist:
                settings, _ = settings_mod.load_or_create(home, detect)
            else:
                settings = settings_mod.load(home) or settings_mod.defaults(home, detect())
        return cls(home=Path(home), settings=settings, facts=facts, rb_live=rb_live, probes=probes,
                   persist=persist)

    # -- the library ---------------------------------------------------------------
    @property
    def library(self) -> Path | None:
        return self.settings.library

    def library_state(self) -> tuple[str, str]:
        """("unset" | "away" | "ready", a plain sentence)."""
        lib = self.library
        if lib is None:
            return "unset", CHOOSE_LIBRARY
        if not lib.is_dir():
            return "away", PLUG_IN
        return "ready", f"Your library is {lib}."

    def runs_dir(self) -> Path | None:
        return db_runs_dir(self.library) if self.library else None

    def set_library(self, path: Path) -> None:
        """Choose another library folder. What was known about the old one (the last
        check, the metadata cache bound to it) is forgotten."""
        self.settings.library = Path(path)
        self.library_check = None
        self.index = self.newmusic = self.newmusic_preview = self.newmusic_result = None
        self.duplicates = self.duplicates_preview = self.duplicates_result = None
        if self._cache is not None:
            try:
                self._cache.close()
            except Exception:
                pass
            self._cache = None
        if self.persist:
            settings_mod.save(self.settings, self.home)

    def cache(self) -> MetaCache:
        if self._cache is None:
            self._cache = MetaCache(settings_mod.support_dir(self.home) / CACHE_NAME, library=self.library,
                                    internal=self.home)
        return self._cache

    def touch(self) -> None:
        self.last_seen = time.monotonic()


# --- describing runs (G8) ---------------------------------------------------------------
_STATUS_WORDS = {
    "applied": "Done.",
    "applying": "Unfinished: it stopped partway. Undo puts back everything it moved.",
}
_DB_WORDS = {
    "swapped": "Rekordbox was updated.",
    "not swapped": "Rekordbox was not changed.",
    "undo-partial": "An undo stopped partway; press Undo again to finish it. Rekordbox was not changed by it.",
}


BROKEN_WORDS = ("Its record cannot be read, so it cannot be undone, and neither can the runs before it while it is "
                "in the runs folder. Nothing was changed by looking. If you are sure it did not change Rekordbox, "
                "move its folder ({rid}) out of the runs folder, \".librarian-runs\" next to your library folder "
                "(in Finder, Cmd-Shift-. shows hidden folders), for example to the Desktop, then reload this page.")


# A run that is working right now (G5, G8, G10): its record looks unfinished only because it
# has not finished yet. Never "stopped partway", and its Undo waits for it.
WORKING_APPLY = "Working: it is being applied right now. Wait for it to finish, then reload the page."
WORKING_UNDO = "Working: it is being undone right now. Wait for it to finish, then reload the page."
WORKING_REKORDBOX = "Rekordbox is updated as its last step."
WAIT_FOR_IT = "A change is being made right now. Undo is offered here when it has finished: reload the page then."


# A run whose every change was made, but whose last record is missing (after the recheck, FINAL):
# its record says "applying", its Rekordbox outcome is "swapped", every file step is recorded done
# and no undo has begun. The engine does nothing after the swap but write that record, so such a
# run (a kill, a drive pulled, between the swap and that record) reads as done. Words only: the
# record on disk, the settling and the undo are as they were.
INTERRUPTED_DONE = ("Done. The app was interrupted just before it could record this run as finished; every change "
                    "had been made.")


def done_unrecorded(j) -> bool:
    """Is ``j`` a run whose every change was made but whose last record is missing?"""
    db = j.rekordbox_db
    return (j.status == "applying" and db is not None and db.get("outcome") == "swapped"
            and not db.get("undos") and all(a.status == "done" for a in j.actions))


def _looks_unfinished(j) -> bool:
    """Does the run's record say it, or an undo of it, has not finished?"""
    db = j.rekordbox_db or {}
    open_db = bool(j.rekordbox_db) and (db.get("outcome") is None
                                        or any(u.get("outcome") is None for u in db.get("undos") or []))
    return j.status == "applying" or open_db or any(a.status == "reverted" for a in j.actions)


def _working(j) -> str:
    """"undo" when the record shows an undo under way (an open undo, files already back),
    else "apply"."""
    db = j.rekordbox_db or {}
    if any(u.get("outcome") is None for u in db.get("undos") or []) or any(
            a.status == "reverted" for a in j.actions):
        return "undo"
    return "apply"


def _status_words(j) -> str:
    """The run's state. After an undo, what the undo did, from its record (U2): never
    "the rest was put back" when nothing was."""
    if j.status == "undone":
        from .undowords import runs_words

        return runs_words(j)
    back = sum(1 for a in j.actions if a.status == "reverted")
    if back:  # an undo that stopped partway: the next one finishes it
        return (f"An undo stopped partway after putting {back} file{'s' if back != 1 else ''} back. "
                "Press Undo again to finish it.")
    return _STATUS_WORDS.get(j.status, j.status)


def describe_run(j, *, home: Path | None = None, working: str | None = None) -> dict:
    """One run on the Runs page: what the run did ("what"), its state and, after an undo,
    what the undo did and, in an expander, each file it could not put back and why.
    ``working`` ("apply" or "undo"): the run is being applied or undone right now (G8)."""
    from .filing import describe_copy_ins
    from .undowords import lines, notes, rekordbox_after_undo, undo_question

    recorded = j.status
    unrecorded = not working and done_unrecorded(j)
    if unrecorded:  # described as the done run it is (only the words; the record stays as it is)
        j = replace(j, status="applied")

    def did(kind: str) -> int:  # what the run itself did, whether or not it was undone since
        return sum(1 for a in j.actions if a.action.kind == kind and a.status in ("done", "reverted"))

    moved, aside = did("move"), did("quarantine")
    parts = describe_copy_ins(j)
    if moved:
        parts.append(f"moved or renamed {moved} file{'s' if moved != 1 else ''}")
    if aside:
        parts.append(f"set aside {aside} file{'s' if aside != 1 else ''} (never deleted)")
    pending = sum(1 for a in j.actions if a.status == "pending")
    if pending and j.status == "applying" and working == "apply":
        parts.append(f"{pending} more change{'s' if pending != 1 else ''} to make")
    elif pending and j.status == "applying":
        parts.append(f"{pending} change{'s' if pending != 1 else ''} not confirmed: {'they' if pending != 1 else 'it'} "
                     "may have been made before the run stopped")
    if not parts and j.status != "applying":
        parts.append(f"{len(j.actions)} planned change{'s' if len(j.actions) != 1 else ''}, none made")
    what = "; ".join(parts)
    what = (what[0].upper() + what[1:] + ".") if what else "Nothing was changed."
    db = j.rekordbox_db
    rb = None
    if db is not None:
        rb = db.get("settled_message") or _DB_WORDS.get(db.get("outcome") or "",
                                                         "Rekordbox: this run has not been settled yet. Open the Runs page, or reload it, "
                                                         "to settle it.")
        if j.status == "undone":
            rb = rekordbox_after_undo(j)
        elif db.get("outcome") == "swapped":
            from .setaside import describe_rekordbox_edits

            cleared = sum(1 for a in j.actions if a.action.kind == "hold")
            keeper = ("your library copies" if cleared > 1 else "your library copy") if cleared else "the copy that stays"
            more = describe_rekordbox_edits(j, keeper=keeper)
            if more:
                rb = f"{rb} {more}"
    from .setwrite import set_run_words  # Sets (S7): a set written into Rekordbox says so

    what, rb, status = set_run_words(j, what, rb, _status_words(j))
    if unrecorded:
        status = INTERRUPTED_DONE
    if working:  # what it has done so far stands; its state is "working", never "stopped partway"
        status = WORKING_UNDO if working == "undo" else WORKING_APPLY
        if working == "apply" and db is not None:
            rb = WORKING_REKORDBOX
    created = _when(j.created) or j.created
    undone = j.status == "undone"
    return {"run_id": j.run_id, "status": recorded, "when": created,
            "status_words": status, "what": what, "rekordbox": rb, "running": bool(working),
            "unfinished": not working and (j.status == "applying" or bool(db and db.get("outcome") is None)),
            "broken": False, "undoable": False, "undo_refusal": None,
            "undo_question": None if undone else undo_question(j),
            "undo_lines": [x for x in lines(j, home=home) if not x["back"]] if undone else [],
            "undo_notes": notes(j) if undone else []}


def _when(stamp) -> str:
    """'01 Dec 2026, 10:00' from a run id or its created stamp, else ''."""
    try:
        return time.strftime("%d %b %Y, %H:%M", time.strptime(str(stamp)[:15], "%Y%m%d-%H%M%S"))
    except (TypeError, ValueError):
        return ""


def list_window_runs(ctx: WindowContext, *, settle: bool = True) -> dict:
    from .. import rb_run
    from ..journal import UNDONE, list_runs

    state, sentence = ctx.library_state()
    if state != "ready":
        return {"state": state, "message": sentence, "runs": [], "settled": []}
    runs_dir = ctx.runs_dir()
    # A change this app is applying or undoing right now holds its apply lock: nothing is
    # settled meanwhile (the run in flight is not unfinished, W10), and Undo waits for it.
    busy = ctx.apply_lock is not None and ctx.apply_lock.locked()
    settled: list[str] = []
    if settle and not busy:
        try:
            settled = rb_run.settle_unfinished(runs_dir, live=ctx.rb_live)
        except Exception as exc:  # never a refusal for good (W10): show it and carry on
            settled = [f"Unfinished runs could not be checked just now ({exc}). Reload the page to try again."]
    broken: list = []
    journals = list_runs(runs_dir, broken=broken) if runs_dir.is_dir() else []
    # The run in flight, if any, is the newest one not undone (an apply records its run
    # before it moves anything; an undo is of the newest run): when its record looks
    # unfinished and a change is being made right now, by this app or by another librarian
    # command (it holds the Rekordbox library's lock), it is working, not stopped.
    newest = max((j for j in journals if j.status != UNDONE), key=lambda j: j.run_id, default=None)
    if newest is not None and broken and max(Path(b.path).parent.name for b in broken) > newest.run_id:
        newest = None  # a newer run whose record cannot be read: nothing is offered (below)
    working = None
    if newest is not None and _looks_unfinished(newest):
        try:
            busy = busy or rb_run.running_now(ctx.rb_live)
        except Exception:
            pass
        working = _working(newest) if busy else None
    rows = [describe_run(j, home=ctx.home, working=working if j is newest else None) for j in journals]
    for b in broken:
        rid = Path(b.path).parent.name
        rows.append({"run_id": rid, "status": "broken", "when": _when(rid),
                     "status_words": BROKEN_WORDS.format(rid=rid),
                     "what": "This run's record cannot be read.",
                     "rekordbox": None, "unfinished": False, "broken": True, "undoable": False,
                     "undo_refusal": None, "undo_question": None, "undo_lines": [], "undo_notes": []})
    rows.sort(key=lambda r: r["run_id"], reverse=True)  # run ids start with their date and time
    # Undo is offered on the newest run not yet undone, and only on it (G8; database
    # runs are undone newest first, W13). A newer run whose record cannot be read
    # stops it: nobody knows what that run changed.
    for r in rows:
        if r["broken"]:
            break
        if r["status"] != UNDONE:
            r["undoable"] = True
            if busy:  # the Undo route would refuse: a change is being made right now
                r["undo_refusal"] = WAIT_FOR_IT
                break
            # The check the Undo route makes: when it would refuse, the pages show
            # the refusal sentence in place of the Undo button.
            try:
                r["undo_refusal"] = undo_refusal(ctx, runs_dir, r["run_id"], rb_live=ctx.rb_live,
                                                 settle=settle)
            except Exception:
                r["undo_refusal"] = None
            break
    msg = "No runs yet. Changes you apply will be listed here, newest first." if not rows else ""
    return {"state": "ready", "message": msg, "runs": rows, "settled": settled,
            "runs_dir": str(runs_dir)}


# --- an undo that stopped (after the second safety gate) -----------------------------------
UNDO_STOPPED = "The undo stopped partway: {cause} {todo}"
UNDO_AT_SWAP = ("The undo was interrupted at its last step, while it put your Rekordbox library back: {cause} "
                "{todo}")
UNDO_TODO_DRIVE = ("Plug the drive back in, then open the Runs page: it checks the run first, and then offers Undo "
                   "if anything is left to put back.")
UNDO_TODO = "Open the Runs page: it checks the run first, and then offers Undo if anything is left to put back."


def _drive_away(ctx: WindowContext) -> bool:
    return ctx.library is not None and not Path(ctx.library).is_dir()


def undo_stopped_words(ctx: WindowContext, exc: BaseException, *, at_swap: bool = False) -> str:
    """The sentence when an undo stops after it began (a drive that dropped out, a disk that
    refused): of the same kind as an apply's (G10, G12), never raw errno text, and never
    "did not run" for an undo whose swap may have happened."""
    from .filing import plain_cause

    root = exc
    while root.__cause__ is not None:  # the disk's own error, under the engine's wrappers
        root = root.__cause__
    cause = plain_cause(root if isinstance(root, OSError) else (exc.__cause__ or exc), ctx.library)
    todo = UNDO_TODO_DRIVE if _drive_away(ctx) else UNDO_TODO
    return (UNDO_AT_SWAP if at_swap else UNDO_STOPPED).format(cause=cause, todo=todo)


# --- the jobs this slice can start --------------------------------------------------------
def refresh_job(ctx: WindowContext):
    def run(h):
        ctx.facts.refresh(step=lambda d, t, lab: (h.check_cancel(), h.progress(d, t, lab)))
        st = ctx.facts.status()
        return {"message": ctx.facts.message, "tracks": st["tracks"], "playlists": st["playlists"]}
    return run


def check_library_job(ctx: WindowContext, *, pause: float = 0.0):
    """Count the library's track files, and the ones in iCloud and not on this Mac
    (G13: those are listed, never read). Cancel is checked between files."""
    lib = ctx.library

    def run(h):
        files = []
        for dirpath, dirnames, filenames in os.walk(lib):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for n in sorted(filenames):
                if not n.startswith(".") and Path(n).suffix.lower() in AUDIO_EXTS:
                    files.append(Path(dirpath) / n)
            h.check_cancel()
        cloud: list[str] = []
        for i, p in enumerate(files):
            h.check_cancel()
            h.progress(i, len(files), p.name)
            try:
                if is_cloud_only(p):
                    cloud.append(str(p))
            except OSError:
                pass
            if pause:
                time.sleep(pause)
        h.progress(len(files), len(files), "Done")
        result = {"tracks": len(files), "cloud_only": len(cloud), "cloud_files": cloud[:50],
                  "checked_at": time.time()}
        ctx.library_check = result
        return result
    return run


class LibraryRequest(BaseModel):
    path: str


class UndoRequest(BaseModel):
    run_id: str


def install(app: FastAPI, ctx: WindowContext) -> None:
    app.state.window = ctx
    ctx.apply_lock = app.state.librarian.apply_lock  # Runs and Home ask it whether a change is working now

    @app.middleware("http")
    async def _seen(request: Request, call_next):
        ctx.touch()  # any request keeps the app from its idle exit (G9)
        return await call_next(request)

    @app.get("/", include_in_schema=False)
    def landing():
        return RedirectResponse("/home.html", status_code=307)

    @app.get("/api/ping")
    def ping() -> dict:
        return {"app": APP_NAME, "pid": os.getpid(), "port": ctx.settings.port}

    @app.get("/api/settings")
    def get_settings() -> dict:
        s = ctx.settings
        return {**s.to_dict(), "file": str(s.path) if s.path else None, "problem": s.problem}

    @app.post("/api/settings/library")
    def set_library(req: LibraryRequest) -> dict:
        """Choose the library folder (the folder picker). Kept to the home folder
        and plugged-in drives, like the existing picker."""
        raw = req.path.strip()
        if not raw:
            raise HTTPException(400, "No folder was given. Pick a folder from the list.")
        ap = os.path.abspath(Path(raw).expanduser())
        real = os.path.realpath(ap)
        if not Path(real).is_dir():
            raise HTTPException(400, f"{ap} is not a folder on this Mac. Pick another one.")
        bases = [os.path.realpath(b) for b in (ctx.home, Path.home(), Path("/Volumes"))]
        if not any(real.startswith(b + os.sep) for b in bases):
            raise HTTPException(403, "The library must be inside your home folder or on a plugged-in drive.")
        never = settings_mod.library_refusal(real)  # G17: never a drive's top folder or a Rekordbox export
        if never:
            raise HTTPException(409, never)
        # Keep the real folder (links resolved): Rekordbox's paths name the real one,
        # and the old doors compare against them.
        cfg = app.state.librarian.config
        with app.state.librarian.apply_lock:
            ctx.set_library(Path(real))
            cfg.library_root = Path(real)
            cfg.inbox_dir = Path(real) / "Inbox"
            cfg.runs_dir = db_runs_dir(Path(real))
            app.state.librarian.plans.clear()
            app.state.librarian.dedupe = None
        return {"library": real, "message": f"Your library is now {real}."}

    @app.get("/api/home")
    def home() -> dict:
        lib_state, lib_msg = ctx.library_state()
        ctx.facts.current()  # reads again when Rekordbox's file changed
        runs = list_window_runs(ctx, settle=False)
        job = ctx.jobs.current()
        return {
            "library": {"state": lib_state, "message": lib_msg,
                        "path": str(ctx.library) if ctx.library else None,
                        "check": ctx.library_check},
            "rekordbox": ctx.facts.status(),
            "new_music": nm_home_card(ctx),
            "duplicates": dup_home_card(ctx),
            "runs": runs["runs"][:3],
            "runs_message": (runs["message"] if lib_state == "ready" else RUNS_AWAY if lib_state == "away" else lib_msg),
            "job": job.to_dict() if job else None,
            "settings_problem": ctx.settings.problem,
            "changes_off": settings_mod.latch_refusal(ctx.settings),  # G14: Home's one line while it is off
        }

    install_newmusic(app, ctx)  # New music (N1 to N5, up to the preview)
    install_duplicates(app, ctx)  # Duplicates (D1 to D3, up to the preview)
    from .history_routes import install_history  # History (H1 to H8; closes the old Pulse page, P3)
    install_history(app, ctx)
    from .sets_routes import install_sets  # Sets (S1 to S9; closes the old set builder, P3)
    install_sets(app, ctx)

    # -- Rekordbox --------------------------------------------------------------------
    @app.get("/api/rekordbox")
    def rekordbox_status() -> dict:
        ctx.facts.current()
        return ctx.facts.status()

    @app.post("/api/rekordbox/refresh")
    def rekordbox_refresh() -> dict:
        try:
            job = ctx.jobs.start("refresh-rekordbox", "Read Rekordbox again", refresh_job(ctx), heavy=True)
        except JobBusy as exc:
            raise HTTPException(409, str(exc))
        return job.to_dict()

    @app.get("/api/rekordbox/guard")
    def rekordbox_guard() -> dict:
        """Ruling G7: whether Rekordbox may be changed right now, in plain words. (The
        first-run latch, G14, is not Rekordbox's state: Home says it on its own line, and an
        Apply bar that shows it offers no "Check again".)"""
        from .. import rb_run

        if ctx.facts.live_db() is None:
            return {"ok": False, "reasons": [settings_mod_no_rb()], "found": False}
        lib = ctx.library if ctx.library and ctx.library.is_dir() else None
        try:
            ok, reasons = rb_run.guard_status(ctx.facts.live_db(), ctx.probes, library=lib)
        except Exception as exc:
            ok, reasons = False, [f"The check could not be made ({exc}). Press Check again."]
        return {"ok": ok, "reasons": reasons, "found": True}

    # -- the library check job (the demonstration job) -------------------------------------
    @app.post("/api/library/check")
    def library_check(pause: float = 0.0) -> dict:
        state, sentence = ctx.library_state()
        if state != "ready":
            raise HTTPException(409, sentence)
        try:
            job = ctx.jobs.start("check-library", "Check the library",
                                 check_library_job(ctx, pause=min(max(pause, 0.0), 1.0)))
        except JobBusy as exc:
            raise HTTPException(409, str(exc))
        return job.to_dict()

    # -- jobs (G5) -----------------------------------------------------------------------
    @app.get("/api/jobs")
    def jobs_list() -> dict:
        return {"jobs": [j.to_dict() for j in ctx.jobs.list()]}

    @app.get("/api/jobs/current")
    def jobs_current() -> dict:
        j = ctx.jobs.current()
        return {"job": j.to_dict() if j else None}

    @app.get("/api/jobs/{job_id}")
    def jobs_one(job_id: str) -> dict:
        j = ctx.jobs.get(job_id)
        if j is None:
            raise HTTPException(404, "That job is not known (the app may have restarted). Reload the page.")
        return j.to_dict()

    @app.post("/api/jobs/{job_id}/cancel")
    def jobs_cancel(job_id: str):
        ok, sentence = ctx.jobs.cancel(job_id)
        j = ctx.jobs.get(job_id)
        return JSONResponse(status_code=200 if ok else 409,
                            content={"ok": ok, "detail": sentence, "job": j.to_dict() if j else None})

    # -- Runs (G8) ------------------------------------------------------------------------
    @app.get("/api/window/runs")
    def window_runs() -> dict:
        return list_window_runs(ctx, settle=True)

    @app.post("/api/window/undo")
    def window_undo(req: UndoRequest) -> dict:
        from ..engine import DbSwapError, EngineError, UndoPartialError, undo_run

        state, sentence = ctx.library_state()
        if state != "ready":
            raise HTTPException(409, sentence)
        runs = list_window_runs(ctx, settle=False)["runs"]
        newest = next((r for r in runs if r["undoable"]), None)
        if newest is None or newest["run_id"] != req.run_id:
            if not runs:
                raise HTTPException(409, "There are no runs to undo.")
            if runs[0]["broken"]:
                raise HTTPException(409, "The newest run's record cannot be read, so nothing can be undone. "
                                         + BROKEN_WORDS.format(rid=runs[0]["run_id"]).split(". ", 1)[1])
            if newest is None:
                raise HTTPException(409, "Every run here has already been undone. Nothing was changed.")
            raise HTTPException(409, "Only the newest run that is not undone can be undone from here. "
                                     "Press Undo on that one first.")
        lock = app.state.librarian.apply_lock
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Another change is being applied. Wait for it to finish, then try again.")
        try:
            refusal = undo_refusal(ctx, ctx.runs_dir(), req.run_id, rb_live=ctx.rb_live)
            if refusal:
                raise HTTPException(409, refusal)
            j = undo_run(req.run_id, ctx.runs_dir(), library_root=ctx.library, rb_live=ctx.rb_live,
                         rb_probes=ctx.probes)
        except HTTPException:
            raise
        except DbSwapError as exc:  # at or after the swap: it may have happened, so never "did not run"
            raise HTTPException(409, undo_stopped_words(ctx, exc, at_swap=True))
        except UndoPartialError as exc:  # it ran and stopped partway: its own words say what to do
            raise HTTPException(409, undo_stopped_words(ctx, exc) if _drive_away(ctx) else str(exc))
        except EngineError as exc:
            raise HTTPException(409, f"The undo did not run: {exc}")
        except Exception as exc:  # the drive dropped out, or the disk refused: a sentence, never a raw error
            raise HTTPException(409, undo_stopped_words(ctx, exc))
        finally:
            lock.release()
        from .undowords import undo_view

        view = undo_view(j, home=ctx.home)  # every sentence from the undo's record (U2)
        if any(a.action.kind in ("copy_in", "hold") for a in j.actions):
            from .nm_routes import scan_job

            # The library and the Downloads changed: read them again (the index and the scan).
            ctx.index = ctx.newmusic = ctx.newmusic_preview = ctx.newmusic_result = None
            try:
                ctx.jobs.start("scan-new-music", "Look for new music", scan_job(ctx, rebuild=True))
            except JobBusy:
                pass
        elif any(a.action.kind == "quarantine" for a in j.actions):
            from .dup_routes import scan_job as dup_scan_job

            # The library changed: read it again (the index and the Duplicates scan).
            ctx.index = ctx.duplicates = ctx.duplicates_preview = ctx.duplicates_result = None
            try:
                ctx.jobs.start("scan-duplicates", "Look for duplicates", dup_scan_job(ctx, rebuild=True))
            except JobBusy:
                pass
        from .setwrite import set_undo_words  # Sets (S7): what Undo did to a written set

        msg, set_notes, tone = set_undo_words(j, view["message"], view["notes"], view["tone"])  # any other run: as given
        view = {**view, "headline": msg, "message": msg, "notes": set_notes, "tone": tone}
        return {"run_id": j.run_id, "status": j.status, **view}

    # -- Quit (G9) ------------------------------------------------------------------------
    @app.post("/api/quit")
    def quit_app() -> dict:
        if ctx.jobs.busy():
            raise HTTPException(409, "A job is still running. Wait for it to finish (or cancel it), then quit.")
        if ctx.quit is None:
            raise HTTPException(409, "This copy of the librarian was not started by the app, so it cannot quit itself.")
        ctx.quit()
        return {"message": "Librarian has stopped. You can close this tab."}


def settings_mod_no_rb() -> str:
    from .rbfacts import NO_LIBRARY

    return NO_LIBRARY


# --- the old doors (G7) --------------------------------------------------------------------
RB_UNKNOWN = ("Rekordbox's library could not be read just now, so the app cannot tell whether Rekordbox uses "
              "these files. Nothing was changed. Press Refresh on the Home page (if Rekordbox is open, wait a "
              "moment first), then try again.")


def _files(n: int) -> str:
    return f"{n} of the files"


def old_door_refusal(ctx: WindowContext | None, plan) -> str | None:
    """A plain refusal when a plan from an old page would move a file Rekordbox
    knows without updating Rekordbox (``rekordbox_db``), else None. When Rekordbox's
    facts are unknown it refuses too: nobody can say the move is safe. Rekordbox is
    read at most once for the whole plan, and paths are compared with links resolved."""
    if ctx is None or plan.rekordbox_db or not plan.actions:
        return None
    ok, known = ctx.facts.which_known([a.src for a in plan.actions])
    if not ok:
        return RB_UNKNOWN
    if not known:
        return None
    return (f"Rekordbox knows {_files(len(known))} this would move (for example {Path(known[0]).name}). "
            "This page cannot update Rekordbox, so moving them would leave Rekordbox pointing at missing "
            "files. Nothing was changed. Untick those rows, or use the New music and Duplicates pages when "
            "they arrive: they move files and update Rekordbox together.")


def undo_refusal(ctx: WindowContext | None, runs_dir: Path, run_id: str, *, rb_live: Path | None = None,
                 settle: bool = True) -> str | None:
    """A plain refusal when undoing a run would move back files Rekordbox now knows at
    their new places, and Rekordbox would not be put back with them (the run did not
    change Rekordbox's database). Unfinished runs are settled first (W10), so a run
    whose database swap did happen is judged as one. None when the undo may go ahead
    (or when the run cannot be read: the engine then says why)."""
    from .. import rb_run
    from ..journal import DONE, PENDING, load_journal

    if ctx is None or not run_id or "/" in run_id or "\\" in run_id or run_id in (".", ".."):
        return None
    run_dir = runs_dir / run_id
    if not (run_dir / "journal.json").is_file():
        return None
    try:
        if settle:
            rb_run.settle_unfinished(runs_dir, live=rb_live)
        j = load_journal(run_dir)
    except Exception:
        return None
    db = j.rekordbox_db
    if db is not None and db.get("outcome") == "swapped":
        return None  # Rekordbox is put back with the files (the writer's logical undo)
    dests = []
    for a in j.actions:
        if a.status == DONE or (a.status == PENDING and _exists(a.action.dest)):
            dests.append(a.action.dest)
    if not dests:
        return None
    ok, known = ctx.facts.which_known(dests)
    if not ok:
        return RB_UNKNOWN
    if not known:
        return None
    return (f"Rekordbox now knows {_files(len(known))} this run moved, at their new places (for example "
            f"{Path(known[0]).name}). Undoing the run would move them back and leave Rekordbox pointing at "
            "missing files, so nothing was changed. The files can stay where they are.")


def _exists(p) -> bool:
    try:
        return Path(p).exists()
    except OSError:
        return False
