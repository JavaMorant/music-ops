"""Writing a set into Rekordbox as a playlist (ruling S7, with G7, G10, G12, G14).

One button, one run through the engine with ``rekordbox_db=True`` and no file moves:
writer edit 4 makes the playlist, then edit 3 appends each track, in order, by its
entry ID. Where: inside a top-level playlist folder named "Sets" when he has one,
otherwise at the top level. The name must be new there (two sets are never merged).
Before the run every track's file must be on this Mac (a stat, never a read); the
guard's status sits next to the button. The run shows on Runs. Undo takes the
tracks back out of the playlist; the playlist stays, and the words say what is in it
now and that he can delete it in Rekordbox.
"""

from __future__ import annotations

import json
import os
import stat
import time
import unicodedata
from pathlib import Path

from ..engine import EngineError, LastRecordError, PartialApplyError, apply_plan
from ..journal import load_journal, new_run_id
from ..model import Plan
from ..rb_db import POST_SWAP_WARNING, AddToPlaylist, CreatePlaylist, edit_to_dict
from .filing import NOT_BEGUN_TODO_DRIVE, apply_stopped, drive_away, latch_refusal, plain_cause
from .metacache import is_cloud_only

SETS_FOLDER = "Sets"
NO_REKORDBOX = "No Rekordbox library was found on this Mac, so a set cannot be written into it."
READY = "Rekordbox is closed: the set can be written."
MERGED = ('A playlist named "{name}" was already in Rekordbox, so the set\'s tracks went into it with what it held. '
          "Press Undo to take them back out, then give this set another name.")
CANNOT_STOP = ("Writing a set cannot be stopped once it has started changing things. It finishes by itself, and "
               "you can undo it afterwards.")


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _same_name(a: str, b: str) -> bool:
    f = lambda s: " ".join(unicodedata.normalize("NFC", s or "").split()).casefold()  # noqa: E731
    return f(a) == f(b)


def sets_folder(facts):
    """His top-level playlist folder named "Sets", or None."""
    if facts is None:
        return None
    found = [p for p in facts.playlists.values()
             if p.folder and (p.parent in (None, "root")) and _same_name(p.name, SETS_FOLDER)]
    return min(found, key=lambda p: (p.seq, p.id)) if found else None


def where(facts) -> dict:
    """Where the set goes, and the sentence that says so."""
    f = sets_folder(facts)
    if f is not None:
        return {"parent": f.id, "in_folder": True, "short": "in your Sets folder",
                "words": f'It goes into your "{f.name}" folder in Rekordbox.'}
    return {"parent": "root", "in_folder": False, "short": "at the top level of your playlists",
            "words": ("It goes at the top level of your playlists in Rekordbox. To keep your sets together, make a "
                      "playlist folder named Sets in Rekordbox (at the top level); sets written after that go into it.")}


def name_refusal(facts, parent: str, name: str) -> str | None:
    """S7: the name must be new in that place; two sets are never merged."""
    if not (name or "").strip():
        return "Give the set a name first."
    place = "in your Sets folder" if parent != "root" else "at the top level of your playlists"
    for p in (facts.playlists.values() if facts is not None else ()):
        if (p.parent or "root") == parent and _same_name(p.name, name):
            what = "folder" if p.folder else "playlist"
            return (f'A {what} named "{p.name}" is already {place} in Rekordbox. Give this set another name: '
                    "two sets are never merged into one playlist.")
    return None


def deleted_name_refusal(facts, parent: str, name: str) -> str | None:
    """S7, for rows Rekordbox keeps marked deleted: the writer's edit 4 finds a playlist by
    its place and name whether it is marked deleted or not, so writing under such a name
    would add the set to that hidden playlist and what it held. Refused like a taken name."""
    pf = getattr(facts, "play", None) if facts is not None else None
    if facts is None or pf is None:
        return ("What Rekordbox knows about your playlists could not be read just now. Press Refresh on the Home "
                "page, then try again.")
    place = "in your Sets folder" if parent != "root" else "at the top level of your playlists"
    for _pid, p_parent, p_name, _folder in pf.deleted_playlists:
        if p_parent == parent and _same_name(p_name, name):
            return (f'Rekordbox still keeps a deleted playlist named "{p_name}" {place}, out of sight. Give this '
                    "set another name: two sets are never merged into one playlist.")
    return None


