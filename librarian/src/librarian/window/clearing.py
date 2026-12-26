"""Clearing copies he already has: which Rekordbox entry stays on the kept file (window
rulings N8, L1 to L5, L7).

Each copy in "You already have these" is decided from Rekordbox's facts, against his
library copy:

* TAKE (L2): its entry is the one he uses (a cue the library copy's entry lacks, or the
  library copy has no entry), the library copy's entry has no cue it lacks, and the two
  files hold the same audio at the same place (L7). Its entry takes the library copy
  (writer edit 10); the library copy's old entry gives it its playlist places, plays,
  rating, My Tags and history (edits 6 to 9) and follows this file into the holding
  folder as the spare entry. A library copy takes part in at most one of these: of
  several copies that qualify, the one in the most playlists (then more plays, then the
  lower ID) takes it, and the others are judged by L3 against that entry.
* PLAIN (L1): its entry gives the entry that stays its playlist places, plays, rating, My
  Tags and history (edits 6 to 9) and follows this file into the holding folder. When it
  holds cues the entry that stays lacks (L3), they would stay behind: the row is never
  ticked for him and is left out of "tick the whole group" (L4); he may tick it himself.
* FILE: not in the Collection (or no Rekordbox library): only the file moves.
* BLOCK: Rekordbox knows this copy and not his library copy, and its entry cannot take
  the library copy: not cleared from here (the Collection rule, D3).

The identity of the audio is worked out only for pairs that pass L2 (a) and (b) and
have the same size, as a counted step with progress. Every sentence is in his terms (L5).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..paths import norm_key
from .audioid import audio_identity, same_audio
from .rbfacts import cues_lacking

TAKE, PLAIN, FILE, BLOCK = "take", "plain", "file", "block"
EVERYTHING = "playlist places, plays, rating, My Tags and history"
CLEAR_BLOCK = ("Rekordbox knows this copy and not your library copy, so it is not cleared from here: its "
               "playlist places would have nowhere to go. Add your library copy to Rekordbox first.")
LINE_NO_RB = "No Rekordbox library on this Mac: only the file moves."
LINE_FILE = "Not in your Collection: only the file moves."
LINE_PLAIN = f"Its entry follows it into the holding folder; its {EVERYTHING} move to your library copy."
# A1: Rekordbox's list of missing files can hold other tracks of his, so the advice says which
# rows are the spare entries: those with the folder's own name on disk in their location.
MISSING_TAIL = ("In Rekordbox, choose File > Display All Missing Files. That window can list other tracks of yours "
                "too: select only rows with {names} in their location, then press Delete.")
MISSING_TODO = "After you empty the {folder}, Rekordbox lists the spare {entries} as missing. {tail}"


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def id_key(cid) -> tuple:
    s = str(cid)
    return (0, int(s), s) if s.isdigit() else (1, 0, s)


def staying_entry(entries):
    """Of a file's entries, the one edits 6 to 9 give to, as the writer chooses it: the one
    with cues, else the one in more playlists, else the lower ID."""
    if not entries:
        return None
    return sorted(entries, key=lambda t: (-(t.cues > 0), -t.playlists, id_key(t.id)))[0]


def uses(t) -> str:
    """What he made on an entry, in his terms: "hot cue, 3 playlists, 12 plays"."""
    hot = sum(1 for c in t.cue_list if c.kind > 0)
    mem = len(t.cue_list) - hot
    bits = []
    if hot:
        bits.append("hot cue" if hot == 1 else f"{hot} hot cues")
    if mem:
        bits.append("memory cue" if mem == 1 else f"{mem} memory cues")
    if t.playlists:
        bits.append(_n(t.playlists, "playlist"))
    if t.plays:
        bits.append(_n(t.plays, "play"))
    if t.mytags:
        bits.append(_n(len(t.mytags), "My Tag"))
    if t.history:
        bits.append("in your history")
    return ", ".join(bits)


def cues_behind(n: int, folder: str = "holding folder") -> str:
    """L4's sentence."""
    return (f"This copy's Rekordbox entry has {_n(n, 'cue')} that the copy that stays does not have. Cues do not "
            f"move: they would stay with this entry in the {folder}.")


# --- L4a: at apply, a copy whose preview line no longer holds is left out, with one of these ---------
AGAIN = "Build the preview again to see it."


