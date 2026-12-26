"""Nothing he made in Rekordbox is left behind, on the New music page (window rulings N8,
L1 to L5, L7): which entry stays on the kept file when a copy he already has is cleared
from Downloads, the whole-group tick, the preview and apply checks of the same audio, the
run with edit 10 and edits 6 to 9, its words and its undo. Made-up files and a test
database only."""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from mutagen.easyid3 import EasyID3
from rb_testdb import _remove_scratch_folders, add_entry, add_track, fake_probes, ins  # noqa: F401  (autouse fixture)
from test_window_clear import _entries, _file, _idle, _q
from test_window_newmusic import PL_HOUSE, _rows, _scan, dj_library, home, mp3  # noqa: F401  (fixtures)
from test_window_routes import _client

from librarian.window import clearing as C
from librarian.window.audioid import Identity
from librarian.window.rbfacts import Cue, TrackFact

PL_FRIDAY = "700"
SONG = "Ana Sol - Song.mp3"


# --- the decisions, on made-up facts ------------------------------------------------------------
class Facts:
    def __init__(self, entries: dict):
        self.entries = {str(k): v for k, v in entries.items()}

    def find_all(self, p):
        return list(self.entries.get(str(p), []))

    def find(self, p):
        e = self.find_all(p)
        return e[-1] if e else None


def tf(cid, path, *, cues=(), playlists=0, plays=0, mytags=(), history=0, genre=None) -> TrackFact:
    cl = [Cue(*c) for c in cues]
    return TrackFact(id=cid, path=str(path), cues=len(cl), cue_list=cl, playlists=playlists, plays=plays,
                     mytags=list(mytags), history=history, genre=genre)


HOT_A = (1, 1000, 0, "1.1Bars")


@pytest.fixture
def files(tmp_path):
    def make(name, size=1000):
        p = tmp_path / name
        p.write_bytes(b"x" * size)
        return p
    return make


def ident(audio="aa", size=1000, start=10):
    return Identity(size, 1, start, size - start, (audio * 32)[:64])


def test_l2_the_entry_he_uses_takes_the_library_copy(files):
    a, b = files("dl.mp3"), files("lib.mp3")
    facts = Facts({a: [tf("20", a, cues=[HOT_A], playlists=3, plays=12, history=1)],
                   b: [tf("10", b, mytags=["900"], history=1, genre="House", playlists=1)]})
    asked, steps = [], []
    d = C.decide([("r1", a, b)], facts, lambda p: asked.append(p.name) or ident(),
                 progress=lambda i, n, lab: steps.append((i, n, lab)))["r1"]
    assert d.kind == C.TAKE and d.spare and d.warn is None
    assert d.proof == {"src": ident().proof(), "library_copy": ident().proof()}
    assert sorted(asked) == ["dl.mp3", "lib.mp3"]  # worked out once per file
    assert steps[:2] == [(0, 2, "Comparing the audio of dl.mp3"), (1, 2, "Comparing the audio of lib.mp3")]
    assert d.line == ("Rekordbox uses this copy (hot cue, 3 playlists, 12 plays, in your history). Its entry moves "
                      "onto your library copy with everything on it, and takes your library copy's genre, playlist "
                      "places, plays, rating, My Tags and history; your library copy's spare entry follows this file "
                      "into the holding folder.")
    # with no entry on the library copy: it simply moves onto it
    d = C.decide([("r1", a, b)], Facts({a: facts.entries[str(a)]}), lambda p: ident())["r1"]
    assert d.kind == C.TAKE and not d.spare
    assert d.line.endswith("Your library copy has no entry, so this entry moves onto it with everything on it.")


def test_l3_and_l4_when_the_entry_cannot_take_the_library_copy(files):
    a, b, c = files("dl.mp3"), files("lib.mp3"), files("short.mp3", 900)
    mine = tf("20", a, cues=[HOT_A], playlists=2)
    asked = []

    def run(facts, identity=lambda p: asked.append(p) or ident(), keep=b):
        return C.decide([("r1", a, keep)], facts, identity)["r1"]

    # (a) fails: the library copy's entry has the same cue (within two seconds): plain, ticked by the group tick
    d = run(Facts({a: [mine], b: [tf("10", b, cues=[(1, 2500, 0, "1.1Bars")])]}))
    assert (d.kind, d.warn, asked) == (C.PLAIN, None, [])
    assert d.line == C.LINE_PLAIN
    # (b) fails: each has a cue the other lacks
    d = run(Facts({a: [mine], b: [tf("10", b, cues=[(2, 9000, 0, "")])]}))
    assert d.kind == C.PLAIN and d.lacking == 1 and asked == []
    assert d.warn == C.cues_behind(1) + " (Its entry cannot take your library copy: your library copy's entry has cues this one does not.)"
    # not the same size: never read
    d = run(Facts({a: [mine], c: [tf("10", c)]}), keep=c)
    assert d.kind == C.PLAIN and d.why_not == "the two files are not the same size" and asked == []
    # not the same audio, or the audio cannot be told
    d = run(Facts({a: [mine], b: [tf("10", b)]}), identity=lambda p: ident("aa" if p == a else "bb"))
    assert d.kind == C.PLAIN and d.why_not == "the two files do not hold the same audio" and d.lacking == 1
    d = run(Facts({a: [mine], b: [tf("10", b)]}), identity=lambda p: None)
    assert d.why_not == "the audio of the two files could not be compared" and d.warn.startswith(C.cues_behind(1))
    # a path with two entries is never part of L2
    d = run(Facts({a: [mine], b: [tf("10", b), tf("11", b, cues=[(2, 1, 0, "")])]}))
    assert d.kind == C.PLAIN and d.why_not == "one of the two files has two Rekordbox entries" and asked == []
    assert d.keep_entry == "11"  # the entry the writer gives to: the one with cues
    # no entry on the library copy and not the same audio: the Collection rule
    d = run(Facts({a: [mine]}), identity=lambda p: ident("aa" if p == a else "bb"))
    assert d.kind == C.BLOCK and d.line == C.CLEAR_BLOCK + (" (Its entry cannot move onto your library copy: the "
                                                            "two files do not hold the same audio.)")
    # not in the Collection; no Rekordbox library
    assert run(Facts({b: [tf("10", b)]})).kind == C.FILE and run(Facts({})).line == C.LINE_FILE
    assert C.decide([("r1", a, b)], None).get("r1").line == C.LINE_NO_RB