def file_problems(cands) -> list[dict]:
    """Every track whose file is not on this Mac now (a stat, never a read; G13: a file
    in iCloud and not on this Mac counts as not here)."""
    out = []
    for i, c in enumerate(cands):
        if c is None:
            continue
        why = None
        try:
            st = os.stat(c.path)
            if is_cloud_only(c.path, st):
                why = "it is in iCloud, not on this Mac"
            elif not stat.S_ISREG(st.st_mode):
                why = "it is not a plain file"
        except FileNotFoundError:
            why = "its file is missing"
        except OSError:
            why = "its file cannot be reached"
        if why:
            out.append({"place": i + 1, "id": c.entry_id, "title": c.title, "artist": c.artist,
                        "file": c.path.name, "why": why})
    return out


def guard_now(ctx) -> dict:
    """May the set be written now? The shared status every apply asks (``filing.guard_now``:
    the first-run latch first, G14, then the writer's guard, G7), in the Sets page's words.
    A set is written into Rekordbox, so with no Rekordbox library it cannot be written."""
    from .filing import guard_now as shared_status

    g = shared_status(ctx)
    if g.get("latched"):
        return g
    if not g["found"]:
        return {"found": False, "ok": False, "reasons": [NO_REKORDBOX]}
    if g["ok"]:  # the filing's "ready" sentence becomes the set's
        g = {**g, "reasons": [READY] + list(g["reasons"][1:])}
    return g


def write_view(ctx, d, pool, *, guard: dict | None = None) -> dict:
    """What the write button shows (S7): enabled or not, with the one sentence that says
    what to do next, where the set goes, the tracks whose file is missing and the guard."""
    facts = ctx.facts.current() if ctx.facts.live_db() is not None else None
    place = where(facts)
    cands = [pool.candidate(p["id"]) for p in d.places] if pool is not None else []
    out = {"enabled": False, "message": "", "where": place, "name_refusal": None, "missing": [],
           "unusable": sum(1 for c in cands if c is None), "guard": None, "latch": False,
           "button": f'Write "{d.name}" into Rekordbox'}
    lib_state, lib_words = ctx.library_state()
    if not d.places:
        out["message"] = "Propose a set first."
        return out
    if ctx.facts.live_db() is None:
        out["message"] = NO_REKORDBOX
        return out
    if lib_state != "ready":
        out["message"] = (lib_words + " The set can be proposed and changed now, and written into Rekordbox "
                          "when the drive is back.") if lib_state == "away" else lib_words
        return out
    latched = latch_refusal(ctx)  # G14: the shared status's first question (it answers without the probes)
    if latched:
        out.update(latch=True, message=latched, guard=guard if guard is not None else guard_now(ctx))
        return out
    if out["unusable"]:
        one = out["unusable"] == 1
        out["message"] = (f"{_plural(out['unusable'], 'track')} in the set cannot be used now (marked below). "
                          f"Swap or remove {'it' if one else 'them'}, then write.")
        return out
    out["missing"] = file_problems(cands)
    if out["missing"]:
        n = len(out["missing"])
        out["message"] = (f"{_plural(n, 'track')} in the set {'is' if n == 1 else 'are'} not on this Mac now "
                          f"(listed below). Swap or remove {'it' if n == 1 else 'them'}, then write.")
        return out
    out["name_refusal"] = name_refusal(facts, place["parent"], d.name)
    if out["name_refusal"] and d.written and _same_name(d.written.get("playlist", ""), d.name):
        st = (written_state(ctx, d) or {}).get("status")
        out["name_refusal"] = (
            f'The playlist "{d.name}" that Undo left is still in Rekordbox. Delete it there, then reload this '
            "page; or give this set another name." if st == "undone" else
            f'This set is in Rekordbox already, as "{d.name}". To write it again, give it another name.')
    if not out["name_refusal"]:
        out["name_refusal"] = deleted_name_refusal(facts, place["parent"], d.name)
    if d.written and d.written.get("merged") and _same_name(d.written.get("playlist", ""), d.name):
        st = (written_state(ctx, d) or {}).get("status")
        if st != "undone":
            out["name_refusal"] = MERGED.format(name=d.name)
    if out["name_refusal"]:
        out["message"] = out["name_refusal"]
        return out
    g = guard if guard is not None else guard_now(ctx)
    out["guard"] = g
    if g.get("latched"):  # G14 (the shared status said it): no "Check again" for it
        out.update(latch=True, message=g["reasons"][0])
        return out
    if not g["ok"]:
        out["message"] = "Rekordbox must be closed before the set is written. " + g["reasons"][0]
        return out
    out["enabled"] = True
    out["message"] = f'{_plural(len(d.places), "track")}, in this order. {READY}'
    return out


