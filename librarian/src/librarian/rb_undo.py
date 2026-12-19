"""rb_undo: settling interrupted database runs (W10) and logical undo (W13).

Decisions only. The database work they imply goes through ``rb_db`` (an undo is a
``DbRun(kind="undo")`` whose edits are the reversal records planned here), and the
file moves are the engine's.

Undo, in W13's order:
    run = DbRun(live_db, undo_dir, record=..., kind="undo"); run.prepare()
    with run.read_backup() as q: plan = plan_undo(section_of_the_run, q)
    run.apply(plan.reversals)            # journals the reversal list and the after-hash
    ... engine moves plan.files_back (from -> to), skipping files already put back ...
    run.verify(moved=plan.files_back); run.swap()
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .rb_db import (
    OUT_NOT_SWAPPED, OUT_SWAPPED, OUT_UNDO_PARTIAL, SWAP_TMP_PREFIX, PathIndex, fold, holds, is_noop, nfc,
    same_place, sha256_file, snapshot,
)

ALL, NONE, MIXED = "all", "none", "mixed"


@dataclass
class Settlement:
    """How an interrupted run (or undo) is recorded."""

    outcome: str          # "swapped" | "not swapped" | "undo-partial"
    applied: bool         # the database holds the run's (or undo's) edits
    how: str              # what decided it
    needs_readback: bool = False
    mixed: bool = False
    message: str = ""
    removed_temp: str | None = None


def settle(live_hash: str, before_hash: str | None, after_hash: str | None,
           held: str | None = None, *, kind: str = "run") -> Settlement:
    """W10 as a pure function of the live hash, the journaled hashes and, when neither
    matches, what a read-back of the journaled edits found (``held``: all/none/mixed)."""
    not_swapped = OUT_UNDO_PARTIAL if kind == "undo" else OUT_NOT_SWAPPED
    undo_note = ("the next undo finishes it" if kind == "undo"
                 else "press Undo to put the moved files back")
    if after_hash is not None and live_hash == after_hash:
        return Settlement(OUT_SWAPPED, True, "after-hash", message="The swap happened; recorded as applied.")
    if live_hash == before_hash or after_hash is None:
        # No swap is ever started before the after-hash is journaled (W8).
        how = "before-hash" if live_hash == before_hash else "no after-hash journaled"
        return Settlement(not_swapped, False, how, message=f"Nothing was swapped: {undo_note}.")
    if held is None:
        return Settlement("", False, "unknown", needs_readback=True,
                          message="Rekordbox has written to the library since: read the edits back.")
    if held == ALL:
        return Settlement(OUT_SWAPPED, True, "read-back: every edit holds",
                          message="The swap happened; recorded as applied.")
    if held == NONE:
        return Settlement(not_swapped, False, "read-back: no edit holds",
                          message=f"Nothing was swapped: {undo_note}.")
    return Settlement(OUT_SWAPPED, True, "settled from a mixed state", mixed=True,
                      message="Only some of the changes are in the library. It is recorded as "
                              "applied; Undo will put back whatever can be put back.")


def read_back(q, records: list[dict]) -> str:
    """all / none / mixed for journaled records read through ``q`` (by row ID)."""
    found = [holds(q, r) for r in records if not is_noop(r)]
    if found and all(f is True for f in found):
        return ALL
    if found and all(f is False for f in found):
        return NONE
    return MIXED  # including "cannot tell the two cases apart"


def _describe(section: dict, records: list[dict]) -> str:
    kinds: dict[str, int] = {}
    for r in records:
        kinds[r["type"]] = kinds.get(r["type"], 0) + 1
    return ", ".join(f"{n} {t}" for t, n in sorted(kinds.items())) or "no edits"


def settle_interrupted(section: dict, live_db: Path, *, run_id: str = "") -> Settlement:
    """Settle a database run or undo whose journal records no outcome (the process died).
    Removes a leftover temp file, hashes the live file and, only when neither hash
    matches, reads the journaled edits back from a snapshot. Updates ``section``."""
    live_db = Path(live_db)
    removed = None
    tmp = section.get("temp_file")
    if tmp and Path(tmp).parent == live_db.parent and Path(tmp).name.startswith(SWAP_TMP_PREFIX):
        with contextlib.suppress(FileNotFoundError):
            Path(tmp).unlink()
            removed = tmp
    kind = section.get("kind", "run")
    records = section.get("reversals" if kind == "undo" else "edits", [])
    live = sha256_file(live_db)
    s = settle(live, section.get("before_hash"), section.get("after_hash"), kind=kind)
    if s.needs_readback:
        with snapshot(live_db) as snap:
            s = settle(live, section.get("before_hash"), section.get("after_hash"),
                       read_back(snap.query, records), kind=kind)
    if s.mixed:
        s.message = (f"Run {run_id or '?'} was interrupted and Rekordbox has written to the library "
                     f"since. Only some of what it intended ({_describe(section, records)}) is in the "
                     f"library. It is recorded as applied; its backup is {section.get('backup')}. "
                     "Undo will put back whatever can be put back.")
    s.removed_temp = removed
    section.update(outcome=s.outcome, settled=s.how, temp_file=None)
    return s


@dataclass
class BrokenJournal:
    """A journal that cannot be read: shown as a broken run, never skipped (W10)."""

    path: str
    error: str
    message: str = ("This run's journal cannot be read, so it cannot be undone, and neither can the runs before it "
                    "while it is in the runs folder. Nothing was changed by looking. If you are sure it did not "
                    "change Rekordbox, move its folder out of the runs folder, for example to the Desktop, then try "
                    "again.")


def load_section(journal_path: Path) -> dict | None | BrokenJournal:
    """The ``rekordbox_db`` section of a journal file; None when the run had none."""
    try:
        data = json.loads(Path(journal_path).read_text(encoding="utf-8"))
        section = data.get("rekordbox_db")
        if section is not None and not isinstance(section, dict):
            raise ValueError("rekordbox_db is not a mapping")
        return section
    except (OSError, ValueError, AttributeError) as exc:
        return BrokenJournal(str(journal_path), f"{type(exc).__name__}: {exc}")


# --- logical undo (W13) ---------------------------------------------------------------------
@dataclass
class UndoPlan:
    reversals: list[dict] = field(default_factory=list)      # records for rb_db.run_edits
    files_back: list[list[str]] = field(default_factory=list)  # [from, to]: move these back
    files_kept: list[str] = field(default_factory=list)       # left where they are
    left_alone: list[str] = field(default_factory=list)       # the undo report
    notes: list[str] = field(default_factory=list)
    remove_in_rekordbox: list[dict] = field(default_factory=list)
    kept_why: list[list[str]] = field(default_factory=list)    # [new path, reason] per file kept (U2)
    about_files: list[str] = field(default_factory=list)       # the sentences of left_alone that name a file
    entry_away: list[str] = field(default_factory=list)        # edit 10 files kept whose moved row is not on the library copy (U2)
    spare_unlisted: list[str] = field(default_factory=list)    # files kept with no entry left at their place (U2)

    def to_dict(self) -> dict:
        return asdict(self)


TAKEN, GONE, RB_AT_PLACE, RB_MOVED = "taken", "gone", "rekordbox", "rekordbox_moved"  # why a file stays (U2)
LIBRARY_COPY_GONE = "library_copy_gone"  # an edit 10's library copy is no longer there (W14.10)


def _one_place(new: Path, old: Path) -> bool:
    """The very same file under one name: a rename that changed only the case or the
    Unicode form. A hard link at the old place (another name for the same bytes) is not:
    it is another file there, and the librarian never moves onto it."""
    try:
        return fold(str(new)) == fold(str(old)) and os.path.samefile(new, old)
    except OSError:
        return False


def kept_reason(new_path: str, old_path: str) -> str | None:
    """``cannot_go_back`` as a reason the window words: TAKEN (another file at its old
    place), GONE (at neither place), or None."""
    new, old = Path(new_path), Path(old_path)
    at_new, at_old = os.path.lexists(new), os.path.lexists(old)
    if at_new and at_old:
        return None if _one_place(new, old) else TAKEN
    return GONE if not at_new and not at_old else None


def _place(where, folder: Path) -> str:
    """A folder in short form (G10): ``where`` is the caller's (it knows the library, the
    holding folder and the home folder); without one, the folder's own name."""
    return where(folder) if where is not None else (folder.name or str(folder))


