"""rb_edits: the Rekordbox writer's edit types and their read-back (ruling W14).

A helper of ``rb_db``, split off to keep that module small. Nothing here opens a
database: ``_Edits`` works on a pyrekordbox database that ``rb_db.run_edits`` opened
on a scratch copy, and ``holds`` reads through whatever ``q(sql, params)`` it is given.
The record formats are listed in ``rb_db``'s docstring.
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path

ADD_SUFFIXES = {".mp3", ".m4a", ".wav", ".aif", ".aiff", ".flac"}
# The values Rekordbox's own unanalysed rows carry (skeptic facts lens, answer Q2).
ADD_DEFAULTS = dict(
    FileNameS="", Commnt="", Subtitle="", ReleaseDate="", ModifiedByRBM="", DeliveryControl="on",
    DeliveryComment="", Lyricist="", ISRC="", OrgFolderPath="", Reserved1="", ExtInfo="null",
    AnalysisDataPath="", ImagePath="", TrackNo=0, DiscNo=0, Rating=0, ReleaseYear=0, DJPlayCount=0,
    SamplerTrackInfo=0, SamplerPlayOffset=0, SamplerGain=0.0, LyricStatus=0, ServiceID=0,
    Analysed=0, Length=0, BitRate=0, BitDepth=0, BPM=0, SampleRate=0, ColorID="0",
    VideoAssociate="0", KeyID="0",
)


class RbError(RuntimeError):
    """The writer stopped. Subclasses say what state the library is in."""




def nfc(path) -> str:
    return unicodedata.normalize("NFC", str(path))


def fold(path) -> str:
    """Paths are always compared in NFC form with case folded (W14)."""
    return nfc(path).casefold()


def place(path) -> str:
    """Where a path really leads: symlinked folders and '..' resolved, then folded.
    A plan may spell the library through a link or a '..' that the rows do not."""
    return fold(os.path.realpath(nfc(path)))


def same_place(a, b) -> bool:
    return fold(a) == fold(b) or place(a) == place(b)


def _name(path) -> str:
    return fold(str(path).rsplit("/", 1)[-1])


class PathIndex:
    """Track rows by path, found by folded spelling or by real place. Only rows whose
    file name matches are resolved, so a lookup costs a few ``realpath`` calls."""

    def __init__(self, rows) -> None:
        self.path: dict[str, str] = {}
        self.by_name: dict[str, list[str]] = {}
        for cid, fp in rows:
            if fp:
                self.add(str(cid), fp)

    def add(self, cid: str, fp: str) -> None:
        self.path[cid] = fp
        self.by_name.setdefault(_name(fp), []).append(cid)

    def remove(self, cid: str) -> None:
        self.by_name[_name(self.path.pop(cid))].remove(cid)

    def at(self, path) -> list[str]:
        """Every row that points at ``path``, however either is spelled."""
        cands = self.by_name.get(_name(path), [])
        exact = [c for c in cands if fold(self.path[c]) == fold(path)]
        if len(exact) == len(cands):
            return exact
        where = place(path)
        return [c for c in cands if c in exact or place(self.path[c]) == where]




@dataclass(frozen=True)
class Relink:
    """1. Point every row whose path equals ``old_path`` at ``new_path`` (a file the run moves)."""
    old_path: str
    new_path: str
    type = "relink"


@dataclass(frozen=True)
class SetGenre:
    """2. Set a track's Genre by exact name, creating the genre when missing."""
    genre: str
    track_id: str | None = None
    track_path: str | None = None
    type = "genre"


@dataclass(frozen=True)
class AddToPlaylist:
    """3. Append a track to a playlist (by ID, or by name under a parent); skipped if present."""
    track_id: str | None = None
    track_path: str | None = None
    playlist_id: str | None = None
    playlist_name: str | None = None
    parent_id: str = "root"
    type = "playlist_add"


@dataclass(frozen=True)
class CreatePlaylist:
    """4. Create a playlist at the end of its folder, or return the existing one."""
    name: str
    parent_id: str = "root"
    type = "playlist_create"


@dataclass(frozen=True)
class AddTrack:
    """5. Add a track row for a file already in its final place, or (window ruling N6)
    for a file the same run copies in: ``source`` is then read for the rehearsal,
    while ``path``, its final place, is what the row holds."""
    path: str
    title: str | None = None
    source: str | None = None
    type = "track_add"


