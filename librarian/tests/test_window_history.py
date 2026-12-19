"""The History page's numbers (H1 to H7), on made-up play facts only."""

from __future__ import annotations

from pathlib import Path

import pytest

from librarian.window import history as H
from librarian.window.playfacts import HistoryList, PlayEntry, PlayFacts

LIB = Path("/Volumes/SSD/Library")


def entry(i, *, title=None, artist="a1", genre="House", tempo=124.0, key="Fm", length=200, plays=0, cues=0,
          path=None, got="2026-07-01"):
    return PlayEntry(id=str(i), path=path or f"{LIB}/{genre or 'x'}/{i}.mp3", title=title or f"Song {i}",
                     artist=f"Artist {artist}", artist_id=artist, genre=genre, tempo=tempo, key=key,
                     length=length, plays=plays, cues=cues, file_date=got)


def facts(entries, lists) -> PlayFacts:
    """``lists``: [(id, date, number, [entry ids])]; history counts follow the lists."""
    pf = PlayFacts(entries={e.id: e for e in entries})
    for hid, date, number, items in lists:
        pf.lists.append(HistoryList(id=hid, name=f"HISTORY {date}" + (f" ({number})" if number else ""),
                                    date=date, number=number, items=list(items)))
        for i in items:
            pf.entries[i].history += 1
    pf.lists.sort(key=lambda h: (h.date, h.number))
    return pf.locate(LIB, [Path("/Users/x/Downloads")])


# --- H1, H2 ------------------------------------------------------------------------------------
def test_sessions_are_lists_with_entries_in_order_and_empty_lists_said_once():
    pf = facts([entry(1)], [("a", "2026-12-03", 10, ["1"]), ("b", "2026-12-03", 2, ["1"]),
                            ("c", "2025-07-31", 0, []), ("d", "2026-12-17", 0, ["1"]), ("e", "2025-03-21", 0, [])])
    assert [h.id for h in H.sessions(pf)] == ["b", "a", "d"]  # (2) before (10): numbers, not text
    assert H.empty_lists(pf) == 2
    assert "2 empty history lists" in H.empty_note(2) and "not counted as sessions" in H.empty_note(2)
    assert "1 empty history list." in H.empty_note(1) and "it is not counted as a session" in H.empty_note(1)
    assert H.empty_note(0) is None


def test_windows_are_counted_in_sessions():
    pf = facts([entry(1)], [(str(n), f"2026-12-{n:02d}", 0, ["1"]) for n in range(1, 13)])
    s = H.sessions(pf)
    assert len(H.window(s, "10")) == 10 and H.window(s, "10")[0].id == "3"
    assert len(H.window(s, "30")) == 12 and len(H.window(s, "all")) == 12
    with pytest.raises(KeyError):
        H.window(s, "7")
    assert H.window_label("30", 12) == "Last 30 sessions (you have 12)"
    assert H.window_label("10", 12) == "Last 10 sessions" and H.window_label("all", 1) == "Everything (1 session)"
    assert "since June 2026 only" in H.NOTE and "not the night you played it" in H.NOTE


# --- H3 ----------------------------------------------------------------------------------------
def test_most_played_counts_a_recording_once_and_sorts_by_window_then_counter():
    twin = entry(2, title="Song 1", path="/Users/x/Downloads/1.mp3", cues=1, plays=1)
    es = [entry(1, plays=2), twin, entry(3, plays=9), entry(4, plays=1, genre=None, tempo=None, key=None)]
    pf = facts(es, [("a", "2026-12-01", 0, ["1", "3"]), ("b", "2026-12-02", 0, ["2", "4", "1"])])
    rows = H.most_played(pf, H.sessions(pf))
    assert [r["id"] for r in rows] == ["2", "3", "4"]  # 1 and 2 are one recording, shown through 2 (cues)
    top = rows[0]
    assert (top["plays"], top["sessions"], top["counter"], top["copies"]) == (3, 2, 3, 2)
    assert (rows[1]["plays"], rows[1]["counter"]) == (1, 9)  # one play each: the counter decides
    assert rows[2]["genre"] is None and rows[2]["tempo"] is None
    # the window changes the plays, not the counter
    one = H.most_played(pf, H.sessions(pf)[-1:])
    assert one[0]["plays"] == 2 and one[0]["counter"] == 3


# --- H4 ----------------------------------------------------------------------------------------
def _thirty(extra=()):
    es = [entry(i) for i in range(1, 9)]
    lists = []
    for n in range(30):  # 20 before (0..19), then the last 10 (20..29)
        items = ["8"]  # played everywhere: never a riser or a faller
        if n >= 20 and n in (21, 25, 28):
            items.append("1")  # 3 recent sessions, never before: a riser
        if n in (3, 9) or n in (22, 27):
            items.append("2")  # 2 before, 2 recent: twice as often per session, a riser
        if n in (1, 2, 3, 4) or n in (22, 27):
            items.append("3")  # 4 before, 2 recent: not twice as often
        if n == 25:
            items.append("4")  # only one recent session: not a riser
        if n in (5, 6, 7):
            items.append("5")  # 3 before, none recent: a faller
        if n in (5, 6):
            items.append("6")  # 2 before only: not a faller
        if n in (5, 6, 7) or n == 29:
            items.append("7")  # played again recently: not a faller
        lists.append((f"s{n:02d}", f"2026-12-{(n // 2) + 1:02d}", n % 2, items))
    return facts(es, lists)


