"""Clearing copies he already has from Downloads (window ruling N8), on the New music
page: a tick per row and one for the whole group, un-ticked by default; a ticked copy
moves into the holding folder through the engine (never deleted); its Rekordbox entry
follows it and gives its playlist places, plays, rating, My Tags and history to the entry
of his library copy (writer edits 6 to 9, ruling L1); a copy whose entry has a cue the
library copy's entry lacks is left out of the whole-group tick (L4); undo puts all of it
back. Made-up files and a test database. (L2, the entry he uses taking his library copy,
is in test_window_follow_clear.py.)"""

from __future__ import annotations

from pathlib import Path

from rb_testdb import _remove_scratch_folders, add_entry, add_side_rows, add_track, sql  # noqa: F401
from test_window_newmusic import PL_AMA, PL_HOUSE, _rows, _scan, home, lib, live, mp3  # noqa: F401  (fixtures)
from test_window_routes import _client, _wait

from librarian import rb_db
from librarian.window.clearing import LINE_PLAIN, cues_behind
from librarian.window.newmusic import CLEAR_BLOCK, HAVE
from librarian.window.routes import PLUG_IN


def _q(live: Path, statement: str, params=()) -> list:
    with rb_db.snapshot(live) as snap:
        return [tuple(r) for r in snap.query(statement, params)]


def _entries(live: Path, pid: str) -> list:
    return _q(live, "SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = ? ORDER BY TrackNo", (pid,))


def _setup(tmp_path, home, lib, live, **kw):
    """Three copies he already has in Downloads: "nd copy" (Rekordbox entry 3 with a hot
    cue, a My Tag and a history entry, in House after his library copy 1 and in Amapiano;
    not the same size as his library copy), "lift copy" (not in the Collection) and
    "sunday copy" (entry 4, while his library copy is not in the Collection and is not the
    same size)."""
    dl = home / "Downloads"
    nd = mp3(dl / "nd copy.mp3", 240.5, artist="Kaya Bloom", title="Night Drive")
    lift = mp3(dl / "lift copy.mp3", 260, artist="Tumi Vale", title="Lift")
    sunday = mp3(dl / "sunday copy.mp3", 300.5, artist="Tumi Vale", title="Sunday")
    if live is not None:
        add_track(live, "3", str(nd), plays=2, rating=5)
        add_entry(live, PL_HOUSE, "3", 2)
        add_entry(live, PL_AMA, "3", 1)
        add_side_rows(live, "3")
        add_track(live, "4", str(sunday))
    client, ctx = _client(tmp_path, library=lib, live=live, home=home, **kw)
    rows = _rows(_scan(client))
    return client, ctx, rows, (nd, lift, sunday)


def _file(client, preview_id) -> dict:
    resp = client.post("/api/newmusic/apply", json={"preview_id": preview_id})
    assert resp.status_code == 200, resp.text
    jid, j = resp.json()["id"], None
    for _ in range(10):  # a run takes a few seconds: wait longer than a scan
        try:
            j = _wait(client, jid)
            break
        except AssertionError:
            continue
    assert j is not None and j["state"] == "done", j
    return j["result"]


def _idle(client) -> None:
    cur = client.get("/api/jobs/current").json()["job"]
    if cur:
        _wait(client, cur["id"])