def build_plan(ctx, d, pool, parent: str) -> Plan:
    """Edit 4 (the playlist), then edit 3 for each track in order, by entry ID."""
    edits = [CreatePlaylist(d.name, parent)]
    edits += [AddToPlaylist(track_id=pool.candidate(p["id"]).entry_id, playlist_name=d.name, parent_id=parent)
              for p in d.places]
    return Plan(library_root=ctx.library, actions=[], rekordbox_db=True,
                rb_edits=[edit_to_dict(e) for e in edits])


DOING, NOTHING = "Writing the set", "Nothing was written"  # filing's sentences, for a set (G10, G12)


def _record_written(store, draft_id: str, j, d, place: dict) -> dict:
    """The draft knows it was written (S7): the run, the playlist, where, how many tracks."""
    recs = (j.rekordbox_db or {}).get("edits") or []
    created = next((r for r in recs if r["type"] == "playlist_create"), {})
    added = sum(1 for r in recs if r["type"] == "playlist_add" and not r.get("skipped"))
    merged = not created.get("created")  # S7: two sets are never merged; the check before the run missed it
    written = {"run_id": j.run_id, "playlist": d.name, "playlist_id": created.get("playlist_id"),
               "where": place["short"], "tracks": added, "at": time.time(), "merged": merged}
    with store.lock:
        live = store.get(draft_id)
        if live is not None:
            live.written = written
            store.save(live)
    return written


def write_job(ctx, store, cache, draft_id: str, lock):
    """The job that writes a draft into Rekordbox. ``lock`` (the app's apply lock) is held
    by the route for this job and released here when it ends."""

    def run(h):
        try:
            return _write(ctx, store, cache, draft_id, h)
        finally:
            lock.release()
            with store.lock:
                store.busy.discard(draft_id)
    return run


def _write(ctx, store, cache, draft_id: str, h) -> dict:
    from .sets import Draft

    h.progress(0, 0, "Checking the set again")
    with store.lock:
        d0 = store.get(draft_id)
        if d0 is None:
            return {"ok": False, "message": "That set is not here any more. Nothing was written."}
        d = Draft.from_dict(json.loads(json.dumps(d0.to_dict())))
    pool = cache.get(ctx, must=d.must)
    view = write_view(ctx, d, pool)  # under the apply lock: the shared status again (G7, G14)
    if not view["enabled"]:
        return {"ok": False, "message": "Nothing was written. " + view["message"], "missing": view["missing"],
                "reasons": (view["guard"] or {}).get("reasons", []), "finished": time.time()}
    place = view["where"]
    plan = build_plan(ctx, d, pool, place["parent"])
    run_id = new_run_id()
    h.point_of_no_return()
    h.progress(0, 0, "Backing up your Rekordbox library, then writing the set")
    notices: list[str] = []
    try:
        j = apply_plan(plan, ctx.runs_dir(), rb_live=ctx.facts.live_db(), rb_probes=ctx.probes, notices=notices,
                       run_id=run_id)
    except PartialApplyError as exc:
        todo = f" {NOT_BEGUN_TODO_DRIVE}" if drive_away(ctx) else ""
        return {"ok": False, "run_id": exc.run_id, "finished": time.time(), "notes": notices,
                "message": (f"The set was not written: {plain_cause(exc.__cause__ or exc, ctx.library)} Rekordbox "
                            f"was not changed. The Runs page lists this try as unfinished; nothing needs putting "
                            f"back.{todo}")}
    except LastRecordError as exc:  # after the playlist was written and swapped in: the set IS in Rekordbox
        written = _record_written(store, draft_id, exc.journal, d, place)
        return {**apply_stopped(ctx, exc, doing=DOING, nothing=NOTHING, run_id=exc.run_id, began=True),
                "written": written, "notes": notices, "finished": time.time()}
    except (EngineError, OSError) as exc:  # the swap; or before the run was recorded, nothing changed
        return {**apply_stopped(ctx, exc, doing=DOING, nothing=NOTHING, run_id=run_id, began=False),
                "notes": notices, "finished": time.time()}
    written = _record_written(store, draft_id, j, d, place)
    added, merged = written["tracks"], written["merged"]
    headline = (f'Written into Rekordbox: the playlist "{d.name}" {place["short"]}, with '
                f'{_plural(added, "track")} in the order of the set. Open Rekordbox to play it.')
    if (j.rekordbox_db or {}).get("post_swap"):
        notices.append(POST_SWAP_WARNING)
    if merged:
        return {"ok": False, "run_id": j.run_id, "message": MERGED.format(name=d.name), "notes": notices,
                "written": written, "undo": True, "finished": time.time()}
    return {"ok": True, "run_id": j.run_id, "headline": headline, "notes": notices, "written": written,
            "undo": True, "finished": time.time()}