def test_l2_several_cleared_copies_pair_with_one_library_copy(files):
    """The one in the most playlists (then more plays, then the lower ID) takes the library
    copy; the others are judged by L3 against that entry."""
    a1, a2, a3, a4, b = (files(f"{n}.mp3") for n in ("one", "two", "three", "four", "lib"))
    facts = Facts({
        a1: [tf("31", a1, cues=[HOT_A], playlists=2, plays=50)],
        a2: [tf("32", a2, cues=[HOT_A], playlists=3, plays=1)],          # most playlists: takes it
        a3: [tf("30", a3, cues=[(1, 1500, 0, "1.1Bars")], playlists=3)],  # as many playlists, fewer plays
        a4: [tf("33", a4, cues=[(2, 60000, 0, "Drop")])],                 # a cue the winner lacks
        b: [tf("10", b)],
    })
    out = C.decide([(f"r{i}", p, b) for i, p in enumerate((a1, a2, a3, a4))], facts, lambda p: ident())
    assert out["r1"].kind == C.TAKE and out["r1"].entry == "32"
    for r in ("r0", "r2"):  # their hot cue A is on the winner too: plain, in the group tick
        assert out[r].kind == C.PLAIN and out[r].warn is None and out[r].keep_entry == "32"
        assert out[r].why_not == f"another copy's entry ({a2.parent.name}/two.mp3) takes your library copy"
        assert out[r].line == C.LINE_PLAIN + (f" They go to the entry of the other copy ({a2.parent.name}/two.mp3), "
                                              "which moves onto your library copy.")
    assert out["r3"].kind == C.PLAIN and out["r3"].lacking == 1 and out["r3"].warn.startswith(C.cues_behind(1))
    # the lower ID decides when playlists and plays are equal
    facts.entries[str(a3)] = [tf("29", a3, cues=[HOT_A], playlists=3, plays=1)]
    assert C.decide([("x", a2, b), ("y", a3, b)], facts, lambda p: ident())["y"].kind == C.TAKE


# --- through the routes: a scan, the preview, the run and its undo --------------------------------
def _seed(c, table, **vals):
    ins(c, table, **vals)


@pytest.fixture
def pair(tmp_path, home):
    """His library copy is the Downloads file copied and its genre tag rewritten (same size,
    same audio start). The Downloads entry (20) is the one he uses: a hot cue, his own
    playlist Friday, 7 plays and a history entry. The library entry (10): a My Tag, a
    history entry, the Genre House, in the House genre playlist, 2 plays."""
    lib = tmp_path / "Music" / "Library"
    for g in ("House", "Amapiano"):
        (lib / g).mkdir(parents=True)
    mp3(lib / "Amapiano" / "Zed Ono - Other.mp3", 200, artist="Zed Ono", title="Other")
    a = mp3(home / "Downloads" / SONG, 240, artist="Ana Sol", title="Song", genre="Afro House")
    b = lib / "House" / SONG
    shutil.copyfile(a, b)
    t = EasyID3(b)
    t["genre"] = "House"
    t.save()
    assert a.stat().st_size == b.stat().st_size
    from rb_testdb import HOUSE_GENRE, build_db

    db = build_db(tmp_path / "rb", xml=True)
    dj_library(db, names=(("House", PL_HOUSE),))
    add_track(db, "10", str(b), genre=HOUSE_GENRE, plays=2, rating=2)
    add_track(db, "20", str(a), plays=7, rating=4)
    add_entry(db, PL_HOUSE, "10", 1)
    c = sqlite3.connect(db)
    _seed(c, "djmdPlaylist", ID=PL_FRIDAY, Seq=9, Name="Friday", Attribute=0, ParentID="root", UUID="u-fri")
    _seed(c, "djmdSongPlaylist", ID="e-fri-20", PlaylistID=PL_FRIDAY, ContentID="20", TrackNo=1, UUID="u-ef")
    _seed(c, "djmdCue", ID="cue-20", ContentID="20", InMsec=1000, OutMsec=-1, Kind=1, Comment="1.1Bars", UUID="u-q")
    _seed(c, "djmdSongMyTag", ID="mt-10", MyTagID="900", ContentID="10", UUID="u-m")
    _seed(c, "djmdSongHistory", ID="h-10", HistoryID="800", ContentID="10", TrackNo=1, UUID="u-h1")
    _seed(c, "djmdSongHistory", ID="h-20", HistoryID="801", ContentID="20", TrackNo=1, UUID="u-h2")
    c.commit()
    c.close()
    return lib, db, a, b


