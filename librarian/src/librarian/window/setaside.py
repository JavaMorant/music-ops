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

from ..engine import EngineError, PartialApplyError, apply_plan
from ..journal import DONE, new_run_id
from ..model import QUARANTINE, Action, Plan
from ..paths import QUARANTINE_DIRNAME, norm_key, quarantine_dest
from ..rb_db import POST_SWAP_WARNING, MergeStats, MoveHistory, MoveMyTags, MovePlaces, edit_to_dict
from .duplicates import _cues_left, problems
from .clearing import fewer_behind, follow_counts, missing_todo, more_behind, moved_words
from .filing import _plural, apply_stopped, guard_now, plain_cause
from .metacache import is_cloud_only
from .words import size_words

CANNOT_STOP = ("Setting aside cannot be stopped once it has started changing things. It finishes by itself, and "
               "you can undo it afterwards.")
NO_REKORDBOX = "No Rekordbox library was found on this Mac: only the files were set aside."
RB_UNREADABLE = ("Rekordbox's library could not be read just now, so the app cannot tell which copies it knows. "
                 "Nothing was set aside. Press Refresh on the Home page, then try again.")
LEFT_ALONE_SHOWN = 200
SCAN_AGAIN = "Scan again to see it."
COLLECTION_CHANGED = ("Since the preview, Rekordbox's Collection changed for this copy or the copy that stays, so what "
                      "the preview said about Rekordbox is no longer what would happen, and this copy was not set "
                      f"aside. {SCAN_AGAIN}")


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
    again: a copy the Collection knows is never set aside for one it does not know; L4a:
    a copy whose preview line no longer holds, because the Collection knows it or the
    copy that stays differently now, or because more or fewer of its cues would stay
    behind, is left out with a sentence)."""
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
        if why is None and facts is not None:  # L4a: the preview line's branch and its cues behind
            both = a is not None and k is not None  # the preview's line: LINE_BOTH or only the file moves
            if both != (it.rb_track_id is not None and it.rb_keep_id is not None):
                why = COLLECTION_CHANGED
            else:
                n = _cues_left(facts, it.src, it.keep) if both else 0
                if n > it.lacking:
                    why = more_behind(n, folder="set-aside folder", done="set aside", again=SCAN_AGAIN)
                elif n < it.lacking:
                    why = fewer_behind(n, it.lacking, done="set aside", again=SCAN_AGAIN)
        if why:
            left_out.append({"name": it.src.name, "why": why})
            continue
        good.append((it, a is not None, k is not None))
    return good, left_out


def build_plan(ctx, good, *, rekordbox: bool) -> tuple[Plan, dict]:
    """One run: every copy into the set-aside folder (``<library>/_quarantine``), never
    onto anything; with Rekordbox, for each copy the Collection knows, everything that can
    follow goes to the copy that stays (L1): its playlist places (edit 6), one edit 7 per
    copy that stays naming every copy merged into it, its My Tags (edit 8) and its history
    (edit 9)."""
    lib = ctx.library
    reserved: set[str] = set()
    actions, places, tags, history, merges, both = [], [], [], [], {}, []
    for it, a_known, k_known in good:
        dest = quarantine_dest(lib, it.src.name, reserved)
        reserved.add(norm_key(dest))
        actions.append(Action(QUARANTINE, it.src, dest, f"a true copy of {it.keep.name} (set aside, never deleted)"))
        if rekordbox and a_known and k_known:
            places.append(MovePlaces(str(dest), str(it.keep)))
            tags.append(MoveMyTags(str(dest), str(it.keep)))
            history.append(MoveHistory(str(dest), str(it.keep)))
            merges.setdefault(str(it.keep), []).append(str(dest))
            both.append(str(it.src))
    edits = places + [MergeStats(d, k) for k, d in merges.items()] + tags + history
    plan = Plan(library_root=lib, actions=actions, rekordbox_db=rekordbox,
                rb_edits=[edit_to_dict(e) for e in edits] or None)
    return plan, {"both": both}


def rekordbox_words(j, *, rekordbox: bool) -> str:
    """What moved in Rekordbox, in his terms (D4, L5): playlist places, plays and ratings,
    and My Tags and history when any moved."""
    if not rekordbox:
        return NO_REKORDBOX
    section = j.rekordbox_db
    edits = (section or {}).get("edits", [])
    followed = sum(1 for r in edits if r["type"] == "relink" and r["rows"])
    if not followed:
        rb = "Rekordbox was not changed: none of these copies is in your Collection."
    else:
        c = follow_counts(j, kinds=("quarantine",))
        bits = [f"{'its entry' if followed == 1 else f'the entries of {followed} copies'} followed "
                f"{'it' if followed == 1 else 'them'} into the set-aside folder, so nothing points at a missing file",
                moved_words(c, "the copy that stays")]
        rb = "Rekordbox was updated: " + "; ".join(bits) + "."
        choices = sorted({r["keeper_choice"] for r in edits if r.get("keeper_choice")})
        if choices:
            rb += " " + " ".join(choices)
    if (section or {}).get("post_swap"):
        rb += " " + POST_SWAP_WARNING
    return rb


def describe_setaside(j, *, rekordbox: bool, both: set, left: list[dict], notices: list[str], library: Path,
                      sizes: dict, left_cues: int = 0) -> dict:
    done = [e for e in j.actions if e.action.kind == QUARANTINE and e.status == DONE]
    freed = sum(sizes.get(str(e.action.src), 0) for e in done)
    headline = (f"Set aside {_plural(len(done), 'file')} (never deleted), {size_words(freed)} in all."
                if done else "Nothing was set aside.")
    where = (f"{'It is' if len(done) == 1 else 'They are'} in your library's set-aside folder, the folder "
             f'"{QUARANTINE_DIRNAME}" at the top of your library. Empty it yourself in Finder when you are happy '
             "with the copies that stay; the space is freed then.") if done else ""
    outside = [e for e in done if str(e.action.src) not in both]
    notes = list(notices)
    if rekordbox and outside:
        notes.append(f"{_plural(len(outside), 'copy', 'copies')} {'was' if len(outside) == 1 else 'were'} not in "
                     "your Collection: only the file moved.")
    if rekordbox and left_cues:
        notes.append(f"{_plural(left_cues, 'cue')} stayed with the spare {'entry' if left_cues == 1 else 'entries'} "
                     "in the set-aside folder, as the preview said: cues do not move.")
    todo = (missing_todo(follow_counts(j, kinds=("quarantine",)), "set-aside folder", QUARANTINE_DIRNAME)
            if rekordbox else None)
    if todo:
        notes.append(todo)
    from .undowords import undo_question

    return {"ok": True, "run_id": j.run_id, "headline": headline, "set_aside": len(done), "freed": freed,
            "freed_words": size_words(freed), "where": where,
            "rekordbox": rekordbox_words(j, rekordbox=rekordbox),
            "files": [{"name": e.action.src.name, "folder": _folder(e.action.src, library), "keep": _keep_name(e)}
                      for e in done],
            "notes": notes, "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "undo": True,
            "undo_question": undo_question(j), "finished": time.time()}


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
                n = scan.cues_left(f, g.keep)
                held = (f": its Rekordbox entry has {_plural(n, 'cue')} that the copy that stays does not have, and "
                        "cues do not move" if n else "")
                out.append({"name": scan.files[f].name, "why": f"Not ticked, so it stays in {scan.files[f].folder}{held}."})
    for p in scan.pairs:
        if not p.ticked:
            a, b = scan.files[p.a], scan.files[p.b]
            out.append({"name": f"{a.name} ({a.folder}) and {b.name} ({b.folder})",
                        "why": "A pair to check that you did not tick: both stay."})
    return out


def _keep_name(entry) -> str:
    r = entry.action.reason
    return r.removeprefix("a true copy of ").split(" (set aside")[0] if r.startswith("a true copy of ") else ""


def setaside_job(ctx, scan, items, lock, preview_id: str | None = None):
    """The job that sets the preview's copies aside. ``lock`` (the app's apply lock) is
    held by the route for this job and released here when it ends."""
    from .dup_routes import _LOCK, scan_job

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
        elif result.get("stale"):  # a line changed since the preview: it goes, with its button
            with _LOCK:
                if ctx.duplicates_preview is not None and ctx.duplicates_preview.get("id") == preview_id:
                    ctx.duplicates_preview = None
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
    if guard.get("latched"):
        return {"ok": False, "message": f"Nothing was set aside. {guard['reasons'][0]}", "finished": time.time()}
    if not guard["ok"]:
        return {"ok": False, "message": "Nothing was set aside: Rekordbox must be closed first.",
                "reasons": guard["reasons"], "finished": time.time()}
    rekordbox = guard["found"]
    if rekordbox and (ctx.facts.current() is None or ctx.facts.state != "ready"):
        return {"ok": False, "message": RB_UNREADABLE, "finished": time.time()}
    good, left_out = revalidate(ctx, items)
    left = left_out + unticked(scan, {str(it.src) for it in items})
    if not good:
        return {"ok": False, "message": "Nothing was set aside: none of the ticked copies can be set aside now.",
                "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "stale": len(left_out),
                "finished": time.time()}
    plan, info = build_plan(ctx, good, rekordbox=rekordbox)
    sizes = {str(it.src): it.size for it, _a, _k in good}
    h.point_of_no_return()
    if rekordbox:
        h.progress(0, len(good), "Backing up your Rekordbox library and preparing its changes")
    notices: list[str] = []
    began: list[int] = []  # the engine reports each file as it starts on it: the run has begun
    run_id = new_run_id()

    def progress(done, total, label):
        began.append(done)
        h.progress(done, total, f"Setting aside {label}")

    try:
        # G16: no hidden second copy of a file it only moves (a set-aside file is renamed, never
        # rewritten; the set-aside folder is its safety copy). The Rekordbox library's backup stays.
        j = apply_plan(plan, ctx.runs_dir(), backup=False, rb_live=ctx.facts.live_db() if rekordbox else None,
                       rb_probes=ctx.probes, notices=notices, run_id=run_id, progress=progress)
    except PartialApplyError as exc:
        cause = plain_cause(exc.__cause__ or exc, ctx.library)
        rb = " Rekordbox was not changed." if rekordbox else ""
        undo = ("Plug the drive back in, then press Undo (here or on the Runs page) to put everything back."
                if ctx.library is not None and not ctx.library.is_dir() else "Press Undo to put everything back.")
        from .undowords import undo_question

        return {"ok": False, "partial": True, "run_id": exc.run_id, "undo": True,
                "message": (f"Setting aside stopped partway: {cause} Nothing is lost: each copy is where it was or "
                            f"in the set-aside folder.{rb} {undo}"),
                "undo_question": undo_question(exc.journal), "notes": notices, "finished": time.time()}
    except (EngineError, OSError) as exc:  # the swap, nothing changed, or the drive gone at the last record
        said = apply_stopped(ctx, exc, doing="Setting aside", nothing="Nothing was set aside", run_id=run_id,
                             began=bool(began))
        if "run_id" not in said:  # nothing changed: what was left alone is still shown
            said.update(left_alone=left[:LEFT_ALONE_SHOWN], left_alone_count=len(left))
        return {**said, "notes": notices, "finished": time.time()}
    left_cues = sum(it.lacking for it, a, k in good if a and k)
    return describe_setaside(j, rekordbox=rekordbox, both=set(info["both"]), left=left, notices=notices,
                             library=ctx.library, sizes=sizes, left_cues=left_cues)


# --- after the run: the Runs page's words (the undo's own are undowords.py, U2) ---------------------
def describe_rekordbox_edits(j, *, keeper: str = "the copy that stays") -> str | None:
    """Runs page: what a set-aside (or clearing) run did in Rekordbox, in his terms (L5), or
    None. ``keeper``: what the page calls the copy that stays ("your library copy" when
    copies were cleared from Downloads)."""
    c = follow_counts(j, kinds=("hold", "quarantine"))
    took = None
    if c["took"]:
        n, s = c["took"], c["spare"]
        spare = ("your library copy's spare entry" if s == 1 and n == 1
                 else _plural(s, "spare entry", "spare entries") + " of your library copies")
        took = (f"The Rekordbox {'entry' if n == 1 else 'entries'} you use moved onto your library "
                f"{'copy' if n == 1 else 'copies'} for {_plural(n, 'cleared copy', 'cleared copies')}"
                + (f"; {spare} went into the holding folder" if s else "") + ".")
    if not c["places"] and not c["merged"] and not c["tags"] and not c["history"]:
        return took
    moved = moved_words(c, keeper, detail=False)
    return " ".join(x for x in (took, moved[0].upper() + moved[1:] + ".") if x)


__all__ = ["setaside_job", "describe_rekordbox_edits", "CANNOT_STOP", "size_words"]