def cannot_go_back(new_path: str, old_path: str, *, rekordbox: bool = True, rows_at_old: bool = False,
                   where=None) -> str | None:
    """Why a moved file cannot be put back, decided from the disk before anything moves
    (W13, W15), or None. A file at its new place while ANOTHER file sits at its old
    place, or a file at neither place, is kept: moving the rest must not stop at it.
    ``rekordbox``: the run had a Rekordbox library (the sentence then names its tracks);
    ``rows_at_old``: its database was never changed, so its tracks still point at the old
    place (a run that was not swapped); ``where``: a folder in short form."""
    new, old = Path(new_path), Path(old_path)
    at_new, at_old = os.path.lexists(new), os.path.lexists(old)
    here, there = _place(where, new.parent), _place(where, old.parent)
    if at_new and at_old:
        if _one_place(new, old):  # a case-only rename: the very same file
            return None
        said = (f"{new.name} stays where it is, in {here}: another file is now at its old place, in {there}, and "
                "the librarian never overwrites a file.")
        if rekordbox and rows_at_old:
            said += (" Its tracks in Rekordbox now point at that other file: in Rekordbox, use Relocate on them "
                     f"and point them at {new.name} in {here}.")
        return said
    if not at_new and not at_old:
        said = (f"{new.name} could not be put back: it is not in {here} and not at its old place, in {there}; it "
                "was moved or renamed outside the librarian. Find it in Finder")
        if rekordbox and rows_at_old:
            return said + (f"; its tracks in Rekordbox still point at its old place, in {there}: put it back there, "
                           "or in Rekordbox use Relocate on them and point them at where it is now.")
        if rekordbox:
            return said + (f"; its tracks in Rekordbox still point at where the librarian last put it, in {here}: "
                           "put it back there, or in Rekordbox use Relocate on them.")
        return said + "."
    return None  # at the new place only (moves back), or at the old place only (already back)