# --- the words for a written set on Runs and after Undo ---------------------------------------------
def _set_records(j):
    """A set's run: no file moved, one playlist made and tracks added to it. Its
    ``(playlist record, added records)`` or None for any other run."""
    if j.actions or j.rekordbox_db is None:
        return None
    recs = j.rekordbox_db.get("edits") or []
    kinds = {r.get("type") for r in recs}
    made = [r for r in recs if r.get("type") == "playlist_create"]
    if len(made) != 1 or not kinds <= {"playlist_create", "playlist_add"}:
        return None
    return made[0], [r for r in recs if r.get("type") == "playlist_add" and not r.get("skipped")]


def _undo_counts(j) -> tuple[int, int]:
    last = ((j.rekordbox_db or {}).get("undos") or [{}])[-1]
    plan = last.get("undo_plan") or {}
    out = sum(1 for r in plan.get("reversals") or [] if r.get("type") == "entry_remove")
    already = sum(1 for x in plan.get("left_alone") or [] if "already taken out" in x)
    return out, already


def set_run_words(j, what: str, rb: str | None, status: str) -> tuple[str, str | None, str]:
    """The Runs page's line for a set written into Rekordbox (else ``what``, ``rb`` and
    ``status`` as given)."""
    found = _set_records(j)
    if found is None:
        return what, rb, status
    made, added = found
    name, place = made.get("name", ""), ("in your Sets folder" if made.get("parent_id") not in (None, "root")
                                         else "at the top level of your playlists")
    merged = not made.get("created")
    what = (f'Wrote the set "{name}" into Rekordbox: a playlist {place} with {_plural(len(added), "track")}.'
            if not merged else
            f'Added the set "{name}" to a playlist of that name that was already in Rekordbox ({place}): '
            f'{_plural(len(added), "track")}.')
    db = j.rekordbox_db
    last = (db.get("undos") or [{}])[-1]
    if j.status == "undone" and last.get("outcome") == "swapped":  # the shape of every undone run's words
        out, already = _undo_counts(j)
        status = (f'Undone: {_plural(out, "track")} taken back out of the playlist "{name}"'
                  + (f" ({already} {'was' if already == 1 else 'were'} already out of it)" if already else "") + ".")
        rb = None if merged else UNDO_LEAVES
    elif db.get("outcome") == "swapped" and rb:
        rb = (f'Rekordbox was updated: the playlist "{name}" was made {place}, with its tracks in order.'
              if not merged else
              f'Rekordbox was updated: the tracks went into the playlist "{name}" that was already there, after '
              "what it held. Undo takes them back out.")
    return what, rb, status


UNDO_LEAVES = "Undo never deletes a playlist: if it is still in Rekordbox, delete it there if you want."


def set_undo_question(j) -> str | None:
    """The question before undoing a set written into Rekordbox (U2: from the run's record,
    asked on Runs, Home and the Sets page alike), else None: the tracks come back out of the
    playlist, and no file moves."""
    found = _set_records(j)
    if found is None:
        return None
    made, added = found
    name, n = made.get("name", ""), len(added)
    are = "is" if n == 1 else "are"
    if not made.get("created"):  # the playlist was there before the run: what it held stays
        return (f'Undo the set "{name}"? The {_plural(n, "track")} it added {are} taken back out of the playlist '
                f'"{name}" in Rekordbox; what the playlist held before stays. No file moves, and nothing is deleted.')
    return (f'Undo the set "{name}"? Its {_plural(n, "track")} {are} taken back out of the playlist "{name}" in '
            "Rekordbox; a track you added there yourself stays. No file moves, and the playlist itself stays: "
            "delete it in Rekordbox if you want.")


def _playlist_now(j, playlist_id) -> tuple[bool, int] | None:
    """After an undo: is the set's playlist still in Rekordbox, and how many tracks are in
    it? Read from a snapshot of the library the run changed (G4); None when it cannot be read."""
    from .. import rb_db

    live = (j.rekordbox_db or {}).get("live_db")
    if not live or playlist_id in (None, ""):
        return None
    try:
        with rb_db.snapshot(Path(live)) as snap:
            alive = "coalesce(rb_local_deleted, 0) = 0"
            if not snap.query(f"SELECT ID FROM djmdPlaylist WHERE ID = ? AND {alive}", (str(playlist_id),)):
                return False, 0
            n = snap.query(f"SELECT count(*) FROM djmdSongPlaylist WHERE PlaylistID = ? AND {alive}",
                           (str(playlist_id),))[0][0]
            return True, int(n)
    except Exception:
        return None