def test_risers_and_fallers():
    pf = _thirty()
    t = H.trends(pf, H.sessions(pf))
    assert [r["id"] for r in t["risers"]] == ["1", "2"]
    assert (t["risers"][0]["recent_sessions"], t["risers"][0]["before_plays"]) == (3, 0)
    assert [r["id"] for r in t["fallers"]] == ["5"]
    assert t["needed"] == 0 and t["message"] is None


def test_risers_and_fallers_say_how_many_sessions_are_needed():
    pf = facts([entry(1)], [(str(n), f"2026-12-{n:02d}", 0, ["1"]) for n in range(1, 28)])
    t = H.trends(pf, H.sessions(pf))
    assert t["risers"] == [] and t["fallers"] == [] and t["needed"] == 3
    assert "You have 27 sessions so far, so 3 more are needed." in t["message"]
    pf = facts([entry(1)], [(str(n), f"2026-12-{n:02d}", 0, ["1"]) for n in range(1, 30)])
    assert "so 1 more is needed." in H.trends(pf, H.sessions(pf))["message"]


def test_at_most_fifteen_of_each():
    es = [entry(i) for i in range(1, 41)]
    lists = []
    for n in range(30):
        items = [str(i) for i in range(1, 21)] if n >= 20 else [str(i) for i in range(21, 41)]
        lists.append((f"s{n:02d}", f"2026-12-{n + 1:02d}", 0, items))
    pf = facts(es, lists)
    t = H.trends(pf, H.sessions(pf))
    assert len(t["risers"]) == 15 and len(t["fallers"]) == 15


# --- H5 ----------------------------------------------------------------------------------------
def test_sessions_newest_first_with_tempo_range_and_top_genres():
    es = [entry(1, tempo=120.0, genre="House"), entry(2, tempo=128.5, genre="Techno"),
          entry(3, tempo=None, genre="House"), entry(4, tempo=100.0, genre="Afro"), entry(5, genre=None),
          entry(6, genre="Disco")]
    pf = facts(es, [("old", "2026-12-01", 0, ["1"]), ("new", "2026-12-02", 0, ["1", "2", "3", "4", "5", "6", "2"])])
    rows = H.session_rows(pf, H.sessions(pf))
    assert [r["id"] for r in rows] == ["new", "old"]
    new = rows[0]
    assert new["tracks"] == 7 and (new["tempo_low"], new["tempo_high"]) == (100.0, 128.5)
    assert new["genres"] == ["House", "Techno", "Afro"]  # 2, 2, then 1 each by name
    d = H.session_detail(pf, "new")
    assert [t["n"] for t in d["tracks"]] == [1, 2, 3, 4, 5, 6, 7]
    assert d["tracks"][1]["tempo"] == 128.5 and d["tracks"][1]["key"] == "Fm" and d["date"] == "2026-12-02"
    assert H.session_detail(pf, "nope") is None


# --- H6 ----------------------------------------------------------------------------------------
def test_the_mix_genres_top_twelve_then_other_and_tempo_bands_of_five():
    es = [entry(i, genre=f"G{i:02d}", tempo=120.0 + i) for i in range(1, 15)]
    es += [entry(20, genre=None, tempo=None), entry(21, genre="G01", tempo=134.9)]
    items = [str(i) for i in range(1, 15)] + ["1", "1", "20", "21"]
    pf = facts(es, [("a", "2026-12-01", 0, items)])
    m = H.mix(pf, H.sessions(pf))
    assert m["total"] == 18
    names = [g["name"] for g in m["genres"]]
    assert names[0] == "G01" and m["genres"][0]["plays"] == 4 and m["genres"][0]["share"] == 22.2
    assert len(names) == 14 and names[-2:] == ["Other", "No genre"]
    assert m["genres"][-2]["plays"] == 2 and m["genres"][-2]["genres"] == 2
    bands = {t["name"]: t["plays"] for t in m["tempos"]}
    assert bands == {"120–124": 6, "125–129": 5, "130–134": 6, "No tempo": 1}


def test_the_mix_shows_an_empty_band_between_two_bands():
    pf = facts([entry(1, tempo=90.0), entry(2, tempo=101.0)], [("a", "2026-12-01", 0, ["1", "2"])])
    assert [(t["name"], t["plays"]) for t in H.mix(pf, H.sessions(pf))["tempos"]] == \
        [("90–94", 1), ("95–99", 0), ("100–104", 1)]