def test_clear_ticks_one_per_row_and_one_for_the_group_unticked_by_default(tmp_path, home, lib, live):
    client, ctx, rows, _files = _setup(tmp_path, home, lib, live)
    nd, lift, sunday = rows["nd copy.mp3"], rows["lift copy.mp3"], rows["sunday copy.mp3"]
    assert {nd["group"], lift["group"], sunday["group"]} == {HAVE}
    assert not any(r["clear"] for r in (nd, lift, sunday))  # un-ticked by default
    assert nd["clearable"] and lift["clearable"] and not sunday["clearable"]
    block = CLEAR_BLOCK + " (Its entry cannot move onto your library copy: the two files are not the same size.)"
    assert sunday["clear_block"] == block  # the Collection rule, with why L2 does not apply
    r = client.post(f"/api/newmusic/rows/{sunday['id']}/clear", json={"ticked": True})
    assert r.status_code == 409 and r.json()["detail"] == block
    # L4: nd copy's entry has a hot cue his library copy's entry lacks, and they are not the same size
    assert nd["clear_warn"] == cues_behind(1) + " (Its entry cannot take your library copy: the two files are not the same size.)"
    assert nd["clear_warn"].startswith("This copy's Rekordbox entry has 1 cue that the copy that stays does not have. "
                                       "Cues do not move: they would stay with this entry in the holding folder.")
    assert not nd["clear_all"] and lift["clear_all"] and nd["clear_line"] == LINE_PLAIN
    r = client.post("/api/newmusic/clear-all", json={"ticked": True}).json()
    assert r["changed"] == [lift["id"]] and r["counts"]["clear"] == 1 and r["counts"]["clear_held"] == 1
    r = client.post(f"/api/newmusic/rows/{nd['id']}/clear", json={"ticked": True}).json()  # he may tick it himself
    assert r["row"]["clear"] is True and r["counts"]["clear"] == 2
    r = client.post(f"/api/newmusic/rows/{lift['id']}/clear", json={"ticked": False}).json()
    assert r["row"]["clear"] is False and r["counts"]["clear"] == 1
    assert client.post("/api/newmusic/clear-all", json={"ticked": False}).json()["counts"]["clear"] == 0
    r = client.post(f"/api/newmusic/rows/{rows['Rio Lane - Harbour.mp3']['id']}/clear", json={"ticked": True})
    assert r.status_code == 409