def _state(live):
    return {
        "paths": dict(_q(live, "SELECT ID, FolderPath FROM djmdContent WHERE ID IN ('10', '20')")),
        "genre": dict(_q(live, "SELECT ID, GenreID FROM djmdContent WHERE ID IN ('10', '20')")),
        "stats": dict((r[0], r[1:]) for r in _q(live, "SELECT ID, DJPlayCount, Rating FROM djmdContent "
                                                     "WHERE ID IN ('10', '20')")),
        "cue": _q(live, "SELECT ContentID FROM djmdCue"),
        "tag": _q(live, "SELECT ContentID FROM djmdSongMyTag"),
        "history": sorted(_q(live, "SELECT ID, ContentID FROM djmdSongHistory")),
        "house": _entries(live, PL_HOUSE), "friday": _entries(live, PL_FRIDAY),
    }


def test_the_entry_he_uses_moves_onto_his_library_copy_and_undo_puts_it_back(tmp_path, home, pair):
    lib, live, a, b = pair
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    assert row["group"] == "have" and row["clear_kind"] == C.TAKE and row["clear_all"] and not row["clear_warn"]
    assert row["clear_line"].startswith("Rekordbox uses this copy (hot cue, 1 playlist, 7 plays, in your history). "
                                        "Its entry moves onto your library copy with everything on it, and takes "
                                        "your library copy's genre, playlist places")
    before = _state(live)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert [(c["src_name"], c["takes"], c["rekordbox"]) for c in p["clears"]] == [(SONG, True, row["clear_line"])]
    r = _file(client, p["id"])
    hold = ctx.settings.holding / r["run_id"] / SONG
    assert r["ok"] and r["cleared"] == 1 and hold.exists() and not a.exists() and b.exists()
    assert r["rekordbox"] == ("Rekordbox was updated: the Rekordbox entry you use for 1 cleared copy moved onto your "
                              "library copy with its cues, and the spare entry of your library copy went into the "
                              "holding folder; playlist places moved to your library copies: 1; plays and ratings "
                              "merged: 1; My Tags moved: 1; history entries moved: 1.")
    assert r["notes"] == [
        "After you empty the holding folder, Rekordbox lists the spare entry as missing. In Rekordbox, choose File > "
        "Display All Missing Files. That window can list other tracks of yours too: select only rows with "
        "\"Librarian holding\" in their location, then press Delete."]
    assert r["undo_question"] == (
        "Undo this clearing? Copies still in the holding folder go back where they were, with their playlist places, "
        "plays, ratings, My Tags and history in Rekordbox, and each Rekordbox entry that moved onto your library copy "
        "goes back with its copy (your library copy gets its own entry back); copies that are no longer there stay "
        "as they are. Nothing is deleted.")
    after = _state(live)
    assert after["paths"] == {"20": str(b), "10": str(hold)}  # the entry he uses is on the library copy
    assert after["genre"]["20"] == before["genre"]["10"]       # with the library entry's Genre
    assert after["cue"] == [("20",)] and after["tag"] == [("20",)]
    assert after["history"] == [("h-10", "20"), ("h-20", "20")]
    assert after["house"] == [("20", 1)] and after["friday"] == [("20", 1)]
    assert after["stats"]["20"] == (9, 4)
    _idle(client)
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["rekordbox"] == ("Rekordbox was updated. The Rekordbox entry you use moved onto your library copy "
                                    "for 1 cleared copy; your library copy's spare entry went into the holding "
                                    "folder. Playlist places "
                                    "moved to your library copy: 1; plays and ratings merged: 1; My Tags moved: 1; "
                                    "history entries moved: 1.")
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"] == "Undone: 1 cleared copy back where it was; Rekordbox was put back too."
    assert u["notes"] == ["The Rekordbox entry you use went back with its copy; your library copy has its own entry "
                          "back."]
    assert a.exists() and not hold.exists() and _state(live) == before


def test_emptied_holding_folder_nothing_goes_back_onto_the_spare_entry(tmp_path, home, pair):
    lib, live, a, b = pair
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    r = _file(client, client.post("/api/newmusic/preview").json()["id"])
    after = _state(live)
    hold = ctx.settings.holding / r["run_id"] / SONG
    hold.unlink()  # he empties the holding folder (a made-up file in a test folder)
    _idle(client)
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"] == "Undone, but the cleared copy could not be put back (see below)."
    line = u["files"][0]
    assert line["where"] == "not found (it was in ~/Downloads)"
    assert ("In Rekordbox, the entry you use stays on your library copy (Ana Sol - Song.mp3) with its cues, "
            "playlist places, plays, rating, My Tags and history.") in line["why"]
    assert u["notes"] == [
        "Rekordbox now lists the spare entry of the copy you removed from the holding folder as missing. In Rekordbox, "
        "choose File > Display All Missing Files. That window can list other tracks of yours too: select only rows with "
        "\"Librarian holding\" in their location, then press Delete."]
    assert _state(live) == after  # nothing went back onto the spare entry
    assert not a.exists() and b.exists()


