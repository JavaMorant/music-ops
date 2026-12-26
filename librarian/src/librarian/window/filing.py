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
from ..rb_db import (POST_SWAP_WARNING, AddToPlaylist, AddTrack, MergeStats, MoveHistory, MoveMyTags, MovePlaces,
                     SetGenre, edit_to_dict)
from .clearing import PLAIN, TAKE, follow_counts, missing_todo, moved_words, took_words
from .metacache import is_cloud_only
from .newmusic import clear_items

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


# --- an apply that stopped where the engine has no "partway" words (after the gate's fix round) ---
APPLY_AT_END = ("{doing} was interrupted at its last step, after every change was made, while it recorded the "
                "run: {cause} {todo}")
APPLY_AT_SWAP = "{doing} was interrupted at its last step, while it updated your Rekordbox library: {cause} {todo}"
APPLY_TODO_DRIVE = "Plug the drive back in, then open the Runs page: it checks the run first, and then offers Undo."
APPLY_TODO = "Open the Runs page: it checks the run first, and then offers Undo."
NOT_BEGUN_TODO_DRIVE = "Plug the drive back in, then try again."


def drive_away(ctx) -> bool:
    return ctx.library is not None and not Path(ctx.library).is_dir()


def apply_stopped(ctx, exc: BaseException, *, doing: str, nothing: str, run_id: str | None,
                  began: bool) -> dict:
    """The result's words when an apply stops at its swap (DbSwapError), before its run is
    recorded (EngineError: nothing changed) or at a raw disk error the engine let through:
    before anything began (nothing changed) or at the run's last record, after every change
    was made. Of the same kind as an undo's (G10, G12): a drive that dropped out is said so,
    with what to do, never the raw error text. ``nothing``: "Nothing was filed" and the like."""
    away = drive_away(ctx)
    if isinstance(exc, DbSwapError):
        message = (APPLY_AT_SWAP.format(doing=doing, cause=plain_cause(exc, ctx.library), todo=APPLY_TODO_DRIVE)
                   if away else f"{exc.__cause__ or exc} {APPLY_TODO}")
        return {"ok": False, "run_id": exc.run_id, "undo": False, "message": message}
    if isinstance(exc, EngineError) or not began:
        why = (f"{plain_cause(exc, ctx.library)} {NOT_BEGUN_TODO_DRIVE}" if away
               else str(exc) if isinstance(exc, EngineError) else plain_cause(exc, ctx.library))
        return {"ok": False, "message": f"{nothing} and nothing was changed: {why}"}
    cause = plain_cause(exc, ctx.library)
    return {"ok": False, "run_id": run_id, "undo": False,
            "message": APPLY_AT_END.format(doing=doing, cause=cause, todo=APPLY_TODO_DRIVE if away else APPLY_TODO)}


def latch_refusal(ctx) -> str | None:
    """G14: the first-run latch's sentence while changes are switched off, else None."""
    from .settings import latch_refusal as refusal

    return refusal(getattr(ctx, "settings", None))


def refuse_while_latched(ctx) -> None:
    """For every route that can change a file or Rekordbox, before it does anything (a
    route dependency, so it answers before the request's body is even read): refused on
    the server with the latch's one sentence while the first run has not been done (G14)."""
    why = latch_refusal(ctx)
    if why:
        from fastapi import HTTPException

        raise HTTPException(409, why)


