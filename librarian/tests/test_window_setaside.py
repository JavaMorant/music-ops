"""Setting duplicates aside through the window's routes (rulings D4, D5, G5, G7, G10,
G11, G12): a whole run and its undo with Rekordbox's guard passing, with it refusing,
with no Rekordbox library, the Collection rule at apply time, and the library away.
Made-up files and a Rekordbox test database only."""

from __future__ import annotations

import os
from pathlib import Path

from rb_testdb import _remove_scratch_folders, fake_probes, sql  # noqa: F401  (autouse fixture)
from test_window_duplicates import ND, _by_name, _scan, home, lib, live  # noqa: F401  (fixtures)
from test_window_newmusic import PL_HIPHOP, PL_HOUSE
from test_window_routes import _client, _wait

from librarian import rb_db
from librarian.window import setaside
from librarian.window.routes import PLUG_IN


def _wait_long(client, job_id):
    for _ in range(10):
        try:
            return _wait(client, job_id)
        except AssertionError:
            continue
    raise AssertionError("the job did not end")


def _q(live: Path, statement: str, params=()) -> list:
    with rb_db.snapshot(live) as snap:
        return [tuple(r) for r in snap.query(statement, params)]


def _entries(live: Path, pid: str) -> list:
    return _q(live, "SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = ? ORDER BY TrackNo", (pid,))


def _ready(tmp_path, home, lib, live, **kw):
    client, ctx = _client(tmp_path, library=lib, live=live, home=home, **kw)
    _scan(client)
    return client, ctx, client.post("/api/duplicates/preview").json()


def _apply(client, preview_id) -> dict:
    j = client.post("/api/duplicates/apply", json={"preview_id": preview_id})
    assert j.status_code == 200, j.text
    j = _wait_long(client, j.json()["id"])
    assert j["state"] == "done", j
    return j["result"]


def _idle(client) -> None:
    cur = client.get("/api/jobs/current").json()["job"]
    if cur:
        _wait_long(client, cur["id"])