def more_behind(n: int, *, folder: str = "holding folder", done: str = "cleared", again: str = AGAIN) -> str:
    """More of its cues would stay behind than the preview showed."""
    return (f"Since the preview, its Rekordbox entry has {_n(n, 'cue')} that the copy that stays does not have. Cues "
            f"do not move: {'it' if n == 1 else 'they'} would stay with this entry in the {folder}, so this copy was "
            f"not {done}. {again}")


def fewer_behind(n: int, was: int, *, done: str = "cleared", again: str = AGAIN) -> str:
    """Fewer of its cues would stay behind than the preview showed (none, or some)."""
    now = ("no cue of its Rekordbox entry would stay behind any more" if not n
           else f"its Rekordbox entry has {_n(n, 'cue')} that the copy that stays does not have")
    return f"Since the preview, {now}, not {was} as the preview said, so this copy was not {done}. {again}"


def warning_changed(d) -> str:
    """The same number of cues would stay behind, for another reason than the preview gave."""
    if d.why_not:
        return (f"Since the preview, the reason its entry cannot take your library copy has changed (now: "
                f"{d.why_not}), so this copy was not cleared. {AGAIN}")
    return f"Since the preview, what it says about cues staying behind has changed, so this copy was not cleared. {AGAIN}"


def spare_changed(spare: bool) -> str:
    """A copy whose entry takes the library copy: the library copy's own entry appeared or went."""
    what = ("your library copy has a Rekordbox entry of its own" if spare
            else "your library copy's own Rekordbox entry has gone")
    return (f"Since the preview, {what}, so what happens to the entries is not what the preview said, and this copy "
            f"was not cleared. {AGAIN}")


PLACES_CHANGED = (f"Since the preview, the entry its {EVERYTHING} would go to has changed, so this copy was not "
                  f"cleared. {AGAIN}")


def not_as_shown(d, shown) -> str | None:
    """L4a: why a copy's decision now is not what its preview line promised (the branch,
    the number of cues that would stay behind, its warning), or None when it is. ``shown``
    has the preview item's ``kind``, ``lacking``, ``warn``, ``spare`` and ``rekordbox``
    (its line). A change of kind is the caller's (it has its own sentences)."""
    if d.lacking != shown.lacking:
        return more_behind(d.lacking) if d.lacking > shown.lacking else fewer_behind(d.lacking, shown.lacking)
    if d.warn != shown.warn:
        return warning_changed(d)
    if d.kind == TAKE and d.spare != shown.spare:
        return spare_changed(d.spare)
    if d.kind != TAKE and d.line != shown.rekordbox:
        return PLACES_CHANGED
    return None


@dataclass
class Decision:
    kind: str
    line: str                          # the row's Rekordbox line (L5)
    warn: str | None = None            # L4: why it is never ticked for him
    lacking: int = 0                   # cues that would stay behind
    proof: dict | None = None          # TAKE: the proof of the same audio (W14.10)
    spare: bool = False                # TAKE: his library copy had an entry, which becomes the spare one
    why_not: str | None = None         # why its entry cannot take the library copy, when it was in question
    entry: str | None = None           # the id of the entry at this copy (one only), for the words
    keep_entry: str | None = None      # the id of the entry that stays


@dataclass
class _Pair:
    rid: str
    src: Path
    keep: Path
    mine: list = field(default_factory=list)   # the entries at src
    theirs: list = field(default_factory=list)  # the entries at keep
    why: str | None = None
    pending: bool = False


def _where(p: Path) -> str:
    """A copy named with its folder: "Downloads/Song.mp3"."""
    return f"{p.parent.name}/{p.name}"


def _size(p: Path) -> int | None:
    try:
        return os.stat(p).st_size
    except OSError:
        return None


def _take_line(a, b, *, with_genre: bool) -> str:
    what = uses(a)
    head = f"Rekordbox uses this copy ({what})." if what else "Rekordbox uses this copy."
    if b is None:
        return head + " Your library copy has no entry, so this entry moves onto it with everything on it."
    gets = "genre, " + EVERYTHING if with_genre else EVERYTHING
    return (head + " Its entry moves onto your library copy with everything on it, and takes your library copy's "
            f"{gets}; your library copy's spare entry follows this file into the holding folder.")