def guard_now(ctx) -> dict:
    """The shared status every apply asks before it starts (G7, G14): ``found`` (is there
    a Rekordbox library), ``ok`` (may the change start), the sentences to show, and
    ``latched`` while the first-run latch is off (then its one sentence, before the guard)."""
    from .. import rb_run

    latched = latch_refusal(ctx)
    if latched:
        return {"found": ctx.facts.live_db() is not None, "ok": False, "latched": True, "reasons": [latched]}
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
    if guard.get("latched"):  # G14: the button is disabled with the latch's sentence
        return {"enabled": False, "message": guard["reasons"][0], "guard": guard}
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
    """Under the apply lock: which ticked copies can still be cleared (N8), decided again
    from what Rekordbox knows now and from the audio as it is now (L2 to L4, L7: a file
    whose size or modified time has changed is read again). A copy whose decision is not
    the preview's, or whose preview line no longer holds in any other way (L4a: more or
    fewer cues behind, another warning, another entry its places go to), is left out with
    a sentence, and the rest are decided again without it, so nothing else changes. Returns
    ``[(preview item, item now)]`` and the left out."""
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
        if why:
            left_out.append({"name": c.src.name, "why": why})
            continue
        good.append(c)
    now, left = clear_items([(c.row_id, c.src, c.keep) for c in good], facts, ctx.cache().identity,
                            promised={c.row_id: c for c in good}, at="apply")
    by = {i.row_id: i for i in now}
    left_out += [{"name": src.name, "why": why} for src, why in left]
    return [(c, by[c.row_id]) for c in good if c.row_id in by], left_out


def build_plan(ctx, items, known: dict, *, rekordbox: bool, clears=(), run_id: str | None = None) -> Plan:
    """One run of COPY-IN actions; with Rekordbox, a new file's track row, Genre and
    place at the end of its genre playlist (the track-add carries the source, used only
    for the rehearsal; the row holds the final path). Copies he already has that he
    ticked go first, as HOLD actions into ``<holding>/<run id>/`` (N8): a copy whose entry
    takes his library copy carries the library copy and the proof (edit 10), and the
    library copy's old entry gives it everything of L1 (edits 6 to 9 from the holding
    place); any other copy Rekordbox knows gives its own entry's (L1). ``clears`` are
    ``(preview item, item now)`` pairs from ``revalidate_clears``."""
    holding = ctx.settings.holding
    actions, places, tags, history, merges, taken = [], [], [], [], {}, set()
    for c, now in clears:
        dest = holding / run_id / c.src.name
        n = 2
        while norm_key(dest) in taken:
            dest = holding / run_id / f"{c.src.stem} ({n}){c.src.suffix}"
            n += 1
        taken.add(norm_key(dest))
        reason = f"you already have it: {c.keep.name}"
        if rekordbox and now.kind == TAKE:
            actions.append(Action(HOLD, c.src, dest, reason, holding=holding, library_copy=c.keep, proof=now.proof))
            follow = now.spare  # the library copy's old entry is now at the holding place
        else:
            actions.append(Action(HOLD, c.src, dest, reason, holding=holding))
            follow = rekordbox and now.kind == PLAIN
        if follow:  # L1: everything that can follow, follows
            places.append(MovePlaces(str(dest), str(c.keep)))
            tags.append(MoveMyTags(str(dest), str(c.keep)))
            history.append(MoveHistory(str(dest), str(c.keep)))
            merges.setdefault(str(c.keep), []).append(str(dest))
    edits = places + [MergeStats(d, k) for k, d in merges.items()] + tags + history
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
                   else f"{r.reason} Not ticked to clear, so it stays where it is."
                   + (f" {r.clear_warn}" if r.clear_warn else "")).strip()
        else:
            why = r.reason or ""
        out.append({"name": r.path.name, "why": why})
    return out


def _shown(path: Path, home: Path | None) -> str:
    try:
        return "~/" + str(Path(path).relative_to(home)) if home is not None else str(path)
    except ValueError:
        return str(path)


def as_previewed(cleared) -> bool:
    """L4a: every copy cleared is as its preview line said (its branch, its cues behind,
    its warning), so the result may say "as the preview said"."""
    return all(now.kind == c.kind and now.lacking == c.lacking and now.warn == c.warn and now.spare == c.spare
               and now.rekordbox == c.rekordbox for c, now in cleared)


def _in_all(folder: Path) -> str:
    """", 8.2 MB in all": how much the files in this run's holding folder take, read from
    the disk (the words about space: the space is freed only when he empties it)."""
    from .words import size_words

    total = 0
    try:
        for p in folder.iterdir():
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
    except OSError:
        return ""
    return f", {size_words(total)} in all" if total else ""


