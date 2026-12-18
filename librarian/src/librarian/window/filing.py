"""Filing new music: the New music page's Apply and its result (window rulings N6, N7,
G5, G7, G10, G11, G12).

Apply starts a job from the last preview. Under the apply lock the job checks the
preview again (sources still there, destinations still free, Rekordbox's guard), builds
one plan of COPY-IN actions (``engine.apply_plan``) with ``rekordbox_db=True`` when there
is a Rekordbox library (a track Rekordbox knows follows its file; a new file gets a
track row, its Genre and a place at the end of its genre playlist), and from the point
it starts changing things it cannot be cancelled. The result says how many were filed
and where, what was left alone and why, and offers Undo. The library index and the scan
are read again afterwards, and after an undo.
"""

from __future__ import annotations

import os
import stat
import time
from collections import Counter
from pathlib import Path

from ..engine import DbSwapError, EngineError, PartialApplyError, apply_plan
from ..journal import DONE, REVERTED
from ..model import COPY_IN, Action, Plan
from ..rb_db import POST_SWAP_WARNING, AddToPlaylist, AddTrack, SetGenre, edit_to_dict
from .metacache import is_cloud_only

NO_REKORDBOX = ("No Rekordbox library was found on this Mac: the files are filed and Rekordbox is not "
                "involved.")
READY = "Rekordbox is closed: it is updated together with the files."
CANNOT_STOP = ("Filing cannot be stopped once it has started changing things. It finishes by itself, and "
               "you can undo it afterwards.")
LEFT_ALONE_SHOWN = 200


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def guard_now(ctx) -> dict:
    """The writer's guard in plain words (G7): ``found`` (is there a Rekordbox library),
    ``ok`` (may filing start) and the sentences to show."""
    from .. import rb_run

    live = ctx.facts.live_db()
    if live is None:
        return {"found": False, "ok": True, "reasons": [NO_REKORDBOX]}
    lib = ctx.library if ctx.library is not None and ctx.library.is_dir() else None
    try:
        ok, reasons = rb_run.guard_status(live, ctx.probes, library=lib)
    except Exception as exc:  # never a stack trace on the page
        ok, reasons = False, [f"The check could not be made ({exc}). Press Check again."]
    if ok:
        reasons = [READY] + [r for r in reasons if not r.startswith("Ready:")]
    return {"found": True, "ok": ok, "reasons": reasons}


def apply_view(n: int, guard: dict, *, doing: str = "filing") -> dict:
    """What the preview's Apply button shows."""
    if not n:
        return {"enabled": False, "message": "Nothing is ticked.", "guard": guard}
    if not guard["ok"]:
        return {"enabled": False, "message": f"Rekordbox must be closed before {doing}. " + guard["reasons"][0],
                "guard": guard}
    return {"enabled": True, "message": guard["reasons"][0], "guard": guard}


def revalidate(ctx, items) -> tuple[list, list[dict], dict]:
    """Under the apply lock: which preview items can still be filed, and why the others
    cannot. Also what Rekordbox knows now about each source (it may have changed)."""
    good, left_out, known = [], [], {}
    facts = ctx.facts.current() if ctx.facts.live_db() is not None else None
    reserved: set[str] = set()
    for it in items:
        name = it.src.name
        try:
            st = os.lstat(it.src)
        except OSError:
            left_out.append({"name": name, "why": "It is no longer where it was, so it was not filed. Scan again."})
            continue
        if is_cloud_only(it.src, st):
            left_out.append({"name": name, "why": "It is now in iCloud, not on this Mac, so it was not filed."})
            continue
        if not stat.S_ISREG(st.st_mode):
            left_out.append({"name": name, "why": "It is not a plain file, so it was not filed."})
            continue
        if not it.dest.parent.is_dir():
            left_out.append({"name": name, "why": f"The {it.dest.parent.name} folder is no longer in your "
                                                  "library, so it was not filed. Scan again."})
            continue
        key = str(it.dest).casefold()
        if os.path.lexists(it.dest) or key in reserved:
            left_out.append({"name": name, "why": f"A file named {it.dest.name} is now in {it.dest.parent.name}, "
                                                  "so it was not filed. Scan again to choose another name."})
            continue
        reserved.add(key)
        t = facts.find(it.src) if facts is not None else None
        known[str(it.src)] = t is not None
        good.append(it)
    return good, left_out, known