def decide(pairs, facts, identity: Callable | None = None, *,
           progress: Callable[[int, int, str], None] = lambda *a: None,
           check: Callable[[], None] = lambda: None) -> dict[str, Decision]:
    """The decision for each ``(id, copy, library copy)``, judged together (several copies
    can pair with one library copy). ``facts`` None: no Rekordbox library. ``identity`` is
    the metadata cache's (it works out ``audioid.audio_identity`` once per file state)."""
    identity = identity or audio_identity
    out: dict[str, Decision] = {}
    if facts is None:
        return {rid: Decision(FILE, LINE_NO_RB) for rid, _s, _k in pairs}
    groups: dict[str, list[_Pair]] = {}
    for rid, src, keep in pairs:
        p = _Pair(rid, Path(src), Path(keep), facts.find_all(src), facts.find_all(keep))
        groups.setdefault(norm_key(p.keep), []).append(p)
    # 1. L2 (a) and (b), one entry on this copy and at most one on the library copy, same size
    todo: dict[str, Path] = {}
    for ps in groups.values():
        for p in ps:
            if not p.mine:
                continue
            if len(p.mine) > 1 or len(p.theirs) > 1:
                p.why = "one of the two files has two Rekordbox entries"
                continue
            a, b = p.mine[0], (p.theirs[0] if p.theirs else None)
            if b is not None and not cues_lacking(a.cue_list, b.cue_list):
                continue  # (a) fails: nothing of its cues would stay behind
            if b is not None and cues_lacking(b.cue_list, a.cue_list):
                p.why = "your library copy's entry has cues this one does not"
                continue
            if _size(p.src) is None or _size(p.src) != _size(p.keep):
                p.why = "the two files are not the same size"
                continue
            p.pending = True
            todo.setdefault(norm_key(p.src), p.src)
            todo.setdefault(norm_key(p.keep), p.keep)
    # 2. the identity of the audio (L7): a counted step with progress
    ids: dict[str, object] = {}
    for i, (k, path) in enumerate(todo.items()):
        check()
        progress(i, len(todo), f"Comparing the audio of {path.name}")
        ids[k] = identity(path)
    if todo:
        progress(len(todo), len(todo), "Audio compared")
    # 3. per library copy: who takes it, then everyone else by L3 against the entry that stays
    for ps in groups.values():
        able = []
        for p in ps:
            if not p.pending:
                continue
            x, y = ids.get(norm_key(p.src)), ids.get(norm_key(p.keep))
            if x is None or y is None:
                p.why = "the audio of the two files could not be compared"
            elif not same_audio(x, y):
                p.why = "the two files do not hold the same audio"
            else:
                able.append((p, x, y))
        able.sort(key=lambda t: (-t[0].mine[0].playlists, -t[0].mine[0].plays, id_key(t[0].mine[0].id)))
        winner = able[0] if able else None
        for p, _x, _y in able[1:]:
            p.why = f"another copy's entry ({_where(able[0][0].src)}) takes your library copy"
        theirs = ps[0].theirs
        staying = winner[0].mine[0] if winner else staying_entry(theirs)
        for p in ps:
            if winner is not None and p is winner[0]:
                a, b = p.mine[0], (theirs[0] if theirs else None)
                genre = b is not None and bool(b.genre) and b.genre != a.genre
                out[p.rid] = Decision(TAKE, _take_line(a, b, with_genre=genre),
                                      proof={"src": winner[1].proof(), "library_copy": winner[2].proof()},
                                      spare=b is not None, entry=a.id, keep_entry=a.id)
                continue
            if not p.mine:
                out[p.rid] = Decision(FILE, LINE_FILE)
                continue
            if staying is None:
                block = CLEAR_BLOCK + (f" (Its entry cannot move onto your library copy: {p.why}.)" if p.why else "")
                out[p.rid] = Decision(BLOCK, block, why_not=p.why, entry=p.mine[0].id)
                continue
            lacking = sum(len(cues_lacking(a.cue_list, staying.cue_list)) for a in p.mine)
            warn = None
            if lacking:
                warn = cues_behind(lacking) + (f" (Its entry cannot take your library copy: {p.why}.)"
                                               if p.why else "")
            line = LINE_PLAIN
            if winner is not None:  # L2's last paragraph: they go to the entry that takes the library copy
                line += (f" They go to the entry of the other copy ({_where(winner[0].src)}), which moves onto your "
                         "library copy.")
            out[p.rid] = Decision(PLAIN, line, warn=warn, lacking=lacking, why_not=p.why,
                                  entry=p.mine[0].id if len(p.mine) == 1 else None, keep_entry=staying.id)
    return out