def places_of(journal):
    """A run's folders in short form for the undo's sentences: its library, its holding
    folder and the home folder (``paths.short_folder``)."""
    from .paths import short_folder

    holding = next((a.action.holding for a in journal.actions if getattr(a.action, "holding", None)), None)
    return lambda folder: short_folder(folder, library=journal.library_root, holding=holding)


# --- naming things in his terms (G10): tracks by artist and title, playlists by name ---------------
class _Named:
    """The undo's query on its backup, carrying the file name of every row the run
    moved, so a sentence can name a track that was deleted in Rekordbox since."""

    def __init__(self, q, names: dict[str, str], where=None) -> None:
        self.q, self.names, self.where = q, names, where

    def __call__(self, *args, **kwargs):
        return self.q(*args, **kwargs)


def _file_names(section: dict) -> dict[str, str]:
    """Row ID -> the name of its file before the run, from the run's own journal."""
    out: dict[str, str] = {}
    for r in section.get("edits", []):
        for row in r.get("rows") or []:
            out.setdefault(str(row["id"]), row.get("old_file_name") or str(row.get("old_folder_path", "")).rsplit("/", 1)[-1])
        if r.get("type") == "track_add":
            out.setdefault(str(r["track_id"]), Path(r["path"]).name)
    return out


def track_words(q, track_id) -> str:
    """A track as Rekordbox shows it: '"Artist - Title"' (or its title, or its file name);
    a track deleted since: 'the entry of "file.mp3"', from the run's journal."""
    row = _one(q, "SELECT c.Title, a.Name, c.FileNameL FROM djmdContent c LEFT JOIN djmdArtist a "
                  "ON a.ID = c.ArtistID WHERE c.ID = :i", {"i": track_id})
    if row is not None:
        title, artist, name = (str(x).strip() if x else "" for x in row)
        shown = f"{artist} - {title}" if artist and title else title or name
        if shown:
            return f'"{shown}"'
    name = getattr(q, "names", {}).get(str(track_id))
    return f'the entry of "{name}"' if name else "a track"


def copy_words(q, track_id) -> str:
    """A going copy's entry by the name of its file (two copies of one song share their
    artist and title): 'the entry of "Sunday (2).mp3"'."""
    name = getattr(q, "names", {}).get(str(track_id))
    return f'the entry of "{name}"' if name else track_words(q, track_id)


def playlist_words(q, playlist_id) -> str:
    row = _one(q, "SELECT Name FROM djmdPlaylist WHERE ID = :i", {"i": playlist_id})
    return f'the playlist "{row[0]}"' if row and row[0] else "a playlist"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _one(q, sql: str, params: dict):
    rows = q(sql, params)
    return rows[0] if rows else None