def test_a_whole_set_aside_run_and_its_undo_with_rekordbox(tmp_path, home, lib, live):
    """Night Drive: (1) stays (cues); House/ is in the Collection (row 1, in House at 1,
    which also holds the copy that stays); Amapiano/ is not in the Collection."""
    side = {t: _q(live, f'SELECT * FROM "{t}"') for t in rb_db.NEVER_CHANGED}
    house_before = _entries(live, PL_HOUSE)
    client, ctx, p = _ready(tmp_path, home, lib, live)
    assert p["count"] == 2 and p["apply"]["enabled"]
    keep, house, ama = lib / "House" / f"{ND} (1).mp3", lib / "House" / f"{ND}.mp3", lib / "Amapiano" / f"{ND}.mp3"
    sizes = house.stat().st_size + ama.stat().st_size
    r = _apply(client, p["id"])
    run_id = r["run_id"]
    assert r["ok"] and r["undo"] and r["set_aside"] == 2 and r["freed"] == sizes
    assert r["headline"] == f"Set aside 2 files (never deleted), {setaside.size_words(sizes)} in all."
    assert r["where"].startswith("They are in your library's set-aside folder, the folder \"_quarantine\" at the "
                                  "top of your library.") and str(lib) not in r["where"]
    assert r["rekordbox"] == ("Rekordbox was updated: its entry followed it into the set-aside folder, so nothing "
                              "points at a missing file; playlist places moved to the copy that stays: 1 (1 of them "
                              "was already there, so the extra entry was taken out); plays and ratings merged: 1.")
    assert r["notes"] == ["1 copy was not in your Collection: only the file moved.",
                          "After you empty the set-aside folder, Rekordbox lists the spare entry as missing. In "
                          "Rekordbox, choose File > Display All Missing Files. That window can list other tracks "
                          "of yours too: select only rows with \"_quarantine\" in their location, then press "
                          "Delete."]
    # left alone: the doubtful pair he did not tick
    assert r["left_alone"] == [{"name": "Tumi Vale - Sunday.mp3 (Amapiano) and Tumi Vale - Sunday.mp3 (House)",
                                "why": "A pair to check that you did not tick: both stay."}]
    assert {f["folder"] for f in r["files"]} == {"House", "Amapiano"}
    # the files: both in the set-aside folder, nothing deleted
    aside = sorted(os.listdir(lib / "_quarantine"))
    assert aside == [f"{ND} (2).mp3", f"{ND}.mp3"] and not house.exists() and not ama.exists() and keep.exists()
    # Rekordbox: row 1 followed its file; its place in House was taken out (House holds the
    # copy that stays), House renumbered; plays 9 + 4, rating max(1, 3)
    path1 = _q(live, "SELECT FolderPath FROM djmdContent WHERE ID = '1'")[0][0]
    assert Path(path1).parent == lib / "_quarantine" and Path(path1).exists()
    assert _entries(live, PL_HOUSE) == [("2", 1)] and _entries(live, PL_HIPHOP) == [("2", 1)]
    assert _q(live, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '2'") == [(13, 3)]
    assert {t: _q(live, f'SELECT * FROM "{t}"') for t in rb_db.NEVER_CHANGED} == side
    # kept for a reopened page; the scan was read again (the group is gone)
    _idle(client)
    state = client.get("/api/duplicates").json()
    assert state["result"]["run_id"] == run_id and state["scan"]["counts"]["groups"] == 0
    # Runs describes it in plain words
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["run_id"] == run_id and runs[0]["what"] == "Set aside 2 files (never deleted)."
    assert runs[0]["rekordbox"] == ("Rekordbox was updated. Playlist places moved to the copy that stays: 1; plays "
                                    "and ratings merged: 1.")
    assert runs[0]["undoable"]
    # Undo
    u = client.post("/api/window/undo", json={"run_id": run_id})
    assert u.status_code == 200, u.text
    u = u.json()
    assert u["message"] == "Undone: 2 set-aside copies back where they were; Rekordbox was put back too."
    assert u["tone"] == "ok" and u["all_back"]
    assert house.exists() and ama.exists() and os.listdir(lib / "_quarantine") == []
    assert _q(live, "SELECT FolderPath FROM djmdContent WHERE ID = '1'") == [(str(house),)]
    assert _entries(live, PL_HOUSE) == house_before
    assert _q(live, "SELECT DJPlayCount, Rating FROM djmdContent WHERE ID = '2'") == [(9, 1)]
    _idle(client)
    state = client.get("/api/duplicates").json()
    assert state["result"] is None and state["scan"]["counts"]["groups"] == 1  # the scan was read again
    runs = client.get("/api/window/runs").json()["runs"]
    assert runs[0]["status"] == "undone" and runs[0]["rekordbox"] == "Rekordbox was put back too."
    assert runs[0]["what"] == "Set aside 2 files (never deleted)."
    assert runs[0]["status_words"] == "Undone: 2 set-aside copies back where they were."


def test_setting_aside_is_refused_while_the_guard_refuses_and_nothing_changes(tmp_path, home, lib, live):
    client, ctx, p = _ready(tmp_path, home, lib, live, probes=fake_probes(processes=["rekordbox"]))
    a = p["apply"]
    assert not a["enabled"] and a["guard"]["found"] and not a["guard"]["ok"]
    assert a["message"].startswith("Rekordbox must be closed before setting aside. Rekordbox is still running")
    g = client.get("/api/rekordbox/guard").json()  # the "Check again" button
    assert not g["ok"] and any("Quit Rekordbox" in x for x in g["reasons"])
    before = rb_db.sha256_file(live)
    r = _apply(client, p["id"])  # the server checks again under the lock, whatever the page showed
    assert not r["ok"] and r["message"] == "Nothing was set aside: Rekordbox must be closed first."
    assert any("Quit Rekordbox" in x for x in r["reasons"])
    assert not r.get("run_id") and (lib / "House" / f"{ND}.mp3").exists() and not (lib / "_quarantine").exists()
    assert rb_db.sha256_file(live) == before
    # Check again once Rekordbox is closed: Apply comes on
    ctx.probes = fake_probes()
    assert client.get("/api/rekordbox/guard").json()["ok"]


def test_the_collection_rule_is_checked_again_at_apply_time(tmp_path, home, lib, live):
    """After the preview, Rekordbox drops the copy that stays from the Collection: the
    copy it knows is not set aside for one it does not; the other copy still is."""
    client, ctx, p = _ready(tmp_path, home, lib, live)
    sql(live, "DELETE FROM djmdContent WHERE ID = '2'")  # a Rekordbox session
    before_entries = _entries(live, PL_HOUSE)
    r = _apply(client, p["id"])
    assert r["ok"] and r["set_aside"] == 1
    assert r["left_alone"][0] == {"name": f"{ND}.mp3", "why": (
        f"It is in your Rekordbox Collection and the copy that stays ({ND} (1).mp3) is not, so it was not set "
        "aside. Add the copy that stays to Rekordbox first, or keep this one.")}
    assert (lib / "House" / f"{ND}.mp3").exists() and not (lib / "Amapiano" / f"{ND}.mp3").exists()
    assert r["rekordbox"] == "Rekordbox was not changed: none of these copies is in your Collection."
    assert _entries(live, PL_HOUSE) == before_entries


def test_stale_ticks_are_refused_at_apply_time(tmp_path, home, lib, live):
    client, ctx, p = _ready(tmp_path, home, lib, live)
    g = ctx.duplicates.groups[0]
    g.ticked.add(g.keep)  # the copy that stays ticked behind the page's back
    r = _apply(client, p["id"])
    assert not r["ok"] and r["message"].startswith("Nothing was set aside: ")
    assert (lib / "House" / f"{ND}.mp3").exists() and not (lib / "_quarantine").exists()


def test_with_no_rekordbox_library_only_the_files_move(tmp_path, home, lib):
    client, ctx, p = _ready(tmp_path, home, lib, None)
    assert p["count"] == 2 and p["apply"]["enabled"] and not p["apply"]["guard"]["found"]
    r = _apply(client, p["id"])
    assert r["ok"] and r["set_aside"] == 2 and r["rekordbox"] == setaside.NO_REKORDBOX
    j = client.get("/api/window/runs").json()["runs"][0]
    assert j["rekordbox"] is None and j["what"] == "Set aside 2 files (never deleted)."
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]}).json()
    assert u["message"] == "Undone: 2 set-aside copies back where they were." and u["tone"] == "ok"
    assert (lib / "House" / f"{ND}.mp3").exists() and (lib / "Amapiano" / f"{ND}.mp3").exists()