# --- H7 ----------------------------------------------------------------------------------------
def test_not_played_yet():
    es = [
        entry(1, genre="House", got="2026-08-01"),
        entry(2, genre="House", got="2026-11-01"),
        entry(3, genre="Techno", got="2026-06-21"),           # on the day: listed
        entry(4, genre="Techno", got="2026-06-20"),           # before: left out
        entry(5, genre="House", got="2026-09-01", plays=1),   # a counter: left out
        entry(6, genre="House", got="2026-09-01"),            # in history: left out
        entry(7, genre="House", got="2026-09-01", path="/Users/x/Downloads/7.mp3"),  # not in the library
        entry(8, genre=None, got="2026-10-01"),
        entry(9, title="Song 2", genre="House", got="2026-11-01", path="/Users/x/Downloads/9.mp3", plays=1),
    ]
    es[0].file_date, es[0].added = None, "2026-08-01"  # no file date: the date added
    pf = facts(es, [("a", "2026-12-01", 0, ["6"])])
    d = H.not_played(pf)
    assert d["count"] == 3 and "older music is left out" in d["note"]
    assert [(g["genre"], [t["id"] for t in g["tracks"]]) for g in d["groups"]] == \
        [("House", ["1"]), ("Techno", ["3"]), ("No genre", ["8"])]
    # 2 is folded with 9 (same title, artist and length), whose counter says it was played
    assert d["groups"][0]["newest"] == "2026-08-01"


def test_not_played_newest_first_and_capped_per_group():
    es = [entry(i, got=f"2026-07-{i:02d}") for i in range(1, 6)]
    pf = facts(es, [])
    g = H.not_played(pf, per_group=3)["groups"][0]
    assert [t["id"] for t in g["tracks"]] == ["5", "4", "3"] and g["more"] == 2 and g["count"] == 5


def test_not_played_yet_lists_a_recording_through_its_kept_copy_never_a_set_aside_one():
    lib = "/Volumes/SSD/Music/Library"
    aside = entry(50, title="Pair Song", cues=1, got="2026-08-01")
    kept = entry(90, title="Pair Song", cues=1, got="2026-08-01")
    lone = entry(66, title="Only Aside", got="2026-08-01")
    aside.path, kept.path, lone.path = (f"{lib}/_quarantine/Pair Song.mp3", f"{lib}/House/Pair Song.mp3",
                                        f"{lib}/_quarantine/Only Aside.mp3")
    pf = PlayFacts(entries={e.id: e for e in (aside, kept, lone)}).locate(Path(lib))
    got = H.not_played(pf)
    assert got["count"] == 1 and [t["id"] for g in got["groups"] for t in g["tracks"]] == ["90"]


def test_not_played_yet_lists_a_recording_when_any_of_its_entries_is_in_the_library():
    """P2b: shown through its Downloads entry (more cues), it is still in his library through
    its other entry; a recording any of whose entries has a play is never listed."""
    dl = "/Users/x/Downloads"
    lib_copy = entry(1, title="Twin", got="2026-08-01")
    dl_copy = entry(2, title="Twin", cues=2, path=f"{dl}/Twin.mp3", got="2026-08-01")
    played_lib = entry(3, title="Heard", got="2026-08-01")
    played_dl = entry(4, title="Heard", cues=1, path=f"{dl}/Heard.mp3", plays=1, got="2026-08-01")
    only_dl = entry(5, title="Away", path=f"{dl}/Away.mp3", got="2026-08-01")
    pf = facts([lib_copy, dl_copy, played_lib, played_dl, only_dl], [])
    assert pf.folded().recording("1").entry.id == "2"
    got = H.not_played(pf)
    assert got["count"] == 1 and [t["id"] for g in got["groups"] for t in g["tracks"]] == ["2"]


def test_a_recordings_genre_is_his_filing_in_every_view():
    """P2c: shown through its Downloads entry (more cues, Genre "Afro"), the recording's genre is
    its library entry's ("House"): in the mix, the sessions' top genres and every row."""
    dl = "/Users/x/Downloads"
    lib_copy = entry(1, title="Twin", genre="House", got="2026-08-01")
    dl_copy = entry(2, title="Twin", genre="Afro", cues=2, path=f"{dl}/Twin.mp3", got="2026-08-01")
    fresh_lib = entry(3, title="New", genre="Gqom", got="2026-08-01")
    fresh_dl = entry(4, title="New", genre=None, cues=1, path=f"{dl}/New.mp3", got="2026-08-01")
    pf = facts([lib_copy, dl_copy, fresh_lib, fresh_dl], [("a", "2026-12-01", 0, ["2", "1"])])
    s = H.sessions(pf)
    assert pf.folded().recording("1").entry.id == "2"
    assert [(g["name"], g["plays"]) for g in H.mix(pf, s)["genres"]] == [("House", 2)]
    assert H.session_rows(pf, s)[0]["genres"] == ["House"]
    assert [r["genre"] for r in H.most_played(pf, s)] == ["House"]
    assert [r["genre"] for r in H.session_detail(pf, "a")["tracks"]] == ["House", "House"]
    np = H.not_played(pf)
    assert [(g["genre"], [t["genre"] for t in g["tracks"]]) for g in np["groups"]] == [("Gqom", ["Gqom"])]