@dataclass(frozen=True)
class MovePlaces:
    """6. Move a set-aside copy's playlist places to the copy that stays (W14.6, W13).

    ``dropped_path`` is where the set-aside file's rows point when the edit runs: its
    place in the set-aside (or holding) folder, since its rows have followed it there
    first. Every row at that path is handled; ``keeper_path`` names the copy that stays
    (one of its rows is chosen, ``_Edits.keeper``). Each entry's track is changed in
    place, so its position is kept; where the playlist already holds the copy that
    stays, the entry is removed by hand and the later entries renumbered. One journal
    record per entry ("repoint")."""
    dropped_path: str
    keeper_path: str
    type = "repoint"


@dataclass(frozen=True)
class MergeStats:
    """7. Merge the play count (sum) and rating (the higher) of every row of the
    set-aside copies into the row of the copy that stays (W14.7, W13). One edit per
    copy that stays, naming every set-aside copy merged into it, so the undo can take
    back exactly what was added."""
    dropped_paths: list
    keeper_path: str
    type = "merge_stats"


EDIT_TYPES = {c.type: c for c in (Relink, SetGenre, AddToPlaylist, CreatePlaylist, AddTrack, MovePlaces,
                                  MergeStats)}


def edit_to_dict(edit) -> dict:
    return {"type": edit.type, **asdict(edit)}


def edit_from_dict(data: dict):
    data = dict(data)
    kind = data.pop("type")
    if kind == "merge_stats" and "dropped_paths" in data:
        data["dropped_paths"] = list(data["dropped_paths"])
    return EDIT_TYPES[kind](**data)


ENTRY_COLUMNS = ("ID", "PlaylistID", "ContentID", "TrackNo", "UUID", "rb_data_status", "rb_local_data_status",
                 "rb_local_deleted", "rb_local_synced", "usn", "rb_local_usn", "created_at", "updated_at")


def _id_key(cid: str):
    """Lower ID first: numerically when both are numbers (his IDs are numbers as text)."""
    return (0, int(cid), "") if str(cid).isdigit() else (1, 0, str(cid))


def _tag_title(path: Path) -> str | None:
    try:
        import mutagen

        f = mutagen.File(path, easy=True)
        title = (f.tags or {}).get("title") if f is not None else None
        return str(title[0]).strip() or None if title else None
    except Exception:
        return None