def test_the_spare_entry_advice_names_the_holding_folder_his_settings_name(tmp_path, home, pair):
    """A1: the name he looks for in Rekordbox is the folder's own, from the path the run used."""
    lib, live, a, b = pair
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    ctx.settings.holding = home / "Music" / "Cleared copies"
    _scan(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    r = _file(client, client.post("/api/newmusic/preview").json()["id"])
    assert r["notes"] == [
        "After you empty the holding folder, Rekordbox lists the spare entry as missing. In Rekordbox, choose File > "
        "Display All Missing Files. That window can list other tracks of yours too: select only rows with \"Cleared "
        "copies\" in their location, then press Delete."]
    (home / "Music" / "Cleared copies" / r["run_id"] / SONG).unlink()  # a made-up file in a test folder
    _idle(client)
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["notes"] == [
        "Rekordbox now lists the spare entry of the copy you removed from the holding folder as missing. In Rekordbox, "
        "choose File > Display All Missing Files. That window can list other tracks of yours too: select only rows with "
        "\"Cleared copies\" in their location, then press Delete."]


def test_a_pair_that_no_longer_matches_is_left_out_and_nothing_else_changes(tmp_path, home, pair):
    lib, live, a, b = pair
    other = mp3(home / "Downloads" / "lift copy.mp3", 200, artist="Zed Ono", title="Other")  # not in the Collection
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert p["clear_count"] == 2
    data = bytearray(b.read_bytes())  # his library copy's audio changes after the preview (same size)
    data[-10] ^= 0xFF
    b.write_bytes(bytes(data))
    before = _state(live)
    r = _file(client, p["id"])
    assert r["ok"] and r["cleared"] == 1 and a.exists() and not other.exists()
    assert {"name": SONG, "why": ("Its Rekordbox entry can no longer take your library copy (Ana Sol - Song.mp3): "
                                  "the two files do not hold the same audio, so it was not cleared. Scan again.")} \
        in r["left_alone"]
    assert _state(live) == before
    # and the preview says it too, without ticking it as something else
    _idle(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    row = _rows(client.get("/api/newmusic").json()["scan"])[SONG]
    assert row["clear_kind"] == C.PLAIN and not row["clear_all"] and "do not hold the same audio" in row["clear_warn"]


def test_a_cue_added_after_the_preview_leaves_the_copy_out_at_apply(tmp_path, home, pair):
    """L4 and L7: the preview showed nothing left behind (both entries carry hot cue A, so
    the whole-group tick ticked it); he then adds a hot cue in Rekordbox to the Downloads
    entry. Clearing it now would leave that cue on the spare entry (his library copy is not
    the same size, so its entry cannot take it), so at apply the copy is left out with a
    sentence, and nothing changes."""
    lib, live, a, b = pair
    mp3(b, 240.1, artist="Ana Sol", title="Song", genre="House")  # a few frames longer: not the same size
    assert a.stat().st_size != b.stat().st_size
    c = sqlite3.connect(live)
    _seed(c, "djmdCue", ID="cue-10", ContentID="10", InMsec=1000, OutMsec=-1, Kind=1, Comment="1.1Bars", UUID="u-q10")
    c.commit()
    c.close()
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    assert row["clear_kind"] == C.PLAIN and row["clear_all"] and not row["clear_warn"]
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert [(x["kind"], x["warn"]) for x in p["clears"]] == [(C.PLAIN, None)]
    c = sqlite3.connect(live)  # a Rekordbox session: hot cue C at 90 s on the Downloads entry only
    _seed(c, "djmdCue", ID="cue-20-new", ContentID="20", InMsec=90000, OutMsec=-1, Kind=3, Comment="",
          UUID="u-q20n")
    c.commit()
    c.close()
    before = _state(live)
    r = _file(client, p["id"])
    assert not r["ok"] and r.get("cleared", 0) == 0
    assert r["message"] == ("Nothing was cleared: none of the ticked copies can be cleared now. The reasons are under "
                            "Left alone.")
    assert {"name": SONG, "why": (
        "Since the preview, its Rekordbox entry has 1 cue that the copy that stays does not have. Cues do not "
        "move: it would stay with this entry in the holding folder, so this copy was not cleared. Build the "
        "preview again to see it.")} in r["left_alone"]
    assert a.exists() and _state(live) == before
    assert not list(ctx.settings.holding.glob("*/*"))


def test_a_clear_only_preview_and_its_confirm_say_what_happens_and_the_cues_left_once(tmp_path, home, pair):
    """U2's confirm describes this run: a preview with only copies to clear is not called a
    filing, the bar no longer asks for a preview once it is built, and the last question
    says once how many cues stay with spare entries (copies he ticked himself, L4)."""
    lib, live, a, b = pair
    mp3(b, 240.1, artist="Ana Sol", title="Song", genre="House")  # not the same size: its entry cannot take it
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    assert row["clear_kind"] == C.PLAIN and not row["clear_all"] and row["clear_warn"].startswith(C.cues_behind(1))
    client.post(f"/api/newmusic/rows/{row['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert p["count"] == 0 and [(x["lacking"], bool(x["warn"])) for x in p["clears"]] == [(1, True)]
    page = client.get("/newmusic.html").text
    for words in ('id="barHint"', "The preview is above: check it, then press the button under it.",
                  "previewFootnote(p)", "Each copy goes straight to the holding folder (never deleted). Clearing can "
                  "be undone.", "${cuesLeft(p)}", "with the spare ${n === 1 ? \"entry\" : \"entries\"} in the holding "
                  "folder: cues do not move.", '<tr class="sub"><td></td><td colspan="4">${notes}</td></tr>'):
        assert words in page, words
    body = page[page.index("async function applyPreview()"):page.index("// --- the result of a filing")]
    assert "Each original goes" in body and "Each copy goes" in body and "cuesLeft(p)" in body


def test_apply_leaves_out_a_copy_whose_cues_left_behind_rose_since_the_preview(files):
    """The same at unit level: a copy the preview showed leaving 1 cue behind (he ticked
    it himself) is left out when 2 would now stay behind; one that still leaves 1 goes
    ahead (fewer: see L4a below)."""
    a, b = files("dl.mp3"), files("lib.mp3", 900)
    mine = tf("20", a, cues=[HOT_A, (2, 60000, 0, "")], playlists=2)
    theirs = tf("10", b, cues=[(1, 1000, 0, "1.1Bars")])
    facts = Facts({a: [mine], b: [theirs]})
    from librarian.window.newmusic import clear_items

    items, left = clear_items([("r1", a, b)], facts, lambda p: None, expect={"r1": C.PLAIN},
                              lacking={"r1": 1}, at="apply")
    assert [(i.kind, i.lacking) for i in items] == [(C.PLAIN, 1)] and left == []
    items, left = clear_items([("r1", a, b)], facts, lambda p: None, expect={"r1": C.PLAIN},
                              lacking={"r1": 0}, at="apply")
    assert items == [] and left == [(a, "Since the preview, its Rekordbox entry has 1 cue that the copy that stays "
                                        "does not have. Cues do not move: it would stay with this entry in the "
                                        "holding folder, so this copy was not cleared. Build the preview again to "
                                        "see it.")]
    facts.entries[str(a)] = [tf("20", a, cues=[HOT_A, (2, 60000, 0, ""), (3, 90000, 0, "")], playlists=2)]
    items, left = clear_items([("r1", a, b)], facts, lambda p: None, expect={"r1": C.PLAIN},
                              lacking={"r1": 1}, at="apply")
    assert items == [] and left[0][1].startswith("Since the preview, its Rekordbox entry has 2 cues that")
    # at the preview the scan's view is not held (his own ticks decide which copy stays)
    items, left = clear_items([("r1", a, b)], facts, lambda p: None, expect={"r1": C.PLAIN},
                              lacking={"r1": 0}, at="preview")
    assert [(i.kind, i.lacking) for i in items] == [(C.PLAIN, 2)] and left == []


def _shown(kind, lacking=0, warn=None, *, spare=False, line=None):
    """What a preview line promised (newmusic.ClearItem's fields clear_items holds at apply)."""
    from types import SimpleNamespace

    return SimpleNamespace(kind=kind, lacking=lacking, warn=warn, spare=spare,
                           rekordbox=line if line is not None else C.LINE_PLAIN)


def test_l4a_apply_leaves_out_a_copy_when_anything_its_preview_line_promised_has_changed(files):
    """L4a: the branch, the number of cues that would stay behind (up or down) and the
    warning are what the preview line promised; any change leaves the copy out, with a
    sentence, and an unchanged line goes ahead."""
    from librarian.window.newmusic import clear_items

    a, b = files("dl.mp3"), files("lib.mp3", 900)
    mine = tf("20", a, cues=[HOT_A, (2, 60000, 0, ""), (3, 90000, 0, "")], playlists=2)
    facts = Facts({a: [mine], b: [tf("10", b, cues=[(1, 1000, 0, "1.1Bars"), (3, 90000, 0, "")])]})
    why_size = " (Its entry cannot take your library copy: the two files are not the same size.)"

    def run(shown, facts=facts, pairs=(("r1", a, b),)):
        return clear_items(list(pairs), facts, lambda p: None, promised={"r1": shown}, at="apply")

    # unchanged: 1 cue behind, the same warning
    items, left = run(_shown(C.PLAIN, 1, C.cues_behind(1) + why_size))
    assert [(i.kind, i.lacking) for i in items] == [(C.PLAIN, 1)] and left == []
    # fewer than the preview showed
    items, left = run(_shown(C.PLAIN, 2, C.cues_behind(2) + why_size))
    assert items == [] and left == [(a, "Since the preview, its Rekordbox entry has 1 cue that the copy that stays "
                                        "does not have, not 2 as the preview said, so this copy was not cleared. "
                                        "Build the preview again to see it.")]
    # none any more: the warning went away
    gone = Facts({a: [mine], b: [tf("10", b, cues=[(1, 1000, 0, "1.1Bars"), (2, 60000, 0, ""),
                                                   (3, 90000, 0, "")])]})
    items, left = run(_shown(C.PLAIN, 1, C.cues_behind(1) + why_size), facts=gone)
    assert items == [] and left == [(a, "Since the preview, no cue of its Rekordbox entry would stay behind any more, "
                                        "not 1 as the preview said, so this copy was not cleared. Build the preview "
                                        "again to see it.")]
    # the same count, another warning: his library copy is now the same size, its audio cannot be told
    b.write_bytes(b"x" * 1000)
    items, left = run(_shown(C.PLAIN, 1, C.cues_behind(1) + why_size))
    assert items == [] and left == [(a, "Since the preview, the reason its entry cannot take your library copy has "
                                        "changed (now: the audio of the two files could not be compared), so this "
                                        "copy was not cleared. Build the preview again to see it.")]


def test_l4a_a_take_whose_library_copy_entry_appeared_or_went_is_left_out(files):
    from librarian.window.newmusic import clear_items

    a, b = files("dl.mp3"), files("lib.mp3")
    mine = tf("20", a, cues=[HOT_A], playlists=2)
    same = lambda p: ident()  # noqa: E731
    take = lambda spare: _shown(C.TAKE, spare=spare, line="(the TAKE line)")  # noqa: E731
    items, left = clear_items([("r1", a, b)], Facts({a: [mine], b: [tf("10", b)]}), same,
                              promised={"r1": take(False)}, at="apply")
    assert items == [] and left == [(a, "Since the preview, your library copy has a Rekordbox entry of its own, so "
                                        "what happens to the entries is not what the preview said, and this copy was "
                                        "not cleared. Build the preview again to see it.")]
    items, left = clear_items([("r1", a, b)], Facts({a: [mine]}), same, promised={"r1": take(True)}, at="apply")
    assert items == [] and left == [(a, "Since the preview, your library copy's own Rekordbox entry has gone, so "
                                        "what happens to the entries is not what the preview said, and this copy was "
                                        "not cleared. Build the preview again to see it.")]
    items, left = clear_items([("r1", a, b)], Facts({a: [mine]}), same, promised={"r1": take(False)}, at="apply")
    assert [i.kind for i in items] == [C.TAKE] and left == []


def test_l4a_a_copy_whose_places_would_now_go_to_another_entry_is_left_out(files):
    """The preview said its places go to the entry of another copy, which takes the
    library copy; that copy is no longer in the run: they would go elsewhere now."""
    from librarian.window.newmusic import clear_items

    a1, a2, b = files("one.mp3"), files("two.mp3"), files("lib.mp3")
    facts = Facts({a1: [tf("31", a1, playlists=1)], a2: [tf("32", a2, cues=[HOT_A], playlists=3)],
                   b: [tf("10", b)]})
    preview, _ = clear_items([("r1", a1, b), ("r2", a2, b)], facts, lambda p: ident())
    shown = {i.row_id: i for i in preview}
    assert shown["r1"].kind == C.PLAIN and "They go to the entry of the other copy" in shown["r1"].rekordbox
    items, left = clear_items([("r1", a1, b)], facts, lambda p: ident(), promised={"r1": shown["r1"]}, at="apply")
    assert items == [] and left == [(a1, "Since the preview, the entry its playlist places, plays, rating, My Tags "
                                         "and history would go to has changed, so this copy was not cleared. Build "
                                         "the preview again to see it.")]
    items, left = clear_items([("r1", a1, b), ("r2", a2, b)], facts, lambda p: ident(), promised=shown, at="apply")
    assert sorted(i.row_id for i in items) == ["r1", "r2"] and left == []


def test_l4a_a_cue_he_removed_after_the_preview_leaves_the_copy_out_and_says_so(tmp_path, home, pair):
    """The review's stale-preview steps, the other way: the preview showed 1 cue staying
    behind (he ticked the copy himself); he then removes that cue in Rekordbox. At apply the
    copy is left out with a sentence, and the result never says "as the preview said"."""
    lib, live, a, b = pair
    mp3(b, 240.1, artist="Ana Sol", title="Song", genre="House")  # not the same size: its entry cannot take it
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    assert row["clear_kind"] == C.PLAIN and row["clear_warn"].startswith(C.cues_behind(1))
    client.post(f"/api/newmusic/rows/{row['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert [(x["lacking"], bool(x["warn"])) for x in p["clears"]] == [(1, True)]
    c = sqlite3.connect(live)  # a Rekordbox session: he deletes the hot cue of the Downloads entry
    c.execute("DELETE FROM djmdCue WHERE ID = 'cue-20'")
    c.commit()
    c.close()
    before = _state(live)
    r = _file(client, p["id"])
    assert not r["ok"] and r.get("cleared", 0) == 0
    assert {"name": SONG, "why": (
        "Since the preview, no cue of its Rekordbox entry would stay behind any more, not 1 as the preview said, so "
        "this copy was not cleared. Build the preview again to see it.")} in r["left_alone"]
    assert "as the preview said" not in " ".join(r.get("notes") or [])
    assert a.exists() and _state(live) == before


def test_l4a_the_result_says_as_the_preview_said_only_when_that_is_so(tmp_path, home, pair):
    from librarian.journal import load_journal
    from librarian.window.filing import describe_filing

    lib, live, a, b = pair
    mp3(b, 240.1, artist="Ana Sol", title="Song", genre="House")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    client.post(f"/api/newmusic/rows/{row['id']}/clear", json={"ticked": True})
    r = _file(client, client.post("/api/newmusic/preview").json()["id"])
    assert r["ok"] and "1 cue stayed with the spare entry in the holding folder, as the preview said: cues do not " \
                       "move." in r["notes"]
    j = load_journal(ctx.runs_dir() / r["run_id"])
    told = describe_filing(j, rekordbox=True, known={}, left=[], notices=[], holding=ctx.settings.holding,
                           left_cues=1, as_previewed=False)
    assert "1 cue stayed with the spare entry in the holding folder: cues do not move." in told["notes"]
    assert "as the preview said" not in " ".join(told["notes"])


def test_the_preview_leaves_out_a_take_that_no_longer_matches(tmp_path, home, pair):
    lib, live, a, b = pair
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    data = bytearray(a.read_bytes())
    data[-10] ^= 0xFF
    a.write_bytes(bytes(data))
    os.utime(a, ns=(a.stat().st_atime_ns, a.stat().st_mtime_ns + 2_000_000_000))
    p = client.post("/api/newmusic/preview").json()
    assert p["clear_count"] == 0 and p["problems"] == [
        f"{SONG}: Its Rekordbox entry can no longer take your library copy (Ana Sol - Song.mp3): the two files do "
        "not hold the same audio, so it was left out. Scan again."]


def test_the_undo_words_when_his_library_copy_has_gone_since(tmp_path, home, pair):
    """Writer reason library_copy_gone: the cleared copy and its edits stay; the words say
    where the entry he uses points and what to do (U2: from what the undo recorded)."""
    lib, live, a, b = pair
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    r = _file(client, client.post("/api/newmusic/preview").json()["id"])
    after = _state(live)
    away = tmp_path / "away.mp3"
    b.rename(away)  # his library copy is moved out of the library (a made-up file)
    _idle(client)
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    line = u["files"][0]
    assert u["tone"] == "warm" and line["where"] == "in the holding folder"
    assert line["why"].startswith("Your library copy (Ana Sol - Song.mp3) is no longer in your library, so this copy "
                                  "was not put back")
    assert line["todo"] == ("Rekordbox shows that track as missing until your library copy is back. Either put your "
                            "library copy back where it was (Rekordbox then plays the track from it, with everything on "
                            "its entry), or in Rekordbox use Relocate on that track and point it at this copy in the "
                            "holding folder.")
    assert _state(live) == after
    # the Runs page says the same, and never offers an Undo that cannot run (this run is undone)
    run = client.get("/api/window/runs").json()["runs"][0]
    assert run["status"] == "undone" and not run["undoable"] and run["undo_lines"][0]["todo"] == line["todo"]


def test_a_partial_undo_of_two_copies_sharing_one_library_copy_says_where_their_places_are(tmp_path, home, pair):
    """The second safety gate's must-fix 2 (L2's last paragraph with W13): two Downloads
    copies pair with one library copy. The entry he uses (20) takes the library copy; the
    other copy's entry (21, the same hot cue) is a plain clear whose playlist places, plays,
    rating, My Tag and history go to 20. Only the second copy is removed from the holding
    folder, then Undo: 20 goes back to the Downloads copy carrying them, so the words name
    that entry and where it is, never "your library copy"."""
    lib, live, a, b = pair
    a2 = a.with_name("Ana Sol - Song (1).mp3")
    shutil.copyfile(a, a2)
    add_track(live, "21", str(a2), plays=3, rating=5)
    c = sqlite3.connect(live)
    _seed(c, "djmdSongPlaylist", ID="e-fri-21", PlaylistID=PL_FRIDAY, ContentID="21", TrackNo=2, UUID="u-ef2")
    _seed(c, "djmdCue", ID="cue-21", ContentID="21", InMsec=1000, OutMsec=-1, Kind=1, Comment="1.1Bars", UUID="u-q2")
    _seed(c, "djmdSongMyTag", ID="mt-21", MyTagID="902", ContentID="21", UUID="u-m2")
    _seed(c, "djmdSongHistory", ID="h-21", HistoryID="802", ContentID="21", TrackNo=1, UUID="u-h3")
    c.commit()
    c.close()
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    rows = _rows(_scan(client))
    assert rows[SONG]["clear_kind"] == C.TAKE and rows[a2.name]["clear_kind"] == C.PLAIN
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    r = _file(client, client.post("/api/newmusic/preview").json()["id"])
    assert r["ok"] and r["cleared"] == 2
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-21'") == [("20",)]
    (ctx.settings.holding / r["run_id"] / a2.name).unlink()  # he removes only the second copy (a made-up file)
    _idle(client)
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert a.exists() and b.exists()
    # what is true: the entry he uses is back on the Downloads copy, with the second copy's things
    assert _q(live, "SELECT FolderPath FROM djmdContent WHERE ID = '20'") == [(str(a),)]
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-21'") == [("20",)]
    assert ("h-21", "20") in _q(live, "SELECT ID, ContentID FROM djmdSongHistory")
    where = ("stay with the Rekordbox entry of Ana Sol - Song.mp3, which went back with that copy to "
             "~/Downloads.")
    line = next(f for f in u["files"] if f["name"] == a2.name)
    assert line["where"] == "not found (it was in ~/Downloads)"
    assert line["why"].endswith(f"In Rekordbox, its playlist places, plays, rating, My Tags and history {where}"), line
    assert "your library copy" not in line["why"]
    run = client.get("/api/window/runs").json()["runs"][0]
    assert [x["why"] for x in run["undo_lines"] if x["name"] == a2.name] == [line["why"]]
    # the writer's own sentence (the command line prints it) says the same
    from librarian.journal import load_journal

    said = [n for n in load_journal(ctx.runs_dir() / r["run_id"]).undo_notes if "stay with" in n]
    assert len(said) == 1 and said[0].startswith(
        f"{a2.name} is not being put back, so its playlist places, plays, rating, My Tags and history stay with the "
        "Rekordbox entry of Ana Sol - Song.mp3, which is going back with that copy to "), said
    assert said[0].endswith("Downloads.") and "library copy" not in said[0]  # (its short form names his own home)


# --- the words after an undo, after a Rekordbox session (U2: true to what the undo did) ----------
def _cleared_then(tmp_path, home, pair, session):
    """Clear the pair (the entry he uses, 20, takes the library copy; the library copy's own
    entry, 10, goes into the holding folder as the spare), let ``session`` change things
    as he might, then undo. Returns the undo's view and the holding place."""
    lib, live, a, b = pair
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    _scan(client)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    r = _file(client, client.post("/api/newmusic/preview").json()["id"])
    hold = ctx.settings.holding / r["run_id"] / SONG
    assert r["ok"] and hold.exists()
    session(live, hold)
    _idle(client)
    return client.post("/api/window/undo", json={"run_id": r["run_id"]}).json(), hold


def _sql(live, *statements):
    c = sqlite3.connect(live)
    for s, params in statements:
        c.execute(s, params)
    c.commit()
    c.close()


def test_undo_words_when_the_spare_entry_was_deleted_since(tmp_path, home, pair):
    u, _hold = _cleared_then(tmp_path, home, pair,
                             lambda live, hold: _sql(live, ("DELETE FROM djmdContent WHERE ID = '10'", ())))
    assert "The Rekordbox entry you use went back with its copy." in u["notes"]
    assert not any("own entry back" in n for n in u["notes"])


def test_undo_words_when_the_entry_he_uses_was_deleted_since(tmp_path, home, pair):
    u, _hold = _cleared_then(tmp_path, home, pair,
                             lambda live, hold: _sql(live, ("DELETE FROM djmdContent WHERE ID = '20'", ())))
    assert u["message"].startswith("Undone: 1 cleared copy back where it was")
    assert not any("you use went back" in n for n in u["notes"])
    assert "Your library copy has its own entry back." in u["notes"]


def test_undo_words_when_the_entry_he_uses_was_pointed_at_another_file_since(tmp_path, home, pair):
    lib, _live, _a, _b = pair
    other = str(lib / "Amapiano" / "Zed Ono - Other.mp3")
    u, hold = _cleared_then(tmp_path, home, pair, lambda live, h: _sql(
        live, ("UPDATE djmdContent SET FolderPath = ? WHERE ID = '20'", (other,))))
    line = u["files"][0]
    assert line["where"] == "in the holding folder" and hold.exists()
    assert line["why"] == ("One of its Rekordbox tracks was pointed at another file since the run, so it stays as "
                           "Rekordbox uses it.")


def test_undo_words_when_the_spare_entry_was_pointed_at_another_file_since(tmp_path, home, pair):
    lib, _live, _a, _b = pair
    other = str(lib / "Amapiano" / "Zed Ono - Other.mp3")
    u, hold = _cleared_then(tmp_path, home, pair, lambda live, h: _sql(
        live, ("UPDATE djmdContent SET FolderPath = ? WHERE ID = '10'", (other,))))
    assert "In Rekordbox, the entry you use stays on your library copy (Ana Sol - Song.mp3)" in u["files"][0]["why"]


def test_undo_words_when_the_holding_folder_was_emptied_and_the_library_copy_is_gone_too(tmp_path, home, pair):
    lib, _live, _a, b = pair

    def session(live, hold):
        hold.unlink()  # he empties the holding folder, and his library copy goes too (made-up files)
        b.rename(tmp_path / "away.mp3")

    u, _hold = _cleared_then(tmp_path, home, pair, session)
    line = u["files"][0]
    assert line["where"] == "not found (it was in ~/Downloads)"
    assert "still there" not in line["todo"]
    assert line["todo"] == ("Your library copy (Ana Sol - Song.mp3) is no longer in your library either, so "
                            "Rekordbox shows the entry you use as missing: put your library copy back where it was, "
                            "or in Rekordbox use Relocate on that track.")


def test_a_preview_that_the_apply_found_stale_is_dropped_with_its_button(tmp_path, home, pair):
    """Window rulings, "A preview that an apply found stale is dropped": when an apply leaves a
    line out because it changed since the preview, the page shows the result and the old
    preview goes with its button; he builds a new one."""
    lib, live, a, b = pair
    mp3(b, 240.1, artist="Ana Sol", title="Song", genre="House")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    client.post(f"/api/newmusic/rows/{row['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    c = sqlite3.connect(live)  # a Rekordbox session after the preview: he deletes that cue
    c.execute("DELETE FROM djmdCue WHERE ID = 'cue-20'")
    c.commit()
    c.close()
    r = _file(client, p["id"])
    assert not r["ok"] and r["stale"] == 1 and "run_id" not in r
    page = client.get("/api/newmusic").json()
    assert page["result"] == r and page["preview"] is None  # the result, and no old preview or button
    again = client.post("/api/newmusic/apply", json={"preview_id": p["id"]})
    assert again.status_code == 409 and "Build the preview again" in again.json()["detail"]
    p2 = client.post("/api/newmusic/preview").json()  # he builds a new one: it shows the line as it is now
    assert p2["id"] != p["id"] and [x["lacking"] for x in p2["clears"]] == [0]
    assert client.get("/api/newmusic").json()["preview"]["id"] == p2["id"]
    # The page draws what the server says: no preview, no button (it never keeps one of its own).
    html = client.get("/newmusic.html").text
    load = html[html.index("async function load()"):]
    assert "if (page.preview) showPreview(page.preview, false);\n  else { shownPreview = null; clearPreview(); }" in load


def test_a_refusal_that_is_not_about_the_lines_keeps_the_preview(tmp_path, home, pair):
    """Rekordbox open at apply: nothing on the preview changed, so it stays for "Check again"."""
    lib, live, a, b = pair
    mp3(b, 240.1, artist="Ana Sol", title="Song", genre="House")
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    row = _rows(_scan(client))[SONG]
    client.post(f"/api/newmusic/rows/{row['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    ctx.probes = fake_probes(processes=["rekordbox"])
    r = _file(client, p["id"])
    assert not r["ok"] and not r.get("stale") and "Rekordbox must be closed" in r["message"]
    assert client.get("/api/newmusic").json()["preview"]["id"] == p["id"]
