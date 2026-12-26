"""The words after an undo, and the question before one (window ruling U2).

Every sentence here is built from what the run's journal records (``Journal.undo_report``,
written by the undo that finished the run, and the run's own actions), never from a fixed
sentence: "the rest was put back" only when something was, "Rekordbox was put back too"
only when an edit was reversed, and a file that is gone is "could not be put back", never
"stayed where it was". Places are short ("in the set-aside folder", "~/Downloads",
"House"), never a whole path.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from ..engine import COPY_CHANGED, ORIGINAL_GONE, ORIGINAL_TAKEN
from ..journal import DONE, PENDING, REVERTED
from ..model import COPY_IN, HOLD, MOVE, QUARANTINE
from ..paths import QUARANTINE_DIRNAME
from ..rb_undo import GONE, LIBRARY_COPY_GONE, RB_AT_PLACE, RB_MOVED, TAKEN
from .clearing import missing_tail

ORDER = (COPY_IN, HOLD, QUARANTINE, MOVE)
NOUNS = {COPY_IN: ("filed track", "filed tracks"), HOLD: ("cleared copy", "cleared copies"),
         QUARANTINE: ("set-aside copy", "set-aside copies"), MOVE: ("file", "files")}
FOLDER = {HOLD: "the holding folder", QUARANTINE: "the set-aside folder"}


def _n(n: int, kind: str) -> str:
    one, many = NOUNS.get(kind, NOUNS[MOVE])
    return f"{n} {one if n == 1 else many}"


def _short(folder: Path, *, library: Path | None, home: Path | None) -> str:
    """A folder in short form: inside the library its place there ("House"), inside the
    home folder "~/Downloads", else its own name."""
    folder = Path(folder)
    for base, shown in ((library, None), (home, "~")):
        if base is None:
            continue
        try:
            rel = folder.relative_to(base)
        except ValueError:
            continue
        if shown is None:
            return "the top of your library" if str(rel) == "." else str(rel)
        return "~" if str(rel) == "." else f"~/{rel}"
    return folder.name or str(folder)


# --- the report (older journals have none: made from the statuses) ----------------------------------
def report_of(j) -> dict:
    """The undo's report from the journal; for a journal written before U2, the same facts
    as far as the statuses tell them (no reason recorded)."""
    if getattr(j, "undo_report", None):
        return j.undo_report
    files = []
    for e in j.actions:
        if e.status == REVERTED:
            files.append({"name": e.action.src.name, "kind": e.action.kind, "back": True, "src": str(e.action.src),
                          "dest": str(e.action.dest)})
        elif e.status == DONE:
            files.append({"name": e.action.src.name, "kind": e.action.kind, "back": False, "reason": "stays",
                          "src": str(e.action.src), "dest": str(e.action.dest), "now": None})
    last = ((j.rekordbox_db or {}).get("undos") or [{}])[-1]
    return {"files": files, "back": sum(f["back"] for f in files), "stayed": sum(not f["back"] for f in files),
            "rekordbox": {"changed_by_run": (j.rekordbox_db or {}).get("outcome") == "swapped",
                          "reversed": last.get("outcome") == "swapped" and bool(last.get("reversals"))},
            "added_stay": len((last.get("undo_plan") or {}).get("remove_in_rekordbox") or []), "notes": []}


# --- one line per file -------------------------------------------------------------------------------
def _back_line(f: dict, *, library, home) -> dict:
    where = f"back in {_short(Path(f['src']).parent, library=library, home=home)}"
    if f["kind"] == COPY_IN:
        where += "; its library copy is in the run's undone folder" if f.get("undone") else ""
    return {"name": f["name"], "back": True, "where": where, "why": "", "todo": ""}


def _stayed_line(f: dict, *, library, home, linked: bool = False) -> dict:
    kind, reason = f["kind"], f.get("reason")
    src, dest = Path(f["src"]), Path(f["dest"])
    old = _short(src.parent, library=library, home=home)
    folder = FOLDER.get(kind)
    renamed = f" (as {dest.name})" if dest.name != src.name else ""
    other = "the copy that stays" if kind == QUARANTINE else "your library copy"
    if kind == COPY_IN:
        lib_place = f"in your library ({_short(dest.parent, library=library, home=home)})"
        if reason == ORIGINAL_GONE:
            where, why = lib_place, "Its original is no longer in the holding folder or at its old place, so the filed copy stays."
            todo = "Nothing to do: the filed copy in your library is the one you have now."
        elif reason == ORIGINAL_TAKEN:
            where = lib_place + "; its original is in the holding folder"
            why = f"Another file is now at the original's old place ({old}), and the librarian never overwrites a file."
            todo = "Both are safe. Empty the holding folder yourself when you are happy with the library copy."
        elif reason == COPY_CHANGED:
            where, why = lib_place, "The file in your library has changed since it was filed, so it stays as it is."
            todo = "Nothing to do."
        elif reason in (RB_AT_PLACE, RB_MOVED):
            where, why, todo = lib_place, _rb_why(reason), "It is safe where it is."
        else:
            where, why, todo = (lib_place if f.get("now") else "not found"), "It was not put back.", ""
    elif reason == GONE:
        where = f"not found (it was in {old})"  # two copies of one name are told apart
        if folder:
            why = f"It is no longer in {folder}: the folder was emptied, or the file was moved."
            todo = (f"Nothing to do if you emptied the folder on purpose: {other} is still "
                    f"{'there' if kind == HOLD else 'in your library'}.")
            if f.get("library_copy") and f.get("library_copy_there") is False:  # recorded at the undo (U2)
                lib = Path(f["library_copy"]).name
                todo = (f"Your library copy ({lib}) is no longer in your library either"
                        + (", so Rekordbox shows the entry you use as missing: put your library copy back where it "
                           "was, or in Rekordbox use Relocate on that track." if f.get("entry_on_library_copy")
                           else ". Put it back where it was if you still want it."))
        else:
            why, todo = "It is no longer where this run put it.", "Find it in Finder if you need it."
        if f.get("rows_at_old"):  # a run whose Rekordbox step never happened: its entry is at the old place
            todo += (f" Its Rekordbox entry still points at its old place ({old}), so Rekordbox shows it as missing: "
                     "put the file back there, or in Rekordbox use Relocate on that track.")
    else:
        where = (f"in {folder}{renamed}" if folder
                 else f"at its new place ({_short(dest.parent, library=library, home=home)})") if f.get("now") \
            else "not found"
        if reason == TAKEN:
            why = f"Another file is now at its old place ({old}), and the librarian never overwrites a file."
            todo = "It is safe where it is. To have it back, move it yourself in Finder."
            if f.get("rows_at_old"):  # a run whose Rekordbox step never happened
                todo += (" Its Rekordbox entry now points at that other file: in Rekordbox, use Relocate on that "
                         "track and point it at this copy.")
            elif f.get("rows_followed"):  # its entry followed it: moving it by hand leaves that entry missing
                todo = ("It is safe where it is. To have it back, move it yourself in Finder, then in Rekordbox use "
                        "Relocate on its track and point it at the new place.")
        elif reason in (RB_AT_PLACE, RB_MOVED):
            why, todo = _rb_why(reason), "It is safe where it is."
        elif reason == LIBRARY_COPY_GONE:  # W14.10: the entry he uses belongs with his library copy
            lib = Path(f.get("library_copy") or "").name or "your library copy"
            why = (f"Your library copy ({lib}) is no longer in your library, so this copy was not put back: the "
                   "Rekordbox entry you use, with its cues, playlist places, plays, rating, My Tags and history, "
                   "still points at your library copy's place.")
            # What he can do (ruling "the library copy gone at undo"). This run is undone now, so no
            # Undo is offered again: putting the library copy back is enough on its own.
            todo = ("Rekordbox shows that track as missing until your library copy is back. Either put your library "
                    "copy back where it was (Rekordbox then plays the track from it, with everything on its entry), "
                    "or in Rekordbox use Relocate on that track and point it at this copy in the holding folder.")
            return {"name": f["name"], "back": False, "where": where, "why": why, "todo": todo}
        else:
            why, todo = "It was not put back.", ""
    if f.get("entry_on_library_copy"):  # W14.10: the entry he uses stays on his library copy
        lib = Path(f.get("library_copy") or "").name or "your library copy"
        why += (f" In Rekordbox, the entry you use stays on your library copy ({lib}) with its cues, playlist "
                "places, plays, rating, My Tags and history.")
    elif f.get("rb_kept") and not f.get("library_copy"):  # (an edit 10's entry he pointed elsewhere: nothing to add)
        went = f.get("with_entry_back")  # the entry they went to took a library copy and went back with its own
        if went:
            other = (f"the Rekordbox entry of {Path(went).name}, which went back with that copy to "
                     f"{_short(Path(went).parent, library=library, home=home)}")
        why += f" In Rekordbox, its {_what_follows(linked)} stay with {other}."
    return {"name": f["name"], "back": False, "where": where, "why": why, "todo": todo}


def _with_entry_back(j, rep: dict) -> dict[str, str]:
    """For each file that stayed (by its folded place in the run): the old place of the
    Rekordbox entry its playlist places, plays, rating, My Tags and history went to (edits 6
    to 9), when that entry had taken a library copy (edit 10) and the undo sent it back with
    its own copy (L2's last paragraph): they are with that entry now, not the library copy."""
    from ..paths import norm_key

    edits = (j.rekordbox_db or {}).get("edits") or []
    back = {norm_key(Path(f["dest"])) for f in rep["files"] if f["back"]}
    went_back = {str(r["moved_id"]): r["old_path"] for r in edits
                 if r["type"] == "take_library_copy" and norm_key(Path(r["new_path"])) in back}
    keeper_of: dict[str, str] = {}
    for r in edits:
        if r["type"] in ("repoint", "mytag_move", "history_move"):
            keeper_of[str(r.get("dropped_id"))] = str(r.get("keeper_id"))
        elif r["type"] == "merge_stats":
            keeper_of.update({str(d): str(r.get("keeper_id")) for d in (r.get("dropped_ids") or [r.get("dropped_id")])})
    out: dict[str, str] = {}
    for r in edits:
        if r["type"] == "relink":
            for row in r.get("rows") or []:
                old = went_back.get(keeper_of.get(str(row["id"]), ""))
                if old:
                    out[norm_key(Path(r["new_path"]))] = old
    return out


def _what_follows(linked: bool) -> str:
    return "playlist places, plays, rating, My Tags and history" if linked else "playlist places, plays and rating"


def _linked(j) -> bool:
    """Did the run move My Tags or history (edits 8 and 9, L1)?"""
    return any(r["type"] in ("mytag_move", "history_move") for r in (j.rekordbox_db or {}).get("edits") or [])


def _rb_why(reason: str) -> str:
    if reason == RB_AT_PLACE:
        return "Rekordbox now has a track of its own at that place, so moving the file would leave that track missing."
    return "One of its Rekordbox tracks was pointed at another file since the run, so it stays as Rekordbox uses it."


def lines(j, *, home: Path | None = None) -> list[dict]:
    """One line per file the run moved: the files that stayed first, then the ones back."""
    from ..paths import norm_key

    rep, library = report_of(j), Path(j.library_root)
    section = j.rekordbox_db or {}
    with_rows = {norm_key(Path(r["new_path"])) for r in section.get("edits") or []
                 if r.get("type") in ("relink", "take_library_copy") and r.get("rows")}
    # Where its Rekordbox entries point now: still at the old place when the run never swapped
    # (its database step did not happen), else they followed the file.
    swapped = section.get("outcome") == "swapped"
    never = section.get("outcome") == "not swapped"
    entry_back = _with_entry_back(j, rep)
    stayed = []
    for f in rep["files"]:
        if not f["back"]:
            has_rows = norm_key(Path(f["dest"])) in with_rows
            stayed.append(_stayed_line({**f, "rows_at_old": never and has_rows, "rows_followed": swapped and has_rows,
                                        "with_entry_back": entry_back.get(norm_key(Path(f["dest"])))},
                                       library=library, home=home, linked=_linked(j)))
    back = [_back_line(f, library=library, home=home) for f in rep["files"] if f["back"]]
    return stayed + back


# --- the headline -----------------------------------------------------------------------------------
def _back_phrase(kind: str, n: int) -> str:
    were = "it was" if n == 1 else "they were"
    if kind == COPY_IN:
        return (f"{_n(n, kind)} taken back out of your library ({'its original is' if n == 1 else 'their originals are'} "
                f"back where {were})")
    return f"{_n(n, kind)} back where {were}"


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def headline(j, *, rekordbox: bool = True) -> str:
    """One sentence: what went back, how many could not, and (``rekordbox``) whether
    Rekordbox was put back. Built from the report only."""
    rep = report_of(j)
    files = rep["files"]
    if not files:
        return "Undone. It had not moved anything, so nothing needed putting back."
    back = Counter(f["kind"] for f in files if f["back"])
    stayed = [f for f in files if not f["back"]]
    parts = [_back_phrase(k, back[k]) for k in ORDER if back.get(k)]
    reversed_ = rekordbox and rep["rekordbox"]["reversed"]
    if not stayed:
        return "Undone: " + _join(parts) + ("; Rekordbox was put back too." if reversed_ else ".")
    if parts:
        tail = "; Rekordbox was put back for the files that went back" if reversed_ else ""
        return f"Undone in part: {_join(parts)}; {len(stayed)} could not be put back{tail} (see each file below)."
    kinds = {f["kind"] for f in stayed}
    kind = kinds.pop() if len(kinds) == 1 else MOVE
    one, many = NOUNS[kind]
    what = f"the {one}" if len(stayed) == 1 else f"none of the {len(stayed)} {many}"
    tail = "; Rekordbox was put back where it could be" if reversed_ else ""
    return f"Undone, but {what} could {'not ' if len(stayed) == 1 else ''}be put back{tail} (see below)."


def all_back(j) -> bool:
    return not report_of(j)["stayed"]


def _spare_places(j) -> set[str]:
    """The places (folded) a run's cleared or set-aside copies went to whose Rekordbox
    entries went with them: a relink with rows, or an edit 10 that sent the library copy's
    own entry there (W14.10)."""
    from ..paths import norm_key

    out = set()
    for r in (j.rekordbox_db or {}).get("edits") or []:
        if (r["type"] == "relink" and r.get("rows")) or (r["type"] == "take_library_copy" and r.get("spare_ids")):
            out.add(norm_key(Path(r["new_path"])))
    return out


def _rows_back(j) -> set[str]:
    """The Rekordbox rows an undo of this run pointed back at their old places (its
    journaled reversals, from the undos that were swapped)."""
    out: set[str] = set()
    for u in (j.rekordbox_db or {}).get("undos") or []:
        if u.get("outcome") != "swapped":
            continue
        for rev in u.get("reversals") or []:
            if rev.get("type") == "relink_rows":
                out.update(str(row["id"]) for row in rev.get("rows") or [])
    return out


def notes(j) -> list[str]:
    """The sentences that are not about one file: tracks a filing added that stay in the
    Collection, the entries he uses that went back with their copies (W14.10), what to do
    with spare entries whose copies are gone (L5), and the Rekordbox edits the undo left
    alone. Built from the undo's record (U2)."""
    from ..paths import norm_key

    rep = report_of(j)
    out = []
    added = rep.get("added_stay") or 0
    if added:
        out.append(f"{'The track' if added == 1 else f'The {added} tracks'} this filing added to your Rekordbox "
                   f"Collection {'stays' if added == 1 else 'stay'} there, pointing at "
                   f"{'its original' if added == 1 else 'their originals'} again; remove "
                   f"{'it' if added == 1 else 'them'} inside Rekordbox if you want.")
    spare = _spare_places(j)
    takes = {norm_key(Path(r["new_path"])): r for r in (j.rekordbox_db or {}).get("edits") or []
             if r["type"] == "take_library_copy"}
    took = [takes[norm_key(Path(f["dest"]))] for f in rep["files"]
            if f["back"] and f.get("library_copy") and norm_key(Path(f["dest"])) in takes]
    if took and rep["rekordbox"]["reversed"]:  # only the rows the undo itself pointed back (U2)
        back = _rows_back(j)
        n = sum(1 for r in took if str(r["moved_id"]) in back)
        own = sum(1 for r in took if any(str(i) in back for i in r.get("spare_ids") or []))
        said = []
        if n:
            said.append(f"the Rekordbox {'entry' if n == 1 else 'entries'} you use went back with "
                        f"{'its copy' if n == 1 else 'their copies'}")
        if own:
            said.append(f"{'your library copy has its' if own == 1 else f'{own} library copies have their'} own "
                        f"{'entry' if own == 1 else 'entries'} back")
        if said:
            text = "; ".join(said) + "."
            out.append(text[0].upper() + text[1:])
    gone = [f for f in rep["files"] if not f["back"] and f.get("reason") == GONE and f["kind"] in FOLDER
            and rep["rekordbox"]["changed_by_run"] and norm_key(Path(f["dest"])) in spare
            and not f.get("spare_unlisted")]
    if gone:
        # A1: each folder as a sentence says it, with its own name on disk (a held copy is
        # at <holding>/<run id>/<file>)
        on_disk = {FOLDER[f["kind"]]: Path(f["dest"]).parent.parent.name if f["kind"] == HOLD else QUARANTINE_DIRNAME
                   for f in gone}
        folders = sorted(on_disk)
        n = len(gone)
        out.append(f"Rekordbox now lists the spare {'entry' if n == 1 else 'entries'} of the "
                   f"{'copy' if n == 1 else 'copies'} you removed from {' and '.join(folders)} as missing. "
                   + missing_tail(*(on_disk[f] for f in folders)))
    return out + list(rep.get("notes") or [])


def undo_view(j, *, home: Path | None = None) -> dict:
    """The banner after an undo: one headline, green only when everything went back, and
    one line per file (with the other notes) for the expander."""
    ok = all_back(j)
    h = headline(j)
    return {"headline": h, "message": h, "tone": "ok" if ok else "warm", "all_back": ok,
            "files": lines(j, home=home), "notes": notes(j)}


def runs_words(j) -> str:
    """The Runs page's line for a run's state after an undo, Rekordbox apart."""
    return headline(j, rekordbox=False)


def run_changed_rekordbox(j) -> bool:
    """Did the run change anything in Rekordbox? Swapped, with at least one edit that changed
    a row (a relink that found no entry, a genre already set, an entry already in its playlist
    or a playlist that was there already change nothing)."""
    from ..rb_edits import is_noop

    section = j.rekordbox_db or {}
    if section.get("outcome") != "swapped":
        return False
    for r in section.get("edits") or []:
        try:
            if r.get("type") == "merge_stats" or not is_noop(r):  # merged plays change a row
                return True
        except (KeyError, TypeError):
            return True
    return False


def rekordbox_after_undo(j) -> str | None:
    rep = report_of(j)
    if rep["rekordbox"]["reversed"]:
        return ("Rekordbox was put back for the files that went back." if rep["stayed"] and rep["back"]
                else "Rekordbox was put back too.")
    if rep["rekordbox"]["changed_by_run"] and run_changed_rekordbox(j):  # said only of a run that had
        return "Rekordbox was not changed by the undo."
    return None


# --- the question before an undo ---------------------------------------------------------------------
def undo_question(j) -> str:
    """The confirm question for undoing this run: a run that only cleared copies is not a
    filing; a set-aside or clearing run with Rekordbox names what goes back with each copy; a
    set written into Rekordbox says its tracks come back out of the playlist and no file moves."""
    from .setwrite import set_undo_question  # Sets (S7): the set's own question

    asked = set_undo_question(j)
    if asked:
        return asked
    kinds ={e.action.kind for e in j.actions if e.status in (DONE, PENDING, REVERTED)}
    section = j.rekordbox_db or {}
    swapped = section.get("outcome") == "swapped"
    types = {r["type"] for r in section.get("edits") or []} if swapped else set()
    rb = ""
    if types & {"repoint", "merge_stats", "mytag_move", "history_move"}:
        what = ("playlist places, plays, ratings, My Tags and history" if types & {"mytag_move", "history_move"}
                else "playlist places, plays and ratings")
        rb = f", with their {what} in Rekordbox"
    if "take_library_copy" in types:  # W14.10: the entry he uses goes back with its copy
        rb += (", and each Rekordbox entry that moved onto your library copy goes back with its copy (your library "
               "copy gets its own entry back)")
    if COPY_IN in kinds:
        q = ("Undo this filing? The filed tracks leave your library for the run's undone folder and their originals "
             "go back where they were")
        if HOLD in kinds:
            q += f"; the cleared copies still in the holding folder go back too{rb}"
        return q + ". Files that are no longer where the run left them stay as they are. Nothing is deleted."
    if HOLD in kinds:
        return (f"Undo this clearing? Copies still in the holding folder go back where they were{rb}; copies that "
                "are no longer there stay as they are. Nothing is deleted.")
    if QUARANTINE in kinds:
        return (f"Undo this setting aside? Copies still in the set-aside folder go back where they were{rb}; copies "
                "that are no longer there stay as they are. Nothing is deleted.")
    return ("Undo this run? Every file it moved goes back where it was, unless another file is there now. "
            "Nothing is deleted.")