def set_undo_words(j, msg: str, notes: list, tone: str = "ok") -> tuple[str, list, str]:
    """What Undo says for a set written into Rekordbox (U2: from what the undo recorded and
    what is in Rekordbox now), and its colour: green when every track of the set was taken
    back out, amber when the playlist or some of its tracks were no longer there. Any other
    run: ``msg``, ``notes`` and ``tone`` as given."""
    found = _set_records(j)
    if found is None:
        return msg, notes, tone
    made, _added = found
    name = made.get("name", "")
    last = ((j.rekordbox_db or {}).get("undos") or [{}])[-1]
    if last.get("outcome") != "swapped":
        return msg, notes, tone
    out, already = _undo_counts(j)
    msg = f'Undone: {_plural(out, "track")} taken back out of the playlist "{name}" in Rekordbox.'
    if already:
        msg += f" {_plural(already, 'track')} {'was' if already == 1 else 'were'} already out of it."
    now = _playlist_now(j, made.get("playlist_id"))
    if now is None:
        msg += " " + UNDO_LEAVES
    elif not now[0]:
        msg += " The playlist itself is no longer in Rekordbox."
    elif not made.get("created"):
        msg += f" The playlist keeps the {_plural(now[1], 'track')} it held before."
    elif now[1]:
        msg += (f" The playlist itself stays, with the {_plural(now[1], 'track')} you added to it yourself in "
                "Rekordbox.")
    else:
        msg += " The playlist itself stays, empty: delete it in Rekordbox if you want (right-click it, then Delete)."
    gone = now is not None and not now[0]
    return msg, [], "warm" if already or gone else "ok"


def written_state(ctx, d) -> dict | None:
    """The last write of draft ``d`` as the page shows it: done, undone or unfinished. ``done``:
    recorded as done, or done with only its last record missing (both offer Undo here)."""
    w = d.written
    if not w:
        return None
    from .routes import INTERRUPTED_DONE, done_unrecorded

    runs = ctx.runs_dir()
    status, unrecorded = None, False
    if runs is not None and (runs / w["run_id"] / "journal.json").is_file():
        try:
            j = load_journal(runs / w["run_id"])
            status, unrecorded = j.status, done_unrecorded(j)
        except Exception:
            status = None
    if status not in (None, "undone") and w.get("merged"):
        words = MERGED.format(name=w["playlist"])
    elif status == "undone":
        words = f'Taken back out of the playlist "{w["playlist"]}" in Rekordbox by Undo. ' + (
            UNDO_LEAVES if not w.get("merged") else "What it held before stays.")
    elif status is None:
        words = f'Written into Rekordbox as "{w["playlist"]}" ({w["where"]}). Plug in your library to see its run.'
    else:
        words = (f'Written into Rekordbox as "{w["playlist"]}" {w["where"]}, with '
                 f'{_plural(w.get("tracks") or 0, "track")}. Open Rekordbox to play it.')
    if unrecorded:  # every change was made; only the run's last record is missing (after the recheck)
        words = f"{INTERRUPTED_DONE} {words}"
    undo_here, undo_words, question = False, None, None
    if status not in (None, "undone"):
        # Undo is offered here only when this run is the newest one that is not undone (G8);
        # otherwise the page says where to go, never "that one".
        try:
            from .routes import list_window_runs

            runs = list_window_runs(ctx, settle=False)["runs"]
            newest = next((r for r in runs if r["undoable"]), None)
            undo_here = newest is not None and newest["run_id"] == w["run_id"]
            question = newest.get("undo_question") if undo_here else None  # the run's own question (U2)
        except Exception:
            undo_here = False
        if not undo_here:
            undo_words = ("Other changes were made after this set, so it cannot be undone from here. Undo the newer "
                          "runs first, newest first, on the Runs page.")
    return {**w, "status": status, "done": status == "applied" or unrecorded, "words": words,
            "undo_here": undo_here, "undo_words": undo_words, "undo_question": question}


__all__ = ["write_view", "write_job", "set_run_words", "set_undo_words", "written_state", "where",
           "name_refusal", "deleted_name_refusal", "file_problems", "guard_now", "set_undo_question", "CANNOT_STOP"]