class _Edits:
    """Edits applied to one open scratch database, with a folded path index."""

    def __init__(self, db) -> None:
        from pyrekordbox.db6 import tables

        self.db, self.t = db, tables
        # pyrekordbox makes new IDs as ints; his rows hold text IDs, and SQLAlchemy cannot
        # sort a mix of both. Text, as Rekordbox stores them.
        gen = db.generate_unused_id
        db.generate_unused_id = lambda *a, **k: str(gen(*a, **k))
        self.touched: set = set()  # one edit per field per row, so every edit reads back
        self.index = PathIndex(db.session.execute(_text("SELECT ID, FolderPath FROM djmdContent")))
        self.keepers: dict[str, dict] = {}  # copy that stays (folded path) -> its chosen row

    def sql(self, statement: str, params: dict | None = None) -> list:
        """Plain SQL through pyrekordbox's own session, after flushing what is pending."""
        self.db.flush()
        return self.db.session.execute(_text(statement), params or {}).fetchall()

    def content(self, cid):
        return self.db.query(self.t.DjmdContent).filter_by(ID=str(cid)).one_or_none()

    def track(self, track_id, track_path):
        if track_id is not None:
            ids = [str(track_id)]
        else:
            ids = self.index.at(track_path or "")
            if len(ids) > 1:
                raise RbError(f"{len(ids)} Rekordbox tracks point at {track_path}; choose one by ID.")
        row = self.content(ids[0]) if ids else None
        if row is None:
            raise RbError(f"No Rekordbox track {track_id or track_path}.")
        return row

    def playlist(self, e):
        P = self.t.DjmdPlaylist
        if e.playlist_id is not None:
            found = self.db.query(P).filter_by(ID=str(e.playlist_id)).all()
        else:
            found = self.db.query(P).filter_by(ParentID=e.parent_id, Name=e.playlist_name, Attribute=0).all()
        if len(found) != 1:
            raise RbError(f"Playlist {e.playlist_id or e.playlist_name!r}: found {len(found)}, need exactly one.")
        return found[0]

    def touch(self, *key) -> None:
        if key in self.touched:
            raise RbError(f"One run cannot change the same thing twice ({key[0]} of track {key[1]}).")
        self.touched.add(key)

    def renumber_after(self, playlist_id, track_no, delta) -> int:
        S = self.t.DjmdSongPlaylist
        later = self.db.query(S).filter(S.PlaylistID == playlist_id, S.TrackNo > track_no).all()
        for song in later:
            song.TrackNo = song.TrackNo + delta
        return len(later)

    # -- the five edit types ------------------------------------------------------------
    def relink(self, e: Relink) -> dict:
        # Rows are found by spelling or by real place, and written at the file's real
        # place: the plan may reach the library through a symlinked folder or a '..'.
        new_p = nfc(os.path.realpath(nfc(e.new_path)))
        if not same_place(e.old_path, e.new_path) and self.index.at(e.new_path):
            raise RbError(f"A Rekordbox track already points at {new_p}; the file cannot be relinked there.")
        new_name, rows = new_p.rsplit("/", 1)[-1], []
        for cid in self.index.at(e.old_path):
            self.touch("path", cid)
            c = self.content(cid)
            rows.append({"id": cid, "old_folder_path": c.FolderPath, "old_file_name": c.FileNameL,
                         "new_folder_path": new_p, "new_file_name": new_name})
            c.FolderPath = new_p  # the order update_content_path uses (W7)
            if c.FileNameL != new_name:
                c.FileNameL = new_name
            self.index.remove(cid)
            self.index.add(cid, new_p)
        return {"type": "relink", "old_path": str(e.old_path), "new_path": nfc(e.new_path), "rows": rows}

    def genre(self, e: SetGenre) -> dict:
        c = self.track(e.track_id, e.track_path)
        self.touch("genre", str(c.ID))
        found = self.db.query(self.t.DjmdGenre).filter_by(Name=e.genre).all()  # exact, no case folding
        if len(found) > 1:
            raise RbError(f"Rekordbox has {len(found)} genres named exactly {e.genre!r}. Rename or merge one "
                          "of them in Rekordbox, then try again.")
        g = found[0] if found else self.db.add_genre(e.genre)
        old, new = c.GenreID, str(g.ID)
        if old != new:
            c.GenreID = new
        return {"type": "genre", "track_id": str(c.ID), "genre": e.genre, "old_genre_id": old,
                "new_genre_id": new, "genre_created": not found}

    def playlist_add(self, e: AddToPlaylist) -> dict:
        pl, c = self.playlist(e), self.track(e.track_id, e.track_path)
        if pl.Attribute != 0:
            raise RbError(f"{pl.Name!r} is a folder or smart playlist; tracks cannot be added to it.")
        rec = {"type": "playlist_add", "playlist_id": str(pl.ID), "track_id": str(c.ID)}
        have = self.db.query(self.t.DjmdSongPlaylist).filter_by(PlaylistID=str(pl.ID), ContentID=str(c.ID)).first()
        if have is not None:
            return {**rec, "entry_id": str(have.ID), "track_no": have.TrackNo, "skipped": True}
        song = self.db.add_to_playlist(pl, c)  # append only: no track_no, no renumbering
        return {**rec, "entry_id": str(song.ID), "track_no": song.TrackNo, "skipped": False}

    def playlist_create(self, e: CreatePlaylist) -> dict:
        P = self.t.DjmdPlaylist
        found = self.db.query(P).filter_by(ParentID=e.parent_id, Name=e.name, Attribute=0).all()
        if len(found) > 1:
            raise RbError(f"There are {len(found)} playlists named {e.name!r} in that folder.")
        pl = found[0] if found else self.db.create_playlist(
            e.name, parent=None if e.parent_id == "root" else e.parent_id)
        return {"type": "playlist_create", "playlist_id": str(pl.ID), "parent_id": e.parent_id,
                "name": e.name, "created": not found}

    def track_add(self, e: AddTrack) -> dict:
        path = Path(e.path)
        if path.suffix.lower() not in ADD_SUFFIXES:
            raise RbError(f"Only mp3, m4a, wav, aif, aiff and flac files can be added: {path.name}")
        if self.index.at(path):
            raise RbError(f"A Rekordbox track already exists for {path}.")
        if os.path.exists(nfc(path)):
            path = Path(nfc(path))
        read = path
        if e.source is not None and not path.is_file():
            # The copy is not in its place yet (it is made after the rehearsal): read the
            # source, then write the final place on the row (N6).
            read = Path(nfc(e.source)) if os.path.exists(nfc(e.source)) else Path(e.source)
            path = Path(nfc(path))
            if read.suffix.lower() != path.suffix.lower():
                raise RbError(f"The source and the final place of {path.name} have different formats.")
        if not read.is_file():
            raise RbError(f"The file must be in its final place before its track is added: {read}")
        title = e.title or _tag_title(read) or path.stem
        c = self.db.add_content(read, Title=title, **ADD_DEFAULTS)
        if read != path:
            c.FolderPath, c.FileNameL = str(path), path.name
        self.index.add(str(c.ID), str(path))
        rec = {"type": "track_add", "path": str(path), "track_id": str(c.ID), "title": title}
        if e.source is not None:
            rec["source"] = str(e.source)
        return rec

    # -- edits 6 and 7 (the duplicates step) ----------------------------------------------
    def keeper(self, path) -> dict:
        """The row of the copy that stays. With two rows (W14.6, W14.7): the one with
        cues, else the one in more playlists, else the lower ID; the journal says which."""
        k = fold(path)
        if k in self.keepers:
            return self.keepers[k]
        ids = sorted(self.index.at(path), key=_id_key)
        if not ids:
            raise RbError(f"The copy that stays ({path}) is not in your Rekordbox Collection, so nothing can "
                          "move to it. Scan again.")
        facts = [(cid, self.sql("SELECT count(*) FROM djmdCue WHERE ContentID = :c", {"c": cid})[0][0],
                  self.sql("SELECT count(DISTINCT PlaylistID) FROM djmdSongPlaylist WHERE ContentID = :c",
                           {"c": cid})[0][0]) for cid in ids]
        facts.sort(key=lambda f: (-(f[1] > 0), -f[2], _id_key(f[0])))
        best, choice = facts[0], None
        if len(facts) > 1:
            nxt = facts[1]
            why = ("it has cues" if (best[1] > 0) != (nxt[1] > 0)
                   else "it is in more playlists" if best[2] != nxt[2] else "it has the lower ID")
            choice = (f"The copy that stays has {len(facts)} Rekordbox entries ({', '.join(f[0] for f in facts)}); "
                      f"entry {best[0]} was used: {why}.")
        self.keepers[k] = {"id": best[0], "ids": ids, "choice": choice}
        return self.keepers[k]

    def _dropped_rows(self, path, keeper: dict) -> list[str]:
        ids = sorted(self.index.at(path), key=_id_key)
        if set(ids) & set(keeper["ids"]):
            raise RbError(f"{path} is the copy that stays as well as a copy set aside; nothing was changed.")
        return ids

    def repoint(self, e: MovePlaces) -> list[dict]:
        """6, per playlist entry of every row of the set-aside copy: the entry's track is
        set to the copy that stays (position kept), or, where the playlist already holds
        the copy that stays, the entry is removed by hand (never ``remove_from_playlist``,
        which commits), the later entries renumbered, and the removed row journaled in full."""
        S = self.t.DjmdSongPlaylist
        k = self.keeper(e.keeper_path)
        marks = {f"k{i}": cid for i, cid in enumerate(k["ids"])}
        among = ", ".join(f":{m}" for m in marks)
        out = []
        for did in self._dropped_rows(e.dropped_path, k):
            entries = self.sql("SELECT ID FROM djmdSongPlaylist WHERE ContentID = :c ORDER BY PlaylistID, TrackNo, ID",
                               {"c": did})
            for (eid,) in entries:
                eid = str(eid)
                self.touch("entry", eid)
                song = self.db.query(S).filter_by(ID=eid).one()
                pid, no = str(song.PlaylistID), song.TrackNo
                rec = {"type": "repoint", "entry_id": eid, "playlist_id": pid, "dropped_id": did,
                       "keeper_id": k["id"], "track_no": no}
                if k["choice"]:
                    rec["keeper_choice"] = k["choice"]
                there = self.sql(f"SELECT count(*) FROM djmdSongPlaylist WHERE PlaylistID = :p AND ContentID IN ({among})",
                                 {"p": pid, **marks})[0][0]
                if there:
                    row = dict(self.db.session.execute(_text("SELECT * FROM djmdSongPlaylist WHERE ID = :i"),
                                                       {"i": eid}).mappings().one())
                    self.db.delete(song)
                    self.db.flush()
                    rec.update(mode="removed", removed_row=row, renumbered=self.renumber_after(pid, no, -1))
                else:
                    song.ContentID = k["id"]
                    rec["mode"] = "in_place"
                out.append(rec)
        return out

    def merge_stats(self, e: MergeStats) -> list[dict]:
        """7: the play counts of every row of the set-aside copies are added to the row
        that stays, and its rating becomes the highest of them all."""
        k = self.keeper(e.keeper_path)
        dropped: list[str] = []
        for p in e.dropped_paths:
            dropped += [d for d in self._dropped_rows(p, k) if d not in dropped]
        if not dropped:
            return []
        self.touch("stats", k["id"])
        c = self.content(k["id"])
        old_plays, old_rating = int(c.DJPlayCount or 0), int(c.Rating or 0)
        rows = [self.content(d) for d in dropped]
        added = sum(int(r.DJPlayCount or 0) for r in rows)
        merged = max([old_rating] + [int(r.Rating or 0) for r in rows])
        if added:
            c.DJPlayCount = old_plays + added
        if merged != old_rating:
            c.Rating = merged
        # W13a: each going row's part, as it was, so an undo takes back only the parts of
        # the copies that come back.
        parts = [{"id": d, "plays": int(r.DJPlayCount or 0), "rating": int(r.Rating or 0)}
                 for d, r in zip(dropped, rows)]
        rec = {"type": "merge_stats", "dropped_id": dropped[0], "dropped_ids": dropped, "keeper_id": k["id"],
               "plays_added": added, "old_plays": old_plays, "old_rating": old_rating, "merged_rating": merged,
               "parts": parts}
        if k["choice"]:
            rec["keeper_choice"] = k["choice"]
        return [rec]

    # -- reversals written by an undo (decided in rb_undo) --------------------------------
    def relink_rows(self, r: dict) -> dict:
        for row in r["rows"]:
            c = self.content(row["id"])
            c.FolderPath = row["new_folder_path"]
            if c.FileNameL != row["new_file_name"]:
                c.FileNameL = row["new_file_name"]
        return r

    def genre_back(self, r: dict) -> dict:
        self.content(r["track_id"]).GenreID = r["new_genre_id"]
        return r

    def entry_remove(self, r: dict) -> dict:
        song = self.db.query(self.t.DjmdSongPlaylist).filter_by(ID=r["entry_id"]).one()
        pid, no = song.PlaylistID, song.TrackNo
        self.db.delete(song)  # by hand, never remove_from_playlist (it commits)
        self.db.flush()
        return {**r, "renumbered": self.renumber_after(pid, no, -1)}

    def repoint_back(self, r: dict) -> dict:
        self.db.query(self.t.DjmdSongPlaylist).filter_by(ID=r["entry_id"]).one().ContentID = r["to_id"]
        return r

    def stats_back(self, r: dict) -> dict:
        c = self.content(r["track_id"])
        c.DJPlayCount = int(c.DJPlayCount or 0) - r["plays_subtract"]
        if r.get("rating_to") is not None:
            c.Rating = r["rating_to"]
        return r

    def entry_reinsert(self, r: dict) -> dict:
        """W13, the inverse of 6's removal: the journaled row goes back at its old number
        and the later entries shift up by one; when the playlist is now shorter than that,
        it is appended at the end and the record says so."""
        row = dict(r["row"])
        cols = {c[1] for c in self.sql('PRAGMA table_info("djmdSongPlaylist")')}
        bad = [c for c in row if c not in cols]
        if bad or not row.get("ID") or not row.get("PlaylistID"):
            raise RbError(f"internal: the journaled playlist entry cannot be put back ({', '.join(bad) or 'no ID'}).")
        if self.sql("SELECT count(*) FROM djmdSongPlaylist WHERE ID = :i", {"i": row["ID"]})[0][0]:
            raise RbError(f"internal: playlist entry {row['ID']} is already there.")
        pid = str(row["PlaylistID"])
        want = int(r.get("track_no") or row.get("TrackNo") or 1)
        n = self.sql("SELECT count(*) FROM djmdSongPlaylist WHERE PlaylistID = :p", {"p": pid})[0][0]
        no = min(want, n + 1)
        shifted = self.renumber_after(pid, no - 1, +1)
        row["TrackNo"] = no
        names = list(row)
        self.db.flush()
        self.db.session.execute(_text(f'INSERT INTO djmdSongPlaylist ({", ".join(f"{c}" for c in names)}) '
                                      f'VALUES ({", ".join(f":{c}" for c in names)})'), row)
        return {**r, "placed_at": no, "appended": no != want, "shifted": shifted}


