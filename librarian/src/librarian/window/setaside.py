"""Setting duplicates aside: the Duplicates page's Apply and its result (window rulings
D4, D5, G5, G7, G10, G11, G12), built the way filing is (``filing.py``).

Apply starts a job from the last preview. Under the apply lock the job checks the
ticks again (the Collection rule included, with Rekordbox read afresh), then builds one
plan of set-aside moves into the library's set-aside folder (``engine.apply_plan``)
with ``rekordbox_db=True`` when there is a Rekordbox library: each set-aside file's
rows follow it (the writer derives that from the moves), then its playlist places move
to the copy that stays (writer edit 6), then its plays and rating are merged into the
copy that stays (edit 7). A copy not in the Collection is only moved. From the point it
starts changing things it cannot be cancelled. The result says how many were set aside
(never deleted), how much space that is, what moved in Rekordbox in plain words, what
was left alone and why, and offers Undo. The scan is read again afterwards.
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from ..engine import DbSwapError, EngineError, PartialApplyError, apply_plan
from ..journal import DONE, REVERTED
from ..model import QUARANTINE, Action, Plan
from ..paths import QUARANTINE_DIRNAME, norm_key, quarantine_dest
from ..rb_db import POST_SWAP_WARNING, MergeStats, MovePlaces, edit_to_dict
from .duplicates import problems
from .filing import _plural, guard_now, plain_cause
from .metacache import is_cloud_only

CANNOT_STOP = ("Setting aside cannot be stopped once it has started changing things. It finishes by itself, and "
               "you can undo it afterwards.")
NO_REKORDBOX = "No Rekordbox library was found on this Mac: only the files were set aside."
RB_UNREADABLE = ("Rekordbox's library could not be read just now, so the app cannot tell which copies it knows. "
                 "Nothing was set aside. Press Refresh on the Home page, then try again.")
LEFT_ALONE_SHOWN = 200


def size_words(n: int) -> str:
    for unit, div in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n} bytes"


def _bad_file(path: Path) -> str | None:
    try:
        st = os.lstat(path)
    except OSError:
        return "is no longer there"
    if is_cloud_only(path, st):
        return "is now in iCloud, not on this Mac"
    if not stat.S_ISREG(st.st_mode):
        return "is not a plain file"
    return None


def revalidate(ctx, items) -> tuple[list[tuple], list[dict]]:
    """Under the apply lock: which preview items can still be set aside, with what
    Rekordbox knows now about each copy, and why the others cannot (the Collection rule
    again: a copy the Collection knows is never set aside for one it does not know)."""
    facts = ctx.facts.current() if ctx.facts.live_db() is not None else None
    good, left_out = [], []
    for it in items:
        why = None
        for p, who in ((it.src, it.src.name), (it.keep, f"The copy that stays ({it.keep.name})")):
            bad = _bad_file(p)
            if bad:
                why = (f"It {bad}, so it was not set aside. Scan again." if p == it.src
                       else f"{who} {bad}, so this copy was not set aside. Scan again.")
                break
        a = facts.find(it.src) if facts is not None and why is None else None
        k = facts.find(it.keep) if facts is not None and why is None else None
        if why is None and a is not None and k is None:
            why = (f"It is in your Rekordbox Collection and the copy that stays ({it.keep.name}) is not, so it was "
                   "not set aside. Add the copy that stays to Rekordbox first, or keep this one.")
        if why:
            left_out.append({"name": it.src.name, "why": why})
            continue
        good.append((it, a is not None, k is not None))
    return good, left_out


def build_plan(ctx, good, *, rekordbox: bool) -> tuple[Plan, dict]:
    """One run: every copy into the set-aside folder (``<library>/_quarantine``), never
    onto anything; with Rekordbox, edit 6 for each copy the Collection knows, and one
    edit 7 per copy that stays, naming every copy merged into it."""
    lib = ctx.library
    reserved: set[str] = set()
    actions, places, merges, both = [], [], {}, []
    for it, a_known, k_known in good:
        dest = quarantine_dest(lib, it.src.name, reserved)
        reserved.add(norm_key(dest))
        actions.append(Action(QUARANTINE, it.src, dest, f"a true copy of {it.keep.name} (set aside, never deleted)"))
        if rekordbox and a_known and k_known:
            places.append(MovePlaces(str(dest), str(it.keep)))
            merges.setdefault(str(it.keep), []).append(str(dest))
            both.append(str(it.src))
    edits = places + [MergeStats(d, k) for k, d in merges.items()]
    plan = Plan(library_root=lib, actions=actions, rekordbox_db=rekordbox,
                rb_edits=[edit_to_dict(e) for e in edits] or None)
    return plan, {"both": both}


def rekordbox_words(section: dict | None, *, rekordbox: bool) -> str:
    """What moved in Rekordbox, in plain words (D4)."""
    if not rekordbox:
        return NO_REKORDBOX
    edits = (section or {}).get("edits", [])
    followed = sum(1 for r in edits if r["type"] == "relink" and r["rows"])
    places = [r for r in edits if r["type"] == "repoint"]
    removed = sum(1 for r in places if r["mode"] == "removed")
    merged = sum(len(r.get("dropped_ids") or [r.get("dropped_id")]) for r in edits if r["type"] == "merge_stats")
    if not followed:
        rb = "Rekordbox was not changed: none of these copies is in your Collection."
    else:
        bits = [f"{'its entry' if followed == 1 else f'the entries of {followed} copies'} followed "
                f"{'it' if followed == 1 else 'them'} into the set-aside folder, so nothing points at a missing file",
                f"playlist places moved to the copy that stays: {len(places)}"
                + (f" ({removed} of them {'was' if removed == 1 else 'were'} already there, so the extra "
                   f"{'entry was' if removed == 1 else 'entries were'} taken out)" if removed else ""),
                f"plays and ratings merged: {merged}"]
        rb = "Rekordbox was updated: " + "; ".join(bits) + "."
        choices = sorted({r["keeper_choice"] for r in edits if r.get("keeper_choice")})
        if choices:
            rb += " " + " ".join(choices)
    if (section or {}).get("post_swap"):
        rb += " " + POST_SWAP_WARNING
    return rb


def describe_setaside(j, *, rekordbox: bool, both: set, left: list[dict], notices: list[str], library: Path,
                      sizes: dict) -> dict:
    done = [e for e in j.actions if e.action.kind == QUARANTINE and e.status == DONE]
    freed = sum(sizes.get(str(e.action.src), 0) for e in done)
    headline = (f"Set aside {_plural(len(done), 'file')} (never deleted), freeing {size_words(freed)}."
                if done else "Nothing was set aside.")
    where = (f"{'It is' if len(done) == 1 else 'They are'} in the set-aside folder ({library / QUARANTINE_DIRNAME}). "
             "Empty it yourself in Finder when you are happy with the copies that stay.") if done else ""
    outside = [e for e in done if str(e.action.src) not in both]
    notes = list(notices)
    if rekordbox and outside:
        notes.append(f"{_plural(len(outside), 'copy', 'copies')} {'was' if len(outside) == 1 else 'were'} not in "
                     "your Collection: only the file moved.")
    return {"ok": True, "run_id": j.run_id, "headline": headline, "set_aside": len(done), "freed": freed,
            "freed_words": size_words(freed), "where": where,
            "rekordbox": rekordbox_words(j.rekordbox_db, rekordbox=rekordbox),
            "files": [{"name": e.action.src.name, "folder": _folder(e.action.src, library), "keep": _keep_name(e)}
                      for e in done],
            "notes": notes, "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "undo": True,
            "finished": time.time()}


def _folder(path: Path, library: Path) -> str:
    try:
        rel = path.parent.relative_to(library)
    except ValueError:
        return str(path.parent)
    return str(rel) if str(rel) != "." else "(top of your library)"


def unticked(scan, aside: set[str]) -> list[dict]:
    """What the scan offered and he did not tick: it stays where it is (D4's "left alone")."""
    out = []
    for g in scan.groups:
        for f in g.files:
            if f != g.keep and f not in g.ticked and str(scan.files[f].path) not in aside:
                out.append({"name": scan.files[f].name, "why": f"Not ticked, so it stays in {scan.files[f].folder}."})
    for p in scan.pairs:
        if not p.ticked:
            a, b = scan.files[p.a], scan.files[p.b]
            out.append({"name": f"{a.name} ({a.folder}) and {b.name} ({b.folder})",
                        "why": "A pair to check that you did not tick: both stay."})
    return out


def _keep_name(entry) -> str:
    r = entry.action.reason
    return r.removeprefix("a true copy of ").split(" (set aside")[0] if r.startswith("a true copy of ") else ""


def setaside_job(ctx, scan, items, lock):
    """The job that sets the preview's copies aside. ``lock`` (the app's apply lock) is
    held by the route for this job and released here when it ends."""
    from .dup_routes import scan_job

    def run(h):
        try:
            result = _set_aside(ctx, scan, items, h)
        finally:
            lock.release()
        ctx.duplicates_result = result
        if result.get("run_id"):  # files changed: read the library again and scan again
            h.progress(0, 0, "Looking again")
            try:
                scan_job(ctx, rebuild=True)(h)
            except Exception:  # the result stands; the page offers Scan
                ctx.index = ctx.duplicates = ctx.duplicates_preview = None
        return result
    return run


def _set_aside(ctx, scan, items, h) -> dict:
    h.progress(0, len(items), "Checking the preview again")
    state, sentence = ctx.library_state()
    if state != "ready":
        return {"ok": False, "message": f"Nothing was set aside. {sentence}", "finished": time.time()}
    why = problems(scan)  # the ticks may have gone stale (the Collection rule included)
    if why:
        return {"ok": False, "message": f"Nothing was set aside: {why}", "finished": time.time()}
    guard = guard_now(ctx)
    if not guard["ok"]:
        return {"ok": False, "message": "Nothing was set aside: Rekordbox must be closed first.",
                "reasons": guard["reasons"], "finished": time.time()}
    rekordbox = guard["found"]
    if rekordbox and (ctx.facts.current() is None or ctx.facts.state != "ready"):
        return {"ok": False, "message": RB_UNREADABLE, "finished": time.time()}
    good, left = revalidate(ctx, items)
    left += unticked(scan, {str(it.src) for it in items})
    if not good:
        return {"ok": False, "message": "Nothing was set aside: none of the ticked copies can be set aside now.",
                "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "finished": time.time()}
    plan, info = build_plan(ctx, good, rekordbox=rekordbox)
    sizes = {str(it.src): it.size for it, _a, _k in good}
    h.point_of_no_return()
    if rekordbox:
        h.progress(0, len(good), "Backing up your Rekordbox library and preparing its changes")
    notices: list[str] = []
    try:
        j = apply_plan(plan, ctx.runs_dir(), rb_live=ctx.facts.live_db() if rekordbox else None,
                       rb_probes=ctx.probes, notices=notices,
                       progress=lambda d, t, lab: h.progress(d, t, f"Setting aside {lab}"))
    except PartialApplyError as exc:
        cause = plain_cause(exc.__cause__ or exc, ctx.library)
        rb = " Rekordbox was not changed." if rekordbox else ""
        undo = ("Plug the drive back in, then press Undo (here or on the Runs page) to put everything back."
                if ctx.library is not None and not ctx.library.is_dir() else "Press Undo to put everything back.")
        return {"ok": False, "partial": True, "run_id": exc.run_id, "undo": True,
                "message": (f"Setting aside stopped partway: {cause} Nothing is lost: each copy is where it was or "
                            f"in the set-aside folder.{rb} {undo}"),
                "notes": notices, "finished": time.time()}
    except DbSwapError as exc:
        return {"ok": False, "run_id": exc.run_id, "undo": False,
                "message": (f"{exc.__cause__ or exc} Open the Runs page: it checks the run first, and then "
                            "offers Undo."), "notes": notices, "finished": time.time()}
    except EngineError as exc:
        return {"ok": False, "message": f"Nothing was set aside and nothing was changed: {exc}", "notes": notices,
                "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "finished": time.time()}
    return describe_setaside(j, rekordbox=rekordbox, both=set(info["both"]), left=left, notices=notices,
                             library=ctx.library, sizes=sizes)


# --- after the run: the undo's words and the Runs page's ---------------------------------------
def describe_undo(j) -> dict:
    """The words for an undone set-aside run."""
    aside = [e for e in j.actions if e.action.kind == QUARANTINE]
    back = [e for e in aside if e.status == REVERTED]
    stay = [e for e in aside if e.status == DONE]  # left where it is: see the notes
    msg = "Undone:"
    if back or not stay:
        msg += (f" {_plural(len(back), 'set-aside copy', 'set-aside copies')} "
                f"{'is' if len(back) == 1 else 'are'} back where {'it was' if len(back) == 1 else 'they were'}.")
    if stay:
        msg += (f" {_plural(len(stay), 'set-aside copy', 'set-aside copies')} could not be put back: see below "
                "why.")
    last = ((j.rekordbox_db or {}).get("undos") or [{}])[-1]
    if last.get("outcome") == "swapped":
        places = sum(1 for r in last.get("reversals", []) if r["type"] in ("repoint_back", "entry_reinsert"))
        stats = sum(1 for r in last.get("reversals", []) if r["type"] == "stats_back")
        bits = ["each copy's entry points at it again"] if back else []
        if places:
            bits.append(f"playlist places given back to the set-aside copies: {places}")
        if stats:
            bits.append(f"plays and ratings taken back off the copies that stay: {stats}")
        if bits:
            msg += " Rekordbox was put back too: " + "; ".join(bits) + "."
        if stay:
            msg += (" In Rekordbox, the entries of the copies that could not be put back stay with them, and their "
                    "playlist places, plays and ratings stay with the copies that stay.")
    return {"message": msg, "notes": list(j.undo_notes)}


def describe_rekordbox_edits(section: dict | None) -> str | None:
    """Runs page: what a set-aside run did in Rekordbox, in plain words, or None."""
    edits = (section or {}).get("edits", [])
    places = sum(1 for r in edits if r["type"] == "repoint")
    merged = sum(len(r.get("dropped_ids") or [r.get("dropped_id")]) for r in edits if r["type"] == "merge_stats")
    if not places and not merged:
        return None
    return f"Playlist places moved to the copy that stays: {places}; plays and ratings merged: {merged}."


__all__ = ["setaside_job", "describe_undo", "describe_rekordbox_edits", "CANNOT_STOP", "size_words"]