def build_plan(ctx, items, known: dict, *, rekordbox: bool) -> Plan:
    """One run of COPY-IN actions; with Rekordbox, a new file's track row, Genre and
    place at the end of its genre playlist (the track-add carries the source, used only
    for the rehearsal; the row holds the final path)."""
    holding = ctx.settings.holding
    actions = [Action(COPY_IN, it.src, it.dest, f"new music: {it.genre}", holding=holding) for it in items]
    edits = []
    if rekordbox:
        for it in items:
            if known.get(str(it.src)):
                continue  # its rows follow the file (relinks come from the copy-in itself)
            edits.append(AddTrack(str(it.dest), source=str(it.src)))
            edits.append(SetGenre(it.genre, track_path=str(it.dest)))
            if it.playlist_id:
                edits.append(AddToPlaylist(track_path=str(it.dest), playlist_id=it.playlist_id))
    return Plan(library_root=ctx.library, actions=actions, rekordbox_db=rekordbox,
                rb_edits=[edit_to_dict(e) for e in edits] or None)


def left_alone_rows(scan, filed: set[str]) -> list[dict]:
    """Every file of the scan that was not filed, with the reason (N7)."""
    out = []
    for r in scan.rows:
        if str(r.path) in filed:
            continue
        if r.group in ("new", "possible"):
            if r.group == "possible" and r.reason:
                why = f"Not ticked (a possible duplicate). {r.reason}"
            else:
                why = "No genre was chosen for it." if not r.genre else "It was not ticked."
        else:
            why = r.reason or ""
        out.append({"name": r.path.name, "why": why})
    return out


def _shown(path: Path, home: Path | None) -> str:
    try:
        return "~/" + str(Path(path).relative_to(home)) if home is not None else str(path)
    except ValueError:
        return str(path)


def describe_filing(j, *, rekordbox: bool, known: dict, left: list[dict], notices: list[str],
                    holding: Path, home: Path | None = None) -> dict:
    """The result of a filing run, in plain words (N7)."""
    done = [e for e in j.actions if e.action.kind == COPY_IN and e.status == DONE]
    folders = Counter(e.action.dest.parent.name for e in done)
    where = ", ".join(f"{n} into {f}" for f, n in sorted(folders.items(), key=lambda kv: (-kv[1], kv[0])))
    headline = (f"Filed {_plural(len(done), 'track')}: {where}." if done else "Nothing was filed.")
    held = [e for e in done if (e.copy or {}).get("original") == "held"]
    kept = [e for e in done if (e.copy or {}).get("original") == "kept"]
    originals = []
    if held:
        originals.append(f"{'The original is' if len(held) == 1 else 'The originals are'} in the holding folder "
                         f"({_shown(holding / j.run_id, home)}). Empty it yourself in Finder when you are happy with the "
                         "library copies.")
    if kept:
        originals.append(f"{_plural(len(kept), 'original')} stayed where {'it was' if len(kept) == 1 else 'they were'}: "
                         "the holding folder is on another drive.")
    if not rekordbox:
        rb = NO_REKORDBOX
    else:
        follow = sum(1 for e in done if known.get(str(e.action.src)))
        added = len(done) - follow
        bits = []
        if follow:
            bits.append(f"{_plural(follow, 'track')} already in your Collection followed {'its file' if follow == 1 else 'their files'}")
        if added:
            bits.append(f"{_plural(added, 'new track')} {'was' if added == 1 else 'were'} added to your Collection, "
                        f"{'with its genre and at the end of its' if added == 1 else 'each with its genre and at the end of its'} "
                        "genre playlist")
        rb = "Rekordbox was updated: " + "; ".join(bits) + "." if bits else "Rekordbox was not changed."
        if (j.rekordbox_db or {}).get("post_swap"):
            rb += " " + POST_SWAP_WARNING
    return {"ok": True, "run_id": j.run_id, "headline": headline, "filed": len(done),
            "folders": [{"folder": f, "count": n} for f, n in sorted(folders.items())],
            "files": [{"name": e.action.src.name, "dest_folder": e.action.dest.parent.name,
                       "dest_name": e.action.dest.name} for e in done],
            "originals": originals, "rekordbox": rb, "notes": notices,
            "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "undo": True,
            "finished": time.time()}


def file_job(ctx, scan, items, lock):
    """The job that files the preview's items. ``lock`` (the app's apply lock) is held
    by the route for this job and released here when it ends."""
    from .nm_routes import scan_job

    def run(h):
        try:
            result = _file(ctx, scan, items, h)
        finally:
            lock.release()
        ctx.newmusic_result = result
        if result.get("run_id"):  # files changed: read the library and the Downloads again
            h.progress(0, 0, "Looking again")
            try:
                scan_job(ctx, rebuild=True)(h)
            except Exception:  # the result stands; the page offers Scan
                ctx.index = ctx.newmusic = ctx.newmusic_preview = None
        return result
    return run