def test_a_stale_preview_and_a_library_that_is_away_are_refused(tmp_path, home, lib, live):
    client, ctx, p = _ready(tmp_path, home, lib, live)
    r = client.post("/api/duplicates/apply", json={"preview_id": "nope"})
    assert r.status_code == 409 and "Build the preview again" in r.json()["detail"]
    hidden = lib.with_name("Library-away")
    lib.rename(hidden)
    try:
        r = client.post("/api/duplicates/apply", json={"preview_id": p["id"]})
        assert r.status_code == 409 and r.json()["detail"] == PLUG_IN
    finally:
        hidden.rename(lib)
    assert not (lib / "_quarantine").exists()


def test_the_page_offers_apply_check_again_the_result_and_undo(tmp_path, home, lib, live):
    client, _ctx = _client(tmp_path, library=lib, live=live, home=home)
    page = client.get("/duplicates.html").text
    for words in ("/api/duplicates/apply", "Check again", "/api/rekordbox/guard", "Undo this", "/api/window/undo",
                  "Setting aside cannot be stopped once it has started changing things",
                  "set aside (never deleted)", "showResult(page.result)"):
        assert words in page, words
    assert "quarantine" not in page.lower() and "https://" not in page


def test_the_undo_words_when_no_set_aside_copy_could_go_back():
    """A journal written before U2 (no undo record): the words come from the statuses."""
    from types import SimpleNamespace as NS

    from librarian.journal import DONE
    from librarian.model import QUARANTINE
    from librarian.window.undowords import undo_view

    e = NS(action=NS(kind=QUARANTINE, src=Path("/x/House/a.mp3"), dest=Path("/x/_quarantine/a.mp3")), status=DONE)
    j = NS(actions=[e, e], undo_notes=["why"], library_root=Path("/x"), undo_report=None,
           rekordbox_db={"outcome": "swapped", "undos": [{"outcome": "swapped", "reversals": []}]})
    d = undo_view(j)
    assert "points at it again" not in d["message"] and "put back too" not in d["message"], d["message"]
    assert d["message"] == "Undone, but none of the 2 set-aside copies could be put back (see below)."
    assert d["tone"] == "warm" and [x["where"] for x in d["files"]] == ["not found", "not found"]