def plan_undo(section: dict, q, copy_ins: dict | None = None, *, where=None) -> UndoPlan:
    """Decide, per edit and by its current value, what an undo reverses (newest edit
    first). Only the compared field counts; timestamps and counters never do.

    ``copy_ins`` (window ruling N6): folded library place -> {"src", "keep"} for each
    file the run copied in, as the engine decided from the disk. Such a file goes back
    unless ``keep`` says why not; a row the run created for it is one of its rows: it
    is pointed back at the original's restored place (W13), compared on FolderPath like
    a relink, and it decides with the file's other rows whether the file goes back.

    The files are decided first (W13: per file, before anything moves). A file that is
    not going back keeps its rows where they are, and with them what the run gave or
    took through those rows: playlist places, plays, rating, My Tags and history moved
    off a set-aside or cleared copy stay with the copy that stays (edits 6 to 9; W15:
    never onto a copy that is not coming back), and a kept filed copy keeps its genre and
    genre-playlist place. An edit 10 is its cleared file's relink (W14.10): when that
    file is not going back, the entry he uses stays on the library copy and none of the
    file's edits 6 to 10 is reversed.

    ``where`` gives a folder in short form for the sentences (G10); tracks and playlists
    are named by their artist and title and their names, never by a database ID."""
    q = _Named(q, _file_names(section), where)
    plan = UndoPlan()
    index = None
    copy_ins = copy_ins or {}
    edits = section.get("edits", [])
    told: set[str] = set()  # files whose "stays with your library copy" sentence is said
    created: dict[str, list[dict]] = {}
    for r in edits:
        if r["type"] == "track_add" and fold(r["path"]) in copy_ins:
            src = nfc(copy_ins[fold(r["path"])]["src"])
            created.setdefault(fold(r["path"]), []).append({
                "id": r["track_id"], "old_folder_path": src, "old_file_name": src.rsplit("/", 1)[-1],
                "new_folder_path": r["path"], "new_file_name": r["path"].rsplit("/", 1)[-1]})
    parts: dict[int, UndoPlan] = {}
    staying: dict[str, str] = {}  # row ID -> the name of its file, which is not going back
    kept_new: dict[str, str] = {}  # the same, for rows the run created for a filed copy that stays
    for i, r in enumerate(edits):
        if r["type"] not in ("relink", "take_library_copy"):  # every row, journaled or not, by path (W13, W15)
            continue
        index = index or PathIndex(q("SELECT ID, FolderPath FROM djmdContent"))
        part = parts[i] = UndoPlan()
        if r["type"] == "take_library_copy":
            _Planner.take_library_copy(part, q, r, index)
            if part.files_kept and not _listed_at(q, r.get("spare_ids") or [], r["new_path"]):
                part.spare_unlisted.append(r["new_path"])
            if part.files_kept:
                name = Path(r["new_path"]).name
                told.add(name)
                part.left_alone.append(f"{name} is not being put back, so the Rekordbox entry you use stays on your "
                                       f"library copy ({Path(r['library_copy']).name}) with its cues, playlist "
                                       "places, plays, rating, My Tags and history.")
                part.about_files.append(part.left_alone[-1])
                staying.update({str(row["id"]): name for row in r["rows"]})
            continue
        copy = copy_ins.get(fold(r["new_path"]))
        if copy is not None:
            r = {**r, "rows": list(r["rows"]) + created.get(fold(r["new_path"]), [])}
            if copy.get("keep"):
                part.files_kept.append(r["new_path"])
                part.left_alone.append(copy["keep"])
                part.about_files.append(copy["keep"])
                part.kept_why.append([r["new_path"], copy.get("code") or ""])
        if not part.files_kept:
            _Planner.relink(part, q, r, index, copied_in=copy is not None)
        if part.files_kept and not _listed_at(q, [row["id"] for row in r["rows"]], r["new_path"]):
            part.spare_unlisted.append(r["new_path"])
        if part.files_kept:
            staying.update({str(row["id"]): Path(r["new_path"]).name for row in r["rows"]})
            kept_new.update({str(row["id"]): Path(r["new_path"]).name
                             for row in created.get(fold(r["new_path"]), []) if copy is not None})
    linked = {_stays_with(r, staying, {}) for r in edits if r["type"] in ("mytag_move", "history_move")}
    # An entry that took a library copy (edit 10) and is going back with its own copy: what
    # another cleared copy gave it goes back with it (L2's last paragraph), not to the library copy.
    going_back = {str(r["moved_id"]): r["old_path"] for i, r in enumerate(edits)
                  if r["type"] == "take_library_copy" and i in parts and not parts[i].files_kept}

    def say_stays(stays: str, keeper=None) -> None:
        if stays not in told:
            told.add(stays)
            what = ("playlist places, plays, rating, My Tags and history" if stays in linked
                    else "playlist places, plays and rating")
            old = going_back.get(str(keeper))
            with_ = (f"the Rekordbox entry of {Path(old).name}, which is going back with that copy to "
                     f"{_place(getattr(q, 'where', None), Path(old).parent)}") if old else "your library copy"
            plan.left_alone.append(f"{stays} is not being put back, so its {what} stay with {with_}.")
            plan.about_files.append(plan.left_alone[-1])

    for i, r in reversed(list(enumerate(edits))):
        if i in parts:
            for name, value in parts[i].to_dict().items():
                getattr(plan, name).extend(value)
            continue
        if r["type"] == "merge_stats" and r.get("parts") is not None:  # W13a: per copy
            for stays in dict.fromkeys(staying[str(p["id"])] for p in r["parts"] if str(p["id"]) in staying):
                say_stays(stays, r.get("keeper_id"))
            _Planner.merge_parts(plan, q, r, staying)
            continue
        stays = _stays_with(r, staying, kept_new)
        if stays is not None:
            if r["type"] in ("repoint", "merge_stats", "mytag_move", "history_move"):
                say_stays(stays, r.get("keeper_id"))
            continue
        getattr(_Planner, r["type"], _Planner.unknown)(plan, q, r)
    plan.left_alone = list(dict.fromkeys(plan.left_alone))  # one sentence per thing (one per history row repeats)
    plan.notes = list(dict.fromkeys(plan.notes))
    return plan