def describe_filing(j, *, rekordbox: bool, known: dict, left: list[dict], notices: list[str],
                    holding: Path, home: Path | None = None, left_cues: int = 0, as_previewed: bool = True) -> dict:
    """The result of a filing run, in plain words (N7), with the copies cleared (N8) and,
    in his terms, what moved in Rekordbox (L5): when the entry he uses moved onto his
    library copy, what followed, and once what to do with spare entries after he empties
    the holding folder. ``left_cues``: cues he chose to leave on spare entries (L4);
    ``as_previewed``: whether every line went as the preview said (L4a), the only case in
    which the result says so."""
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
        originals.append(f"{what} in the holding folder ({_shown(holding / j.run_id, home)}){_in_all(holding / j.run_id)}. "
                         "Empty it yourself in Finder when you are happy with the library copies; the space is freed "
                         "then.")
    elif cleared:
        originals.append(f"The cleared {'copy is' if len(cleared) == 1 else 'copies are'} in the holding folder "
                         f"({_shown(holding / j.run_id, home)}){_in_all(holding / j.run_id)}. Empty it yourself in "
                         "Finder when you are happy; the space is freed then.")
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
        c = follow_counts(j)
        took = took_words(c)
        if took:
            bits.append(took)
        n = c["followed"]
        if n:
            bits.append(f"the {'entry' if n == 1 else 'entries'} of {_plural(n, 'cleared copy', 'cleared copies')} "
                        f"followed {'it' if n == 1 else 'them'} into the holding folder")
        if n or c["spare"]:
            bits.append(moved_words(c, "your library copies"))
        rb = "Rekordbox was updated: " + "; ".join(bits) + "." if bits else "Rekordbox was not changed."
        if (j.rekordbox_db or {}).get("post_swap"):
            rb += " " + POST_SWAP_WARNING
        if left_cues:
            notices = list(notices) + [
                f"{_plural(left_cues, 'cue')} stayed with the spare {'entry' if left_cues == 1 else 'entries'} in the "
                f"holding folder{', as the preview said' if as_previewed else ''}: cues do not move."]
        todo = missing_todo(c, "holding folder", holding.name)
        if todo:
            notices = list(notices) + [todo]
    from .undowords import undo_question

    return {"ok": True, "run_id": j.run_id, "headline": headline, "filed": len(done), "cleared": len(cleared),
            "folders": [{"folder": f, "count": n} for f, n in sorted(folders.items())],
            "files": [{"name": e.action.src.name, "dest_folder": e.action.dest.parent.name,
                       "dest_name": e.action.dest.name} for e in done],
            "cleared_files": [{"name": e.action.src.name, "from": _shown(e.action.src.parent, home)} for e in cleared],
            "originals": originals, "rekordbox": rb, "notes": notices,
            "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left), "undo": True,
            "undo_question": undo_question(j), "finished": time.time()}


def file_job(ctx, scan, items, lock, clears=(), preview_id: str | None = None):
    """The job that files the preview's items. ``lock`` (the app's apply lock) is held
    by the route for this job and released here when it ends."""
    from .nm_routes import _LOCK, scan_job

    def run(h):
        try:
            result = _file(ctx, scan, items, h, clears)
        finally:
            lock.release()
        result["asked"] = "both" if items and clears else "clear" if clears else "file"  # its heading
        ctx.newmusic_result = result
        if result.get("run_id"):  # files changed: read the library and the Downloads again
            h.progress(0, 0, "Looking again")
            try:
                scan_job(ctx, rebuild=True)(h)
            except Exception:  # the result stands; the page offers Scan
                ctx.index = ctx.newmusic = ctx.newmusic_preview = None
        elif result.get("stale"):  # a line changed since the preview: it goes, with its button
            with _LOCK:
                if ctx.newmusic_preview is not None and ctx.newmusic_preview.get("id") == preview_id:
                    ctx.newmusic_preview = None
        return result
    return run