def _file(ctx, scan, items, h) -> dict:
    h.progress(0, len(items), "Checking the preview again")
    state, sentence = ctx.library_state()
    if state != "ready":
        return {"ok": False, "message": f"Nothing was filed. {sentence}", "finished": time.time()}
    guard = guard_now(ctx)
    if not guard["ok"]:
        return {"ok": False, "message": "Nothing was filed: Rekordbox must be closed first.",
                "reasons": guard["reasons"], "finished": time.time()}
    good, left_out, known = revalidate(ctx, items)
    left = left_out + left_alone_rows(scan, {str(it.src) for it in items})
    if not good:
        return {"ok": False, "message": "Nothing was filed: none of the ticked tracks can be filed now.",
                "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "finished": time.time()}
    rekordbox = guard["found"]
    plan = build_plan(ctx, good, known, rekordbox=rekordbox)
    h.point_of_no_return()
    if rekordbox:
        h.progress(0, len(good), "Backing up your Rekordbox library and preparing its changes")
    notices: list[str] = []
    try:
        j = apply_plan(plan, ctx.runs_dir(), rb_live=ctx.facts.live_db() if rekordbox else None,
                       rb_probes=ctx.probes, notices=notices,
                       progress=lambda d, t, lab: h.progress(d, t, f"Filing {lab}"))
    except PartialApplyError as exc:
        cause = str(exc.__cause__ or exc)
        rb = " Rekordbox was not changed." if rekordbox else ""
        return {"ok": False, "partial": True, "run_id": exc.run_id, "undo": True,
                "message": (f"Filing stopped partway: {cause} Nothing is lost: each original is where it was "
                            f"or in the holding folder.{rb} Press Undo to put everything back."),
                "notes": notices, "finished": time.time()}
    except DbSwapError as exc:
        return {"ok": False, "run_id": exc.run_id, "undo": False,
                "message": (f"{exc.__cause__ or exc} Open the Runs page: it checks the run first, and then "
                            "offers Undo."), "notes": notices, "finished": time.time()}
    except EngineError as exc:
        return {"ok": False, "message": f"Nothing was filed and nothing was changed: {exc}", "notes": notices,
                "finished": time.time()}
    return describe_filing(j, rekordbox=rekordbox, known=known, left=left, notices=notices,
                           holding=ctx.settings.holding, home=ctx.home)


def describe_undo(j) -> dict:
    """The words for an undone filing run (Runs page and the New music page)."""
    copied = [e for e in j.actions if e.action.kind == COPY_IN]
    back = [e for e in copied if e.status == REVERTED]
    undone = sorted({str(Path(e.copy["undone"]).parent) for e in back if (e.copy or {}).get("undone")})
    msg = (f"Undone: {_plural(len(back), 'filed track')} taken back out of your library. "
           f"{'The original is' if len(back) == 1 else 'The originals are'} back where "
           f"{'it was' if len(back) == 1 else 'they were'}")
    if undone:
        msg += f"; the library {'copy is' if len(back) == 1 else 'copies are'} in the run's undone folder (never deleted)"
    msg += "."
    last = ((j.rekordbox_db or {}).get("undos") or [{}])[-1]
    if last.get("outcome") == "swapped":
        msg += " Rekordbox was put back too."
    plan = last.get("undo_plan") or {}
    added = len(plan.get("remove_in_rekordbox") or [])
    if added:
        msg += (f" {'The track' if added == 1 else f'The {added} tracks'} this filing added to your Rekordbox "
                f"Collection {'stays' if added == 1 else 'stay'} there, pointing at "
                f"{'its original' if added == 1 else 'their originals'} again; remove "
                f"{'it' if added == 1 else 'them'} inside Rekordbox if you want.")
    return {"message": msg, "notes": list(j.undo_notes), "undone_folder": undone[0] if undone else None}


def describe_copy_ins(j) -> list[str]:
    """Parts of the Runs page's line for a run with copy-ins."""
    parts = []
    done = sum(1 for e in j.actions if e.action.kind == COPY_IN and e.status == DONE)
    kept = sum(1 for e in j.actions if e.action.kind == COPY_IN and e.status == DONE
               and (e.copy or {}).get("original") == "kept")
    if done:
        parts.append(f"filed {_plural(done, 'new track')} into the library"
                     + (" (the originals went to the holding folder)" if done > kept else ""))
    if kept:
        parts.append(f"{_plural(kept, 'original')} stayed where {'it was' if kept == 1 else 'they were'} "
                     "(the holding folder is on another drive)")
    back = sum(1 for e in j.actions if e.action.kind == COPY_IN and e.status == REVERTED)
    if back:
        parts.append(f"{_plural(back, 'filed track')} taken back out of the library (the originals are back "
                     "where they were)")
    return parts


__all__ = ["guard_now", "apply_view", "file_job", "describe_undo", "describe_copy_ins", "CANNOT_STOP"]