def test_clearing_and_filing_in_one_run_then_undo_with_rekordbox(tmp_path, home, lib, live):
    client, ctx, rows, (nd, lift, sunday) = _setup(tmp_path, home, lib, live)
    side = {t: _q(live, f'SELECT * FROM "{t}"') for t in rb_db.NEVER_CHANGED}
    house, ama = _entries(live, PL_HOUSE), _entries(live, PL_AMA)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    client.post(f"/api/newmusic/rows/{rows['nd copy.mp3']['id']}/clear", json={"ticked": True})  # L4: by hand
    p = client.post("/api/newmusic/preview").json()
    assert p["count"] == 1 and p["clear_count"] == 2 and p["apply"]["enabled"]  # Harbour is filed as well
    assert p["message"] == ("1 track would be filed; 2 copies you already have would be cleared from your Downloads "
                            "into the holding folder (never deleted).")
    lines = {c["src_name"]: c["rekordbox"] for c in p["clears"]}
    assert lines["nd copy.mp3"] == ("Its entry follows it into the holding folder; its playlist places, plays, "
                                    "rating, My Tags and history move to your library copy.")
    assert [c["warn"] for c in p["clears"] if c["src_name"] == "nd copy.mp3"] == [rows["nd copy.mp3"]["clear_warn"]]
    assert lines["lift copy.mp3"] == "Not in your Collection: only the file moves."
    r = _file(client, p["id"])
    run_id = r["run_id"]
    hold = ctx.settings.holding / run_id
    assert r["ok"] and r["filed"] == 1 and r["cleared"] == 2
    assert r["headline"] == ("Filed 1 track: 1 into House. Cleared 2 copies you already have into the holding "
                             "folder (never deleted).")
    assert r["rekordbox"].endswith("the entry of 1 cleared copy followed it into the holding folder; playlist "
                                   "places moved to your library copies: 2 (1 of them was already there, so the "
                                   "extra entry was taken out); plays and ratings merged: 1; My Tags moved: 1; "
                                   "history entries moved: 1.")
    assert r["notes"] == ["1 cue stayed with the spare entry in the holding folder, as the preview said: cues do "
                          "not move.",
                          "After you empty the holding folder, Rekordbox lists the spare entry as missing. In "
                          "Rekordbox, choose File > Display All Missing Files. That window can list other tracks "
                          "of yours too: select only rows with \"Librarian holding\" in their location, then "
                          "press Delete."]
    assert not nd.exists() and not lift.exists() and (hold / nd.name).exists() and (hold / lift.name).exists()
    assert sunday.exists()  # not ticked: left alone
    assert any(x["name"] == "sunday copy.mp3" and CLEAR_BLOCK in x["why"] for x in r["left_alone"])
    # Rekordbox: entry 3 followed its file; its places went to entry 1 (House already held it)
    assert _q(live, "SELECT FolderPath FROM djmdContent WHERE ID = '3'") == [(str(hold / nd.name),)]
    assert _entries(live, PL_HOUSE) == [("1", 1)] and _entries(live, PL_AMA) == [("1", 1)]
    assert _q(live, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '1'") == [(6, 5)]
    # L1: its My Tag and history entry went to his library copy's entry; its cue stayed with it (L4)
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-3'") == [("1",)]
    assert _q(live, "SELECT ContentID FROM djmdSongHistory WHERE ID = 'h-3'") == [("1",)]
    assert _q(live, 'SELECT * FROM "djmdCue"') == side["djmdCue"]
    _idle(client)
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["run_id"] == run_id
    assert "cleared 2 copies you already have into the holding folder (never deleted)" in runs[0]["what"]
    assert runs[0]["rekordbox"] == ("Rekordbox was updated. Playlist places moved to your library copies: 2; plays "
                                    "and ratings merged: 1; My Tags moved: 1; history entries moved: 1.")
    u = client.post("/api/window/undo", json={"run_id": run_id})
    assert u.status_code == 200, u.text
    assert u.json()["message"] == ("Undone: 1 filed track taken back out of your library (its original is back where "
                                   "it was) and 2 cleared copies back where they were; Rekordbox was put back too.")
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["rekordbox"] == "Rekordbox was put back too."
    assert nd.exists() and lift.exists() and not (hold / nd.name).exists()
    assert _q(live, "SELECT FolderPath FROM djmdContent WHERE ID = '3'") == [(str(nd),)]
    assert _entries(live, PL_HOUSE) == house and _entries(live, PL_AMA) == ama
    assert _q(live, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '1'") == [(4, 3)]
    assert _q(live, "SELECT ContentID FROM djmdSongMyTag WHERE ID = 'mt-3'") == [("3",)]
    assert _q(live, "SELECT ContentID FROM djmdSongHistory WHERE ID = 'h-3'") == [("3",)]
    assert _q(live, 'SELECT * FROM "djmdCue"') == side["djmdCue"]
    _idle(client)
    runs = client.get("/api/window/runs").json()["runs"]
    assert "cleared 2 copies you already have into the holding folder" in runs[0]["what"]
    assert "2 cleared copies back where they were" in runs[0]["status_words"]


def test_clearing_only_with_no_rekordbox_library(tmp_path, home, lib):
    client, ctx, rows, (nd, lift, sunday) = _setup(tmp_path, home, lib, None)
    assert rows["sunday copy.mp3"]["clearable"]  # no Collection to keep it
    client.post(f"/api/newmusic/rows/{rows['lift copy.mp3']['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert p["clear_count"] == 1 and p["clears"][0]["rekordbox"] == "No Rekordbox library on this Mac: only the file moves."
    r = _file(client, p["id"])
    assert r["ok"] and r["cleared"] == 1 and not lift.exists()
    assert (ctx.settings.holding / r["run_id"] / lift.name).exists()
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"] == "Undone: 1 cleared copy back where it was." and lift.exists()


def test_the_collection_rule_is_checked_again_when_clearing(tmp_path, home, lib, live):
    client, ctx, rows, (nd, lift, sunday) = _setup(tmp_path, home, lib, live)
    client.post(f"/api/newmusic/rows/{rows['Rio Lane - Harbour.mp3']['id']}/tick", json={"ticked": False})
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    client.post(f"/api/newmusic/rows/{rows['nd copy.mp3']['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    sql(live, "DELETE FROM djmdContent WHERE ID = '1'")  # a Rekordbox session drops his library copy
    r = _file(client, p["id"])
    assert r["ok"] and r["cleared"] == 1 and nd.exists() and not lift.exists()
    assert {"name": "nd copy.mp3", "why": ("Rekordbox knows this copy and not your library copy, so it was not "
                                           "cleared. Add your library copy to Rekordbox first.")} in r["left_alone"]


def test_clearing_is_refused_with_the_library_away(tmp_path, home, lib, live):
    client, ctx, rows, _files = _setup(tmp_path, home, lib, live)
    hidden = lib.with_name("Library-away")
    lib.rename(hidden)
    try:
        r = client.post("/api/newmusic/clear-all", json={"ticked": True})
        assert r.status_code == 409 and r.json()["detail"] == PLUG_IN
    finally:
        hidden.rename(lib)


def test_the_page_offers_the_clear_ticks(tmp_path, home, lib, live):
    client, _ctx = _client(tmp_path, library=lib, live=live, home=home)
    page = client.get("/newmusic.html").text
    for words in ('id="clearAll"', "data-clear", "/api/newmusic/clear-all", "/api/newmusic/rows/${encodeURIComponent(id)}/clear",
                  "Clear from your Downloads", "never deleted", "applyWords(p)"):
        assert words in page, words


def test_check_again_counts_the_copies_to_clear(tmp_path, home, lib, live):
    """A clear-only preview has count 0: Check again must still enable Apply once the guard
    passes (the button is enabled from the same total the preview's Apply uses)."""
    client, _ctx = _client(tmp_path, library=lib, live=live, home=home)
    page = client.get("/newmusic.html").text
    body = page[page.index("async function checkAgain()"):page.index("async function applyPreview()")]
    assert "p.apply.enabled = p.count + (p.clear_count || 0) > 0 && g.ok;" in body


def test_one_sentence_for_the_holding_folder_when_filing_and_clearing(tmp_path):
    from types import SimpleNamespace as NS

    from librarian.journal import DONE
    from librarian.model import COPY_IN, HOLD
    from librarian.window.filing import describe_filing

    hold = tmp_path / "holding"
    e = lambda kind, original=None: NS(action=NS(kind=kind, src=tmp_path / "a.mp3", dest=tmp_path / "House" / "a.mp3"),  # noqa: E731
                                       status=DONE, copy={"original": original} if original else None)
    j = NS(run_id="20261218-080000-abcdef", rekordbox_db=None, actions=[e(COPY_IN, "held"), e(HOLD), e(HOLD)])
    r = describe_filing(j, rekordbox=False, known={}, left=[], notices=[], holding=hold)
    assert r["originals"] == [f"The original and the cleared copies are in the holding folder ({hold / j.run_id}). "
                              "Empty it yourself in Finder when you are happy with the library copies; the space is "
                              "freed then."]


def test_the_words_that_set_two_names_apart_are_quoted_one_by_one(monkeypatch):
    from types import SimpleNamespace as NS

    from librarian.window import newmusic as NM

    ia, ib = NS(title="Paper Planes", path=Path("A.mp3")), NS(title="Paper Planes", path=Path("B.mp3"))
    sigs = {id(ia): NS(words=["paper", "planes", "clean"], numbers=[]),
            id(ib): NS(words=["paper", "planes", "dirty"], numbers=[])}
    monkeypatch.setattr(NM, "_rule_facts", lambda info: NS(sig=sigs[id(info)]))
    assert NM._differing_words(ia, ib) == '"clean" and "dirty"'