_REVERSALS = {"relink_rows", "genre_back", "entry_remove", "repoint_back", "stats_back", "entry_reinsert"}


def _text(sql):
    from sqlalchemy import text

    return text(sql)




def is_noop(r: dict) -> bool:
    """Edits that changed nothing, so their read-back cannot tell applied from not."""
    t = r["type"]
    return ((t in ("relink", "relink_rows") and not r["rows"])
            or (t in ("genre", "genre_back") and r["old_genre_id"] == r["new_genre_id"])
            or (t == "playlist_add" and r["skipped"])
            or (t == "playlist_create" and not r["created"])
            or t in ("merge_stats", "stats_back"))


def holds(q, r: dict) -> bool | None:
    """Does record ``r`` read back as applied? True, False, or None (cannot tell)."""
    if is_noop(r):
        return None
    t, one = r["type"], (lambda sql, p: (q(sql, p) or [None])[0])
    if t in ("relink", "relink_rows"):
        states = set()
        for row in r["rows"]:
            cur = one("SELECT FolderPath, FileNameL FROM djmdContent WHERE ID = :i", {"i": row["id"]})
            if cur is None:
                continue  # deleted in Rekordbox since: tells nothing
            if tuple(cur) == (row["new_folder_path"], row["new_file_name"]):
                states.add(True)
            elif fold(cur[0]) == fold(row["old_folder_path"]):
                states.add(False)
            else:
                states.add(None)
        return states.pop() if len(states) == 1 else None
    if t in ("genre", "genre_back"):
        cur = one("SELECT GenreID FROM djmdContent WHERE ID = :i", {"i": r["track_id"]})
        return None if cur is None else {r["new_genre_id"]: True, r["old_genre_id"]: False}.get(cur[0])
    if t == "playlist_add":
        return one("SELECT ID FROM djmdSongPlaylist WHERE ID = :i AND PlaylistID = :p AND ContentID = :c",
                   {"i": r["entry_id"], "p": r["playlist_id"], "c": r["track_id"]}) is not None
    if t == "playlist_create":
        return one("SELECT ID FROM djmdPlaylist WHERE ID = :i AND Name = :n",
                   {"i": r["playlist_id"], "n": r["name"]}) is not None
    if t == "track_add":
        return one("SELECT ID FROM djmdContent WHERE ID = :i AND FolderPath = :f",
                   {"i": r["track_id"], "f": r["path"]}) is not None
    if t == "entry_remove":
        return one("SELECT ID FROM djmdSongPlaylist WHERE ID = :i", {"i": r["entry_id"]}) is None
    if t == "repoint" and r.get("mode") == "removed":
        return one("SELECT ID FROM djmdSongPlaylist WHERE ID = :i", {"i": r["entry_id"]}) is None
    if t in ("repoint", "repoint_back"):
        to = r.get("to_id", r.get("keeper_id"))
        cur = one("SELECT ContentID FROM djmdSongPlaylist WHERE ID = :i", {"i": r["entry_id"]})
        return None if cur is None else cur[0] == to
    if t == "entry_reinsert":
        return one("SELECT ID FROM djmdSongPlaylist WHERE ID = :i", {"i": r["row"]["ID"]}) is not None
    return None


def expected_counts(before: dict, records: list[dict]) -> dict:
    """Before-counts plus exactly what the records imply; cues, My Tags, history never move."""
    exp = dict(before)
    for r in records:
        t = r["type"]
        exp["tracks"] += t == "track_add"
        exp["entries"] += ((t == "playlist_add" and not r["skipped"]) + (t == "entry_reinsert")
                           - (t == "entry_remove") - (t == "repoint" and r.get("mode") == "removed"))
    return exp