def _listed_at(q, ids, place: str) -> bool:
    """Does Rekordbox still list one of these rows at ``place`` (so it shows as missing when
    the file there is gone)? Read on the undo's backup: as he left it before the undo."""
    for i in ids:
        cur = _one(q, "SELECT FolderPath FROM djmdContent WHERE ID = :i", {"i": i})
        if cur is not None and cur[0] and same_place(cur[0], place):
            return True
    return False


def _stays_with(r: dict, staying: dict[str, str], kept_new: dict[str, str]) -> str | None:
    """The name of the file that is not going back whose rows this edit took from (edits
    6 to 9), or whose created row it gave a genre or a playlist place; else None."""
    t = r["type"]
    if t in ("repoint", "mytag_move", "history_move"):
        ids = [r.get("dropped_id")]
    elif t == "merge_stats":
        ids = list(r.get("dropped_ids") or [r.get("dropped_id")])
    elif t in ("genre", "playlist_add", "track_add"):
        ids, staying = [r.get("track_id")], kept_new
    else:
        return None
    names = [staying[str(i)] for i in ids if str(i) in staying]
    return names[0] if names else None


class _Planner:
    @staticmethod
    def relink(plan: UndoPlan, q, r: dict, index: PathIndex | None = None, *, copied_in: bool = False) -> None:
        mine = {row["id"] for row in r["rows"]}
        others = [c for c in (index.at(r["new_path"]) if index else []) if c not in mine]
        if others and os.path.exists(r["new_path"]):
            # Rekordbox put a row of its own at the file's new place (a re-import, or
            # another row relocated onto it). Moving the file back would leave that row
            # dead (W15), so the file and all of its rows stay, as for a blocked row.
            plan.files_kept.append(r["new_path"])
            here, name = _place(getattr(q, "where", None), Path(r["new_path"]).parent), Path(r["new_path"]).name
            plan.left_alone += [f"{name} stays where it is, in {here}: in Rekordbox, {track_words(q, c)}, which this "
                                "run did not change, now points at it." for c in others]
            plan.about_files += plan.left_alone[-len(others):]
            plan.kept_why.append([r["new_path"], RB_AT_PLACE])
            return
        # (A copy-in's places were judged by the engine: its original may rightly still
        # sit at the old place, when the holding folder was on another drive.)
        why = None if copied_in else cannot_go_back(r["new_path"], r["old_path"], where=getattr(q, "where", None))
        if why:  # nothing has moved yet: keep this file, its rows are not relinked
            plan.files_kept.append(r["new_path"])
            plan.left_alone.append(why)
            plan.about_files.append(why)
            plan.kept_why.append([r["new_path"], kept_reason(r["new_path"], r["old_path"]) or ""])
            return
        here = _place(getattr(q, "where", None), Path(r["new_path"]).parent)
        plan.notes += [f"In Rekordbox, {track_words(q, c)} points at {Path(r['new_path']).name} in {here}, where that "
                       "file will no longer be: use Relocate on it in Rekordbox." for c in others]
        reverse, blocked = [], []
        for row in r["rows"]:
            cur = _one(q, "SELECT FolderPath FROM djmdContent WHERE ID = :i", {"i": row["id"]})
            if cur is None:
                plan.notes.append(f"{_cap(track_words(q, row['id']))} was deleted in Rekordbox since the run.")
            elif cur[0] == row["new_folder_path"] or (
                    fold(cur[0]) == fold(row["new_folder_path"]) != fold(row["old_folder_path"])):
                reverse.append(row)
            elif fold(cur[0]) != fold(row["old_folder_path"]):
                blocked.append((row, cur[0]))
        if blocked:  # the file and all of its rows are left alone
            plan.files_kept.append(r["new_path"])
            here = _place(getattr(q, "where", None), Path(r["new_path"]).parent)
            for row, cur in blocked:
                plan.left_alone.append(f"{Path(r['new_path']).name} stays where it is, in {here}: in Rekordbox, "
                                       f"{track_words(q, row['id'])} now points at another file "
                                       f"({Path(cur).name}, in {_place(getattr(q, 'where', None), Path(cur).parent)}).")
                plan.about_files.append(plan.left_alone[-1])
            plan.kept_why.append([r["new_path"], RB_MOVED])
            return
        plan.files_back.append([r["new_path"], r["old_path"]])
        if reverse:
            plan.reversals.append({"type": "relink_rows", "rows": [
                {"id": row["id"], "old_folder_path": row["new_folder_path"],
                 "old_file_name": row["new_file_name"], "new_folder_path": row["old_folder_path"],
                 "new_file_name": row["old_file_name"]} for row in reverse]})

    @staticmethod
    def take_library_copy(plan: UndoPlan, q, r: dict, index: PathIndex) -> None:
        """W14.10's inverse: it is the cleared file's relink (from the holding folder back
        to its old place), decided as one, before anything moves: the file goes back only
        when every surviving row is where the run left it (the moved row at the library
        copy, the spare rows in the holding folder) or already at its own old path; a row
        deleted since does not count. Then every row goes back to its own old path in one
        reversal, and the genre goes back when it still holds the value the run gave it.
        A spare row can go back to the library copy only while that file is there: when he
        has removed it, the cleared file stays too (never a row put back at a missing file,
        never an undo that refuses for good)."""
        trial = UndoPlan()
        _Planner.relink(trial, q, r, index)
        if not trial.files_kept and any(  # (the same check verify makes of every path a reversal writes)
                not same_place(row["new_folder_path"], r["old_path"]) and not os.path.exists(row["new_folder_path"])
                for rev in trial.reversals for row in rev["rows"]):
            w = getattr(q, "where", None)
            why = (f"{Path(r['new_path']).name} stays where it is, in {_place(w, Path(r['new_path']).parent)}: your "
                   f"library copy ({Path(r['library_copy']).name}, in {_place(w, Path(r['library_copy']).parent)}) is "
                   "no longer there, so its Rekordbox entry cannot go back to it.")
            trial = UndoPlan(files_kept=[r["new_path"]], left_alone=[why], about_files=[why],
                             kept_why=[[r["new_path"], LIBRARY_COPY_GONE]])
        if trial.files_kept:  # where the entry he uses is now, for the words (U2): deleted or pointed elsewhere
            cur = _one(q, "SELECT FolderPath FROM djmdContent WHERE ID = :i", {"i": r["moved_id"]})
            if cur is None or not same_place(cur[0], r["library_copy"]):
                trial.entry_away.append(r["new_path"])
        for name, value in trial.to_dict().items():
            getattr(plan, name).extend(value)
        if plan.files_kept or r["old_genre_id"] == r["new_genre_id"]:
            return
        cur = _one(q, "SELECT GenreID FROM djmdContent WHERE ID = :i", {"i": r["moved_id"]})
        if cur is not None and cur[0] == r["new_genre_id"]:
            plan.reversals.append({"type": "genre_back", "track_id": r["moved_id"], "genre": None,
                                   "old_genre_id": r["new_genre_id"], "new_genre_id": r["old_genre_id"]})
        elif cur is not None:
            plan.left_alone.append(f"The genre of {track_words(q, r['moved_id'])} stays as it is: it was changed in "
                                   "Rekordbox since the run.")

    @staticmethod
    def _link_back(plan: UndoPlan, q, r: dict, table: str, back: str, what: str) -> None:
        """Edits 8 and 9 reversed (W14.8, W14.9; the file is being put back): a row goes
        back to the going row when it still points at the row that stays and the going row
        still exists; otherwise it stays with the row that stays and is reported."""
        cur = _one(q, f"SELECT ContentID FROM {table} WHERE ID = :i", {"i": r["row_id"]})
        if _one(q, "SELECT ID FROM djmdContent WHERE ID = :i", {"i": r["dropped_id"]}) is None:
            plan.left_alone.append(f"{_cap(copy_words(q, r['dropped_id']))} was deleted in Rekordbox since the run, "
                                   f"so its {what} stays with the copy that stays, {track_words(q, r['keeper_id'])}.")
        elif cur is None:
            plan.left_alone.append(f"{_Planner._link_name(q, table, r)} that the run moved was removed in Rekordbox "
                                   "since the run.")
        elif cur[0] != r["keeper_id"]:
            plan.left_alone.append(f"{_Planner._link_name(q, table, r)} that the run moved was changed in Rekordbox "
                                   "since the run.")
        elif table == "djmdSongMyTag" and _one(q, "SELECT ID FROM djmdSongMyTag WHERE ContentID = :c AND MyTagID = :t",
                                               {"c": r["dropped_id"], "t": r["tag_id"]}) is not None:
            plan.left_alone.append(f"{_cap(copy_words(q, r['dropped_id']))} has {_Planner._link_name(q, table, r)[:1].lower()}{_Planner._link_name(q, table, r)[1:]} "
                                   "again since the run, so the one the run moved stays with the copy that stays, "
                                   f"{track_words(q, r['keeper_id'])}.")
        else:
            plan.reversals.append({"type": back, "row_id": r["row_id"], "from_id": r["keeper_id"],
                                   "to_id": r["dropped_id"]})

    @staticmethod
    def _link_name(q, table: str, r: dict) -> str:
        """A moved My Tag or history entry in his terms (G10): by its tag or its history
        list, never by a database ID."""
        if table == "djmdSongMyTag":
            row = _one(q, "SELECT Name FROM djmdMyTag WHERE ID = :i", {"i": r.get("tag_id")})
            return f'The My Tag "{row[0]}"' if row and row[0] else "A My Tag"
        row = _one(q, "SELECT Name FROM djmdHistory WHERE ID = :i", {"i": r.get("history_id")})
        return f'An entry of the history list "{row[0]}"' if row and row[0] else "A history entry"

    @staticmethod
    def mytag_move(plan: UndoPlan, q, r: dict) -> None:
        _Planner._link_back(plan, q, r, "djmdSongMyTag", "mytag_back", "My Tag")

    @staticmethod
    def history_move(plan: UndoPlan, q, r: dict) -> None:
        _Planner._link_back(plan, q, r, "djmdSongHistory", "history_back", "history entry")

    @staticmethod
    def genre(plan: UndoPlan, q, r: dict) -> None:
        if r["genre_created"]:
            plan.notes.append(f"The genre \"{r['genre']}\" stays in Rekordbox.")
        if is_noop(r):
            return
        cur = _one(q, "SELECT GenreID FROM djmdContent WHERE ID = :i", {"i": r["track_id"]})
        if cur is not None and cur[0] == r["new_genre_id"]:
            plan.reversals.append({"type": "genre_back", "track_id": r["track_id"], "genre": r["genre"],
                                   "old_genre_id": r["new_genre_id"], "new_genre_id": r["old_genre_id"]})
        else:
            plan.left_alone.append(f"{_cap(track_words(q, r['track_id']))} was deleted in Rekordbox since the run, so "
                                   "its genre could not be put back." if cur is None else
                                   f"The genre of {track_words(q, r['track_id'])} stays as it is: it was changed in "
                                   "Rekordbox since the run.")

    @staticmethod
    def playlist_add(plan: UndoPlan, q, r: dict) -> None:
        if r["skipped"]:
            return
        if _one(q, "SELECT ID FROM djmdSongPlaylist WHERE ID = :i", {"i": r["entry_id"]}) is None:
            plan.left_alone.append(f"{_cap(track_words(q, r['track_id']))} was already taken out of "
                                   f"{playlist_words(q, r['playlist_id'])} in Rekordbox.")
            return
        plan.reversals.append({"type": "entry_remove", "entry_id": r["entry_id"],
                               "playlist_id": r["playlist_id"], "track_no": r["track_no"]})
        plan.notes.append(f"{_cap(track_words(q, r['track_id']))} comes out of {playlist_words(q, r['playlist_id'])}; "
                          "the tracks after it move up one place.")

    @staticmethod
    def playlist_create(plan: UndoPlan, q, r: dict) -> None:
        if r["created"]:
            plan.notes.append(f"The playlist \"{r['name']}\" stays in Rekordbox (empty unless you added tracks).")

    @staticmethod
    def track_add(plan: UndoPlan, q, r: dict) -> None:
        # A file it moved never gets a row in the same run (W14.5), so the row already
        # points at the file's place; a copied-in file's row is pointed back at the
        # original with that file's relink (plan_undo).
        plan.remove_in_rekordbox.append({"track_id": r["track_id"], "path": r["path"]})
        plan.notes.append(f"The track added for {Path(r['path']).name} stays in your Collection; remove it inside "
                          "Rekordbox if you want.")

    @staticmethod
    def repoint(plan: UndoPlan, q, r: dict) -> None:
        cur = _one(q, "SELECT ContentID FROM djmdSongPlaylist WHERE ID = :i", {"i": r["entry_id"]})
        if r["mode"] == "in_place":
            if _one(q, "SELECT ID FROM djmdContent WHERE ID = :i", {"i": r["dropped_id"]}) is None:
                plan.left_alone.append(f"{_cap(copy_words(q, r['dropped_id']))} was deleted in Rekordbox since the run, "
                                       f"so its place in {playlist_words(q, r['playlist_id'])} stays with the copy "
                                       f"that stays, {track_words(q, r['keeper_id'])}.")
            elif cur is not None and cur[0] == r["keeper_id"]:
                plan.reversals.append({"type": "repoint_back", "entry_id": r["entry_id"],
                                       "from_id": r["keeper_id"], "to_id": r["dropped_id"]})
            else:
                plan.left_alone.append(f"The place in {playlist_words(q, r['playlist_id'])} that the run gave to "
                                       f"{track_words(q, r['keeper_id'])} was changed in Rekordbox since the run, so "
                                       "it stays as it is.")
        elif cur is not None:
            plan.left_alone.append(f"The place of {copy_words(q, r['dropped_id'])} in "
                                   f"{playlist_words(q, r['playlist_id'])} is already back.")
        elif _one(q, "SELECT ID FROM djmdPlaylist WHERE ID = :p", {"p": r["playlist_id"]}) is None:
            plan.left_alone.append(f"A playlist that held {copy_words(q, r['dropped_id'])} was deleted in Rekordbox "
                                   "since the run, so that place was not put back.")
        elif _one(q, "SELECT ID FROM djmdContent WHERE ID = :i", {"i": r["dropped_id"]}) is None:
            plan.left_alone.append(f"{_cap(copy_words(q, r['dropped_id']))} was deleted in Rekordbox since the run, "
                                   f"so its place in {playlist_words(q, r['playlist_id'])} was not put back.")
        else:
            plan.reversals.append({"type": "entry_reinsert", "row": r["removed_row"],
                                   "playlist_id": r["playlist_id"], "track_no": r["track_no"]})
            plan.notes.append(f"{_cap(copy_words(q, r['dropped_id']))} goes back into "
                              f"{playlist_words(q, r['playlist_id'])} at place {r['track_no']}; the tracks after it "
                              "move down one place.")

    @staticmethod
    def merge_stats(plan: UndoPlan, q, r: dict) -> None:
        cur = _one(q, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = :i", {"i": r["keeper_id"]})
        if cur is None:
            plan.left_alone.append(_keeper_gone(q, r))
            return
        plays = r["plays_added"] if int(cur[0] or 0) >= r["plays_added"] else 0
        rating = r["old_rating"] if cur[1] == r["merged_rating"] else None
        if plays or rating is not None:
            plan.reversals.append({"type": "stats_back", "track_id": r["keeper_id"], "plays_subtract": plays,
                                   "rating_from": r["merged_rating"], "rating_to": rating})
        if not plays and r["plays_added"]:
            plan.left_alone.append(_plays_kept(q, r))
        if rating is None and r["old_rating"] != r["merged_rating"]:
            plan.left_alone.append(_rating_kept(q, r))

    @staticmethod
    def merge_parts(plan: UndoPlan, q, r: dict, staying: dict[str, str]) -> None:
        """W13a: edit 7 reversed per copy. The plays of the going rows whose file is being
        put back are taken off the row that stays (when it still has at least that many);
        its rating goes back to the highest of its own old rating and the ratings of the
        going rows whose part stays, only when he has not changed it since. The rows that
        are not coming back, and the rows he has deleted in Rekordbox since (W13a as
        amended), leave their part with the row that stays."""
        gone = set()
        for p in r["parts"]:
            if str(p["id"]) not in staying and _one(q, "SELECT ID FROM djmdContent WHERE ID = :i",
                                                    {"i": p["id"]}) is None:
                gone.add(str(p["id"]))
                plan.left_alone.append(f"{_cap(copy_words(q, p['id']))} was deleted in Rekordbox since the run, so "
                                       f"its plays stay with the copy that stays, {track_words(q, r['keeper_id'])}.")
        back = [p for p in r["parts"] if str(p["id"]) not in staying and str(p["id"]) not in gone]
        if not back:
            return
        cur = _one(q, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = :i", {"i": r["keeper_id"]})
        if cur is None:
            plan.left_alone.append(_keeper_gone(q, r))
            return
        stays = [p for p in r["parts"] if str(p["id"]) in staying or str(p["id"]) in gone]
        want = sum(int(p["plays"] or 0) for p in back)
        plays = want if int(cur[0] or 0) >= want else 0
        target = max([int(r["old_rating"] or 0)] + [int(p["rating"] or 0) for p in stays])
        untouched = cur[1] == r["merged_rating"]
        rating = target if untouched and target != r["merged_rating"] else None
        if plays or rating is not None:
            plan.reversals.append({"type": "stats_back", "track_id": r["keeper_id"], "plays_subtract": plays,
                                   "rating_from": r["merged_rating"], "rating_to": rating})
        if not plays and want:
            plan.left_alone.append(_plays_kept(q, r))
        if not untouched and target != r["merged_rating"]:
            plan.left_alone.append(_rating_kept(q, r))

    @staticmethod
    def unknown(plan: UndoPlan, q, r: dict) -> None:
        plan.left_alone.append(f"An edit of type {r.get('type')!r} cannot be undone by this version.")


def _keeper_gone(q, r: dict) -> str:
    return ("The entry of the copy that stays was deleted in Rekordbox since the run, so the plays and rating the "
            "run gave it could not be taken back.")


def _plays_kept(q, r: dict) -> str:
    return (f"The play count of {track_words(q, r['keeper_id'])} stays as it is: it is lower now than what the run "
            "added to it.")


def _rating_kept(q, r: dict) -> str:
    return f"The rating of {track_words(q, r['keeper_id'])} stays as it is: it was changed in Rekordbox since the run."
