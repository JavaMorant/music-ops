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

The same run clears the copies he already has that he ticked (ruling N8): each moves
into ``<holding>/<run id>/`` (a HOLD action, never deleted); when Rekordbox has an
entry for it there, that entry follows it, and its playlist places, plays and rating
move to the entry of his library copy (writer edits 6 and 7).
"""

from __future__ import annotations

import os
import stat
import time
from collections import Counter
from pathlib import Path

from ..engine import DbSwapError, EngineError, PartialApplyError, apply_plan
from ..journal import DONE, REVERTED, new_run_id
from ..model import COPY_IN, HOLD, Action, Plan
from ..paths import norm_key
from ..rb_db import POST_SWAP_WARNING, AddToPlaylist, AddTrack, MergeStats, MovePlaces, SetGenre, edit_to_dict
from .metacache import is_cloud_only

NO_REKORDBOX = ("No Rekordbox library was found on this Mac: the files are filed and Rekordbox is not "
                "involved.")
READY = "Rekordbox is closed: it is updated together with the files."
CANNOT_STOP = ("Filing cannot be stopped once it has started changing things. It finishes by itself, and "
               "you can undo it afterwards.")
LEFT_ALONE_SHOWN = 200


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def plain_cause(exc: BaseException, library: Path | None) -> str:
    """Why a run stopped partway, as a sentence a DJ can act on (G10, G12): never raw
    errno text."""
    if library is not None and not Path(library).is_dir():
        return "The drive that holds your library was disconnected."
    if isinstance(exc, PermissionError):
        where = Path(exc.filename).name if getattr(exc, "filename", None) else "a folder"
        return f"The librarian was not allowed to write in {where}."
    if isinstance(exc, FileNotFoundError):
        name = Path(exc.filename).name if getattr(exc, "filename", None) else "A file"
        return f"{name} was no longer where it was."
    if isinstance(exc, OSError):
        return f"The disk answered: {exc.strerror or exc}."
    text = str(exc).strip()
    return text if text.endswith((".", "!", "?")) else text + "."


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
        if facts is not None and facts.find(it.dest) is not None:  # a track he lost, downloaded again
            left_out.append({"name": name, "why": (
                f"Rekordbox already has a track at {it.dest.parent.name}/{it.dest.name}, and its file is missing. "
                "In Rekordbox, use Relocate on that track and point it at this download (or remove that track "
                "from your Collection), then scan again. It was not filed.")})
            continue
        reserved.add(key)
        t = facts.find(it.src) if facts is not None else None
        known[str(it.src)] = t is not None
        good.append(it)
    return good, left_out, known


def revalidate_clears(ctx, clears) -> tuple[list, list[dict]]:
    """Under the apply lock: which ticked copies can still be cleared (N8), with what
    Rekordbox knows now about each copy and his library copy (the Collection rule)."""
    facts = ctx.facts.current() if ctx.facts.live_db() is not None else None
    good, left_out = [], []
    for c in clears:
        why = None
        try:
            st = os.lstat(c.src)
            if is_cloud_only(c.src, st) or not stat.S_ISREG(st.st_mode):
                why = "It is not a plain file on this Mac now, so it was not cleared."
        except OSError:
            why = "It is no longer where it was, so it was not cleared. Scan again."
        if why is None and not c.keep.is_file():
            why = f"Your library copy ({c.keep.name}) is no longer there, so this copy was not cleared. Scan again."
        a = facts.find(c.src) if facts is not None and why is None else None
        k = facts.find(c.keep) if facts is not None and why is None else None
        if why is None and a is not None and k is None:
            why = ("Rekordbox knows this copy and not your library copy, so it was not cleared. Add your library "
                   "copy to Rekordbox first.")
        if why:
            left_out.append({"name": c.src.name, "why": why})
            continue
        good.append((c, a is not None, k is not None))
    return good, left_out


def build_plan(ctx, items, known: dict, *, rekordbox: bool, clears=(), run_id: str | None = None) -> Plan:
    """One run of COPY-IN actions; with Rekordbox, a new file's track row, Genre and
    place at the end of its genre playlist (the track-add carries the source, used only
    for the rehearsal; the row holds the final path). Copies he already has that he
    ticked go first, as HOLD actions into ``<holding>/<run id>/``, with edits 6 and 7
    when Rekordbox knows both the copy and his library copy (N8)."""
    holding = ctx.settings.holding
    actions, edits, merges, taken = [], [], {}, set()
    for c, a_known, k_known in clears:
        dest = holding / run_id / c.src.name
        n = 2
        while norm_key(dest) in taken:
            dest = holding / run_id / f"{c.src.stem} ({n}){c.src.suffix}"
            n += 1
        taken.add(norm_key(dest))
        actions.append(Action(HOLD, c.src, dest, f"you already have it: {c.keep.name}", holding=holding))
        if rekordbox and a_known and k_known:
            edits.append(MovePlaces(str(dest), str(c.keep)))
            merges.setdefault(str(c.keep), []).append(str(dest))
    edits += [MergeStats(d, k) for k, d in merges.items()]
    actions += [Action(COPY_IN, it.src, it.dest, f"new music: {it.genre}", holding=holding) for it in items]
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
        elif r.group == "have":
            why = (f"{r.reason} {r.clear_block}" if r.clear_block
                   else f"{r.reason} Not ticked to clear, so it stays where it is.").strip()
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
                    holding: Path, home: Path | None = None, both: set | None = None) -> dict:
    """The result of a filing run, in plain words (N7), with the copies cleared (N8)."""
    done = [e for e in j.actions if e.action.kind == COPY_IN and e.status == DONE]
    cleared = [e for e in j.actions if e.action.kind == HOLD and e.status == DONE]
    folders = Counter(e.action.dest.parent.name for e in done)
    where = ", ".join(f"{n} into {f}" for f, n in sorted(folders.items(), key=lambda kv: (-kv[1], kv[0])))
    headline = (f"Filed {_plural(len(done), 'track')}: {where}." if done else "Nothing was filed." if not cleared
                else "")
    if cleared:
        headline = (headline + " " if headline else "") + (
            f"Cleared {_plural(len(cleared), 'copy', 'copies')} you already have into the holding folder "
            "(never deleted).")
    held = [e for e in done if (e.copy or {}).get("original") == "held"]
    kept = [e for e in done if (e.copy or {}).get("original") == "kept"]
    originals = []
    if held:
        what = "The original is" if len(held) == 1 else "The originals are"
        if cleared:
            what = (f"{'The original' if len(held) == 1 else 'The originals'} and the cleared "
                    f"{'copy are' if len(cleared) == 1 else 'copies are'}")
        originals.append(f"{what} in the holding folder ({_shown(holding / j.run_id, home)}). Empty it yourself "
                         "in Finder when you are happy with the library copies.")
    elif cleared:
        originals.append(f"The cleared {'copy is' if len(cleared) == 1 else 'copies are'} in the holding folder "
                         f"({_shown(holding / j.run_id, home)}). Empty it yourself in Finder when you are happy.")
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
        moved = [e for e in cleared if str(e.action.src) in (both or set())]
        if moved:
            places = sum(1 for r in (j.rekordbox_db or {}).get("edits", []) if r["type"] == "repoint")
            bits.append(f"the {'entry' if len(moved) == 1 else 'entries'} of {_plural(len(moved), 'cleared copy', 'cleared copies')} "
                        f"followed {'it' if len(moved) == 1 else 'them'} into the holding folder; playlist places "
                        f"moved to your library copies: {places}; plays and ratings merged: {len(moved)}")
        rb = "Rekordbox was updated: " + "; ".join(bits) + "." if bits else "Rekordbox was not changed."
        if (j.rekordbox_db or {}).get("post_swap"):
            rb += " " + POST_SWAP_WARNING
    return {"ok": True, "run_id": j.run_id, "headline": headline, "filed": len(done), "cleared": len(cleared),
            "folders": [{"folder": f, "count": n} for f, n in sorted(folders.items())],
            "files": [{"name": e.action.src.name, "dest_folder": e.action.dest.parent.name,
                       "dest_name": e.action.dest.name} for e in done],
            "cleared_files": [{"name": e.action.src.name, "from": _shown(e.action.src.parent, home)} for e in cleared],
            "originals": originals, "rekordbox": rb, "notes": notices,
            "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "undo": True,
            "finished": time.time()}


def file_job(ctx, scan, items, lock, clears=()):
    """The job that files the preview's items. ``lock`` (the app's apply lock) is held
    by the route for this job and released here when it ends."""
    from .nm_routes import scan_job

    def run(h):
        try:
            result = _file(ctx, scan, items, h, clears)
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


def _file(ctx, scan, items, h, clears=()) -> dict:
    h.progress(0, len(items) + len(clears), "Checking the preview again")
    state, sentence = ctx.library_state()
    if state != "ready":
        return {"ok": False, "message": f"Nothing was filed. {sentence}", "finished": time.time()}
    guard = guard_now(ctx)
    if not guard["ok"]:
        return {"ok": False, "message": "Nothing was filed: Rekordbox must be closed first.",
                "reasons": guard["reasons"], "finished": time.time()}
    rekordbox = guard["found"]
    if clears and rekordbox and (ctx.facts.current() is None or ctx.facts.state != "ready"):
        return {"ok": False, "message": ("Rekordbox's library could not be read just now, so the app cannot tell "
                                         "which copies it knows. Nothing was filed or cleared. Press Refresh on the "
                                         "Home page, then try again."), "finished": time.time()}
    good, left_out, known = revalidate(ctx, items)
    cleared, clear_out = revalidate_clears(ctx, clears)
    left = left_out + clear_out + left_alone_rows(scan, {str(it.src) for it in items} | {str(c.src) for c in clears})
    if not good and not cleared:
        return {"ok": False, "message": "Nothing was filed: none of the ticked tracks can be filed now.",
                "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "finished": time.time()}
    run_id = new_run_id()
    plan = build_plan(ctx, good, known, rekordbox=rekordbox, clears=cleared, run_id=run_id)
    both = {str(c.src) for c, a, k in cleared if a and k}
    h.point_of_no_return()
    if rekordbox:
        h.progress(0, len(good) + len(cleared), "Backing up your Rekordbox library and preparing its changes")
    notices: list[str] = []
    try:
        j = apply_plan(plan, ctx.runs_dir(), rb_live=ctx.facts.live_db() if rekordbox else None,
                       rb_probes=ctx.probes, notices=notices, run_id=run_id,
                       progress=lambda d, t, lab: h.progress(d, t, f"Filing {lab}"))
    except PartialApplyError as exc:
        cause = plain_cause(exc.__cause__ or exc, ctx.library)
        rb = " Rekordbox was not changed." if rekordbox else ""
        undo = ("Plug the drive back in, then press Undo (here or on the Runs page) to put everything back."
                if ctx.library is not None and not ctx.library.is_dir() else "Press Undo to put everything back.")
        return {"ok": False, "partial": True, "run_id": exc.run_id, "undo": True,
                "message": (f"Filing stopped partway: {cause} Nothing is lost: each original is where it was "
                            f"or in the holding folder.{rb} {undo}"),
                "notes": notices, "finished": time.time()}
    except DbSwapError as exc:
        return {"ok": False, "run_id": exc.run_id, "undo": False,
                "message": (f"{exc.__cause__ or exc} Open the Runs page: it checks the run first, and then "
                            "offers Undo."), "notes": notices, "finished": time.time()}
    except EngineError as exc:
        return {"ok": False, "message": f"Nothing was filed and nothing was changed: {exc}", "notes": notices,
                "finished": time.time()}
    return describe_filing(j, rekordbox=rekordbox, known=known, left=left, notices=notices,
                           holding=ctx.settings.holding, home=ctx.home, both=both)


def describe_undo(j) -> dict:
    """The words for an undone filing run (Runs page and the New music page). A file the
    undo had to leave where it is (its original gone, or its old place taken) is counted
    apart, and the notes below say why for each."""
    copied = [e for e in j.actions if e.action.kind == COPY_IN and e.status in (DONE, REVERTED)]
    back = [e for e in copied if e.status == REVERTED]
    stay = [e for e in copied if e.status == DONE]
    clears = [e for e in j.actions if e.action.kind == HOLD and e.status in (DONE, REVERTED)]
    held = [e for e in clears if e.status == REVERTED]
    still = [e for e in clears if e.status == DONE]
    undone = sorted({str(Path(e.copy["undone"]).parent) for e in back if (e.copy or {}).get("undone")})
    msg = "Undone:"
    if back or not (held or stay or still):
        msg += (f" {_plural(len(back), 'filed track')} taken back out of your library. "
                f"{'The original is' if len(back) == 1 else 'The originals are'} back where "
                f"{'it was' if len(back) == 1 else 'they were'}")
        if undone:
            msg += f"; the library {'copy is' if len(back) == 1 else 'copies are'} in the run's undone folder (never deleted)"
        msg += "."
    if stay:
        msg += (f" {_plural(len(stay), 'filed track')} {'stays' if len(stay) == 1 else 'stay'} in your library, as "
                f"{'it is' if len(stay) == 1 else 'they are'}: see below why.")
    if held:
        msg += (f" {_plural(len(held), 'cleared copy', 'cleared copies')} {'is' if len(held) == 1 else 'are'} back "
                f"where {'it was' if len(held) == 1 else 'they were'}.")
    if still:
        msg += (f" {_plural(len(still), 'cleared copy', 'cleared copies')} could not be put back: see below why.")
    last = ((j.rekordbox_db or {}).get("undos") or [{}])[-1]
    if last.get("outcome") == "swapped":
        msg += (" Rekordbox was put back too." if not (stay or still)
                else " Rekordbox was put back too, apart from the tracks that stay as they are.")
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
    held = sum(1 for e in j.actions if e.action.kind == HOLD and e.status == DONE)
    if held:
        parts.append(f"cleared {_plural(held, 'copy', 'copies')} you already have into the holding folder "
                     "(never deleted)")
    unheld = sum(1 for e in j.actions if e.action.kind == HOLD and e.status == REVERTED)
    if unheld:
        parts.append(f"{_plural(unheld, 'cleared copy', 'cleared copies')} put back where "
                     f"{'it was' if unheld == 1 else 'they were'}")
    return parts


__all__ = ["guard_now", "apply_view", "file_job", "describe_undo", "describe_copy_ins", "CANNOT_STOP"]