def _file(ctx, scan, items, h, clears=()) -> dict:
    h.progress(0, len(items) + len(clears), "Checking the preview again")
    state, sentence = ctx.library_state()
    if state != "ready":
        return {"ok": False, "message": f"Nothing was filed. {sentence}", "finished": time.time()}
    guard = guard_now(ctx)
    if guard.get("latched"):
        return {"ok": False, "message": f"Nothing was filed. {guard['reasons'][0]}", "finished": time.time()}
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
        message = ("Nothing was filed: none of the ticked tracks can be filed now." if not clears
                   else "Nothing was cleared: none of the ticked copies can be cleared now." if not items
                   else "Nothing was filed or cleared: none of the ticked tracks or copies can be handled now.")
        return {"ok": False, "message": message + " The reasons are under Left alone.",
                "left_alone": left[:LEFT_ALONE_SHOWN], "left_alone_count": len(left),
                "stale": len(left_out) + len(clear_out), "finished": time.time()}
    run_id = new_run_id()
    plan = build_plan(ctx, good, known, rekordbox=rekordbox, clears=cleared, run_id=run_id)
    left_cues = sum(now.lacking for _c, now in cleared if rekordbox and now.kind == PLAIN)
    said = as_previewed(cleared)
    h.point_of_no_return()
    if rekordbox:
        h.progress(0, len(good) + len(cleared), "Backing up your Rekordbox library and preparing its changes")
    notices: list[str] = []
    began: list[int] = []  # the engine reports each file as it starts on it: the run has begun

    def progress(done, total, label):
        began.append(done)
        h.progress(done, total, f"Filing {label}")

    try:
        # G16: no hidden second copy of a file it only moves (a cleared copy is renamed, never
        # rewritten; the holding folder is its safety copy). The Rekordbox library's backup stays.
        j = apply_plan(plan, ctx.runs_dir(), backup=False, rb_live=ctx.facts.live_db() if rekordbox else None,
                       rb_probes=ctx.probes, notices=notices, run_id=run_id, progress=progress)
    except PartialApplyError as exc:
        cause = plain_cause(exc.__cause__ or exc, ctx.library)
        rb = " Rekordbox was not changed." if rekordbox else ""
        undo = ("Plug the drive back in, then press Undo (here or on the Runs page) to put everything back."
                if ctx.library is not None and not ctx.library.is_dir() else "Press Undo to put everything back.")
        from .undowords import undo_question

        return {"ok": False, "partial": True, "run_id": exc.run_id, "undo": True,
                "message": (f"Filing stopped partway: {cause} Nothing is lost: each original is where it was "
                            f"or in the holding folder.{rb} {undo}"),
                "undo_question": undo_question(exc.journal), "notes": notices, "finished": time.time()}
    except (EngineError, OSError) as exc:  # the swap, nothing changed, or the drive gone at the last record
        return {**apply_stopped(ctx, exc, doing="Filing", nothing="Nothing was filed", run_id=run_id,
                                began=bool(began)), "notes": notices, "finished": time.time()}
    return describe_filing(j, rekordbox=rekordbox, known=known, left=left, notices=notices,
                           holding=ctx.settings.holding, home=ctx.home, left_cues=left_cues, as_previewed=said)


def describe_copy_ins(j) -> list[str]:
    """Parts of the Runs page's line for a run with copy-ins and clears: what the run did,
    whether or not it was undone since (the undo's own words say what went back, U2)."""
    parts = []
    ran = (DONE, REVERTED)
    done = sum(1 for e in j.actions if e.action.kind == COPY_IN and e.status in ran)
    kept = sum(1 for e in j.actions if e.action.kind == COPY_IN and e.status in ran
               and (e.copy or {}).get("original") == "kept")
    if done:
        parts.append(f"filed {_plural(done, 'new track')} into the library"
                     + (" (the originals went to the holding folder)" if done > kept else ""))
    if kept:
        parts.append(f"{_plural(kept, 'original')} stayed where {'it was' if kept == 1 else 'they were'} "
                     "(the holding folder is on another drive)")
    held = sum(1 for e in j.actions if e.action.kind == HOLD and e.status in ran)
    if held:
        parts.append(f"cleared {_plural(held, 'copy', 'copies')} you already have into the holding folder "
                     "(never deleted)")
    return parts


__all__ = ["guard_now", "apply_view", "file_job", "describe_copy_ins", "latch_refusal", "refuse_while_latched",
           "CANNOT_STOP"]