# --- after the run: what moved in Rekordbox, from the journal (L5) ----------------------------------
def follow_counts(j, kinds=("hold",)) -> dict:
    """From a run's journal: the copies whose entry took the library copy (edit 10), the
    copies whose entries followed them into the holding (or set-aside) folder, the spare
    entries that went there, and how many playlist places, plays and ratings, My Tags and
    history entries moved."""
    from ..journal import DONE, REVERTED

    edits = (j.rekordbox_db or {}).get("edits", [])
    ran = [e for e in j.actions if e.action.kind in kinds and e.status in (DONE, REVERTED)]
    relinked = {norm_key(Path(r["new_path"])) for r in edits if r["type"] == "relink" and r.get("rows")}
    takes = [r for r in edits if r["type"] == "take_library_copy"]
    return {
        "took": sum(1 for e in ran if e.action.library_copy is not None),
        "followed": sum(1 for e in ran if e.action.library_copy is None and norm_key(e.action.dest) in relinked),
        "spare": sum(len(r.get("spare_ids") or []) for r in takes),
        "places": sum(1 for r in edits if r["type"] == "repoint"),
        "removed": sum(1 for r in edits if r["type"] == "repoint" and r.get("mode") == "removed"),
        "merged": sum(len(r.get("dropped_ids") or [r.get("dropped_id")]) for r in edits if r["type"] == "merge_stats"),
        "tags": sum(1 for r in edits if r["type"] == "mytag_move"),
        "history": sum(1 for r in edits if r["type"] == "history_move"),
    }


def moved_words(c: dict, keeper: str, *, detail: bool = True) -> str:
    """"playlist places moved to your library copy: 2; plays and ratings merged: 1; My Tags
    moved: 1; history entries moved: 2" (My Tags and history only when some moved)."""
    out = f"playlist places moved to {keeper}: {c['places']}"
    if c["removed"] and detail:
        out += (f" ({c['removed']} of them {'was' if c['removed'] == 1 else 'were'} already there, so the extra "
                f"{'entry was' if c['removed'] == 1 else 'entries were'} taken out)")
    out += f"; plays and ratings merged: {c['merged']}"
    if c["tags"]:
        out += f"; My Tags moved: {c['tags']}"
    if c["history"]:
        out += f"; history entries moved: {c['history']}"
    return out


def took_words(c: dict) -> str | None:
    """L5: when the entry he uses moved onto his library copy."""
    n = c["took"]
    if not n:
        return None
    said = (f"the Rekordbox {'entry' if n == 1 else 'entries'} you use for {_n(n, 'cleared copy', 'cleared copies')} "
            f"moved onto your library {'copy' if n == 1 else 'copies'} with {'its' if n == 1 else 'their'} cues")
    if c["spare"]:
        s = c["spare"]
        said += (", and the spare entry of your library copy went into the holding folder" if s == 1 and n == 1
                 else f", and {_n(s, 'spare entry', 'spare entries')} of your library copies went into the holding "
                      "folder")
    return said


def missing_tail(*names: str) -> str:
    """A1: what to do in Rekordbox, the same for one entry or many. ``names``: the folders'
    own names on disk, from the paths the caller holds."""
    return MISSING_TAIL.format(names=" or ".join(f'"{n}"' for n in names))


def missing_todo(c: dict, folder: str, on_disk: str) -> str | None:
    """Said once (L5, A1): what to do with spare entries after he empties the folder
    (``on_disk``: that folder's own name)."""
    n = c["followed"] + c["spare"]
    if not n:
        return None
    return MISSING_TODO.format(folder=folder, entries="entry" if n == 1 else "entries", tail=missing_tail(on_disk))


__all__ = ["TAKE", "PLAIN", "FILE", "BLOCK", "Decision", "decide", "uses", "cues_behind", "staying_entry",
           "more_behind", "fewer_behind", "not_as_shown", "PLACES_CHANGED",
           "follow_counts", "moved_words", "took_words", "missing_tail", "missing_todo",
           "CLEAR_BLOCK", "EVERYTHING", "MISSING_TAIL", "MISSING_TODO", "LINE_PLAIN", "LINE_FILE", "LINE_NO_RB"]