def test_setting_aside_copies_no_file_g16(tmp_path, home, lib, live, monkeypatch):
    """G16: a set-aside file is renamed, never copied (test_window_no_hidden_copy.py)."""
    from test_window_no_hidden_copy import _no_backup_of_files, _watch_bytes

    client, ctx, p = _ready(tmp_path, home, lib, live)
    assert p["count"] == 2
    seen = _watch_bytes(monkeypatch)
    r = _apply(client, p["id"])
    assert r["ok"] and r["set_aside"] == 2
    assert seen == {"copy_in": [], "shutil": []}
    _no_backup_of_files(ctx.runs_dir() / r["run_id"])


def test_setting_aside_says_how_much_is_set_aside_and_that_emptying_the_folder_frees_it(tmp_path, home, lib, live):
    """The words about space (after the second safety gate): never "freeing"; how much the
    files are in all, and that the space is freed when he empties the set-aside folder."""
    client, ctx, p = _ready(tmp_path, home, lib, live)
    size = setaside.size_words(p["size"])
    assert p["message"] == (f"2 files would be set aside (never deleted), {size} in all. The space is freed when you "
                            "empty the set-aside folder.")
    card = client.get("/api/home").json()["duplicates"]["message"]
    assert "freeing" not in card and card.endswith("The space is freed when you empty the set-aside folder."), card
    r = _apply(client, p["id"])
    assert r["headline"] == f"Set aside 2 files (never deleted), {size} in all."
    assert r["where"].endswith("Empty it yourself in Finder when you are happy with the copies that stay; the space "
                               "is freed then.")
    assert "freeing" not in str(r)


def test_the_drive_dropping_out_at_the_last_record_of_a_setting_aside_is_a_sentence(tmp_path, home, lib, live,
                                                                                      monkeypatch):
    """A drive that drops out during an apply (after the gate's fix round): never the raw error
    text (test_window_apply_drive_away.py has the filing's cases)."""
    from librarian import engine
    from librarian.journal import APPLIED
    from librarian.window import filing

    client, ctx, p = _ready(tmp_path, home, lib, live)
    drive, real, pulled = lib.parent, engine.write_journal, {}
    assert ctx.runs_dir().parent == drive

    def last_write(journal):
        if journal.status == APPLIED and not pulled:
            pulled["away"] = tmp_path / "drive-away"
            drive.rename(pulled["away"])
            tmp_path.chmod(0o555)
        return real(journal)

    monkeypatch.setattr(engine, "write_journal", last_write)
    try:
        r = _apply(client, p["id"])
    finally:
        tmp_path.chmod(0o755)
    assert r["message"] == filing.APPLY_AT_END.format(doing="Setting aside",
                                                      cause="The drive that holds your library was disconnected.",
                                                      todo=filing.APPLY_TODO_DRIVE)
    assert r["ok"] is False and r["run_id"] and "Errno" not in r["message"]
    monkeypatch.setattr(engine, "write_journal", real)
    pulled["away"].rename(drive)
    _idle(client)
    from test_window_done_unrecorded import reads_done

    reads_done(client, ctx, r["run_id"])  # every change was made: Runs and Home say done (after the recheck)
    row = client.get("/api/window/runs").json()["runs"][0]
    assert row["run_id"] == r["run_id"] and row["undoable"] and row["undo_refusal"] is None, row
    u = client.post("/api/window/undo", json={"run_id": r["run_id"]})
    assert u.status_code == 200 and u.json()["status"] == "undone", u.text
