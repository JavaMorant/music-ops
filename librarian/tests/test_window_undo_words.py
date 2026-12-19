"""U2 (window rulings, 18 Dec 2026): the words after an undo are true.

They are built from what the journal records of the undo: how many files went back, which
stayed and why (one plain reason each), whether any Rekordbox edit was reversed. "The rest
was put back" only when something was; "Rekordbox was put back too" only when an edit was
reversed; a file that is gone "could not be put back", never "stayed where it was". The
banner is one headline and one line per file, short places only, green only when
everything went back. Runs shows the reasons in an expander. The confirm questions describe
the run. What the routes return is checked for: everything back; some back; none back (the
folder emptied); a run that only cleared copies; no Rekordbox library.

Made-up files and a Rekordbox test database only."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_duplicates import ND, home, lib, live  # noqa: F401  (fixtures)
from test_window_setaside import _apply, _idle, _ready

from librarian.journal import load_journal

BAD = ("stayed where", "the rest was put back", "(the undo said why)")


def _undo(client, run_id: str) -> dict:
    u = client.post("/api/window/undo", json={"run_id": run_id})
    assert u.status_code == 200, u.text
    return u.json()


def _no_whole_paths(tmp_path: Path, *texts) -> None:
    for t in texts:
        assert str(tmp_path) not in t and "/Users/" not in t, t


def _all_text(u: dict) -> list[str]:
    return [u["headline"], *u["notes"], *(x[k] for x in u["files"] for k in ("name", "where", "why", "todo"))]


def _run(client, run_id: str) -> dict:
    _idle(client)
    return next(r for r in client.get("/api/window/runs").json()["runs"] if r["run_id"] == run_id)


# --- set aside, with Rekordbox ----------------------------------------------------------------------
def test_everything_back_is_green_and_says_rekordbox_was_put_back(tmp_path, home, lib, live):
    client, ctx, p = _ready(tmp_path, home, lib, live)
    r = _apply(client, p["id"])
    assert r["undo_question"] == (
        "Undo this setting aside? Copies still in the set-aside folder go back where they were, with their playlist "
        "places, plays and ratings in Rekordbox; copies that are no longer there stay as they are. Nothing is "
        "deleted.")
    run = _run(client, r["run_id"])
    assert run["undo_question"] == r["undo_question"]
    u = _undo(client, r["run_id"])
    assert u["tone"] == "ok" and u["all_back"]
    assert u["headline"] == "Undone: 2 set-aside copies back where they were; Rekordbox was put back too."
    assert sorted((x["name"], x["where"]) for x in u["files"]) == [
        (f"{ND}.mp3", "back in Amapiano"), (f"{ND}.mp3", "back in House")]
    assert all(x["back"] and not x["why"] and not x["todo"] for x in u["files"]) and u["notes"] == []
    _no_whole_paths(tmp_path, *_all_text(u))
    run = _run(client, r["run_id"])
    assert run["what"] == "Set aside 2 files (never deleted)."
    assert run["status_words"] == "Undone: 2 set-aside copies back where they were."
    assert run["rekordbox"] == "Rekordbox was put back too." and run["undo_lines"] == []
    rep = load_journal(ctx.runs_dir() / r["run_id"]).undo_report
    assert rep["back"] == 2 and rep["stayed"] == 0 and rep["rekordbox"]["reversed"]


def test_some_back_is_amber_and_names_the_one_that_stayed_and_why(tmp_path, home, lib, live):
    client, ctx, p = _ready(tmp_path, home, lib, live)
    r = _apply(client, p["id"])
    taken = lib / "House" / f"{ND}.mp3"
    taken.write_bytes(b"another file now here")  # a file at the House copy's old place
    u = _undo(client, r["run_id"])
    assert u["tone"] == "warm" and not u["all_back"]
    assert u["headline"] == ("Undone in part: 1 set-aside copy back where it was; 1 could not be put back "
                             "(see each file below).")
    stayed = [x for x in u["files"] if not x["back"]]
    assert len(stayed) == 1 and stayed[0]["name"] == f"{ND}.mp3"
    assert stayed[0]["where"].startswith("in the set-aside folder")
    assert stayed[0]["why"] == ("Another file is now at its old place (House), and the librarian never overwrites "
                                "a file. In Rekordbox, its playlist places, plays and rating stay with the copy "
                                "that stays.")
    # its Rekordbox entry followed it into the set-aside folder: moving it by hand needs a Relocate
    assert stayed[0]["todo"] == ("It is safe where it is. To have it back, move it yourself in Finder, then in "
                                 "Rekordbox use Relocate on its track and point it at the new place.")
    assert [x["where"] for x in u["files"] if x["back"]] == ["back in Amapiano"]
    _no_whole_paths(tmp_path, *_all_text(u))
    assert not any(b in t for b in BAD for t in _all_text(u))
    run = _run(client, r["run_id"])
    assert run["status_words"] == u["headline"]
    assert run["rekordbox"] == "Rekordbox was not changed by the undo."  # nothing of it could be reversed
    assert run["undo_lines"] == stayed  # the reasons stay on Runs once the banner is gone


def test_none_back_after_the_set_aside_folder_was_emptied(tmp_path, home, lib, live):
    client, ctx, p = _ready(tmp_path, home, lib, live)
    r = _apply(client, p["id"])
    for f in os.listdir(lib / "_quarantine"):
        os.unlink(lib / "_quarantine" / f)  # he empties the set-aside folder in Finder
    u = _undo(client, r["run_id"])
    assert u["tone"] == "warm"
    assert u["headline"] == "Undone, but none of the 2 set-aside copies could be put back (see below)."
    assert sorted(x["where"] for x in u["files"]) == ["not found (it was in Amapiano)", "not found (it was in House)"]
    assert all(x["why"].startswith("It is no longer in the set-aside folder: the folder was emptied, or the file "
                                   "was moved.") for x in u["files"])
    assert all(x["todo"] == "Nothing to do if you emptied the folder on purpose: the copy that stays is still in "
                            "your library." for x in u["files"])
    text = _all_text(u)
    assert not any(b in t for b in BAD for t in text) and not any("put back too" in t for t in text)
    _no_whole_paths(tmp_path, *text)
    run = _run(client, r["run_id"])
    assert run["status_words"] == u["headline"] and run["rekordbox"] == "Rekordbox was not changed by the undo."
    assert len(run["undo_lines"]) == 2


def test_with_no_rekordbox_library_nothing_is_said_about_rekordbox(tmp_path, home, lib):
    client, ctx, p = _ready(tmp_path, home, lib, None)
    r = _apply(client, p["id"])
    assert r["undo_question"] == ("Undo this setting aside? Copies still in the set-aside folder go back where they "
                                  "were; copies that are no longer there stay as they are. Nothing is deleted.")
    u = _undo(client, r["run_id"])
    assert u["tone"] == "ok" and u["headline"] == "Undone: 2 set-aside copies back where they were."
    run = _run(client, r["run_id"])
    assert run["rekordbox"] is None and run["status_words"] == u["headline"]


def test_with_no_rekordbox_library_a_copy_whose_old_place_is_taken(tmp_path, home, lib):
    client, ctx, p = _ready(tmp_path, home, lib, None)
    r = _apply(client, p["id"])
    first = r["files"][0]  # without Rekordbox the copy that stays may be another one: take a set-aside one
    (lib / first["folder"] / first["name"]).write_bytes(b"another file")
    u = _undo(client, r["run_id"])
    assert u["tone"] == "warm", u
    assert u["headline"] == ("Undone in part: 1 set-aside copy back where it was; 1 could not be put back "
                             "(see each file below).")
    stayed = next(x for x in u["files"] if not x["back"])
    assert stayed["why"] == (f"Another file is now at its old place ({first['folder']}), and the librarian never "
                             "overwrites a file.")
    _no_whole_paths(tmp_path, *_all_text(u))


def test_the_pages_build_the_banner_from_the_undo_record():
    web = Path(__file__).parents[1] / "src" / "librarian" / "web"
    for page in ("newmusic.html", "duplicates.html", "runs.html"):
        text = (web / page).read_text()
        for words in ("undo_question", "r.tone", "r.files", "<details"):
            assert words in text, (page, words)
        assert "Undo this filing? The originals go back" not in text and "Every file it moved goes back" not in text
    assert "undo_lines" in (web / "runs.html").read_text()
    home = (web / "home.html").read_text()  # Home asks the run's own question and keeps the banner's tone
    assert "row.undo_question" in home and 'r.tone === "ok"' in home and "Every file it moved goes back" not in home
    for page in ("newmusic.html", "duplicates.html", "runs.html"):  # never "why some" when none went back
        assert "Why each file could not be put back" in (web / page).read_text(), page


def test_a_run_whose_rekordbox_step_never_happened_says_where_its_entry_points():
    """Polish list: a run that was never swapped leaves its entries at the OLD place. A copy
    kept because another file is at its old place, or gone from the set-aside folder, says
    what Rekordbox now shows and what to do (Relocate), in short places only."""
    from types import SimpleNamespace as NS

    from librarian.window.undowords import lines

    lib = Path("/Volumes/SSD/Music/Library")
    taken = {"name": "a.mp3", "kind": "quarantine", "back": False, "reason": "taken", "now": "x",
             "src": str(lib / "House" / "a.mp3"), "dest": str(lib / "_quarantine" / "a.mp3")}
    gone = {**taken, "name": "b.mp3", "reason": "gone", "now": None, "src": str(lib / "House" / "b.mp3"),
            "dest": str(lib / "_quarantine" / "b.mp3")}
    edits = [{"type": "relink", "new_path": f["dest"], "rows": [{"id": "1"}]} for f in (taken, gone)]
    j = NS(library_root=lib, undo_report={"files": [taken, gone], "back": 0, "stayed": 2, "notes": [],
                                          "rekordbox": {"changed_by_run": False, "reversed": False}},
           rekordbox_db={"outcome": "not swapped", "edits": edits})
    a, b = lines(j)
    assert a["todo"].endswith("Its Rekordbox entry now points at that other file: in Rekordbox, use Relocate on "
                              "that track and point it at this copy.")
    assert b["todo"].endswith("Its Rekordbox entry still points at its old place (House), so Rekordbox shows it as "
                              "missing: put the file back there, or in Rekordbox use Relocate on that track.")
    j.rekordbox_db["outcome"] = "swapped"  # swapped: the entries followed the files into the set-aside folder
    a, b = lines(j)
    assert a["todo"].endswith("move it yourself in Finder, then in Rekordbox use Relocate on its track and point it "
                              "at the new place.")
    assert "Relocate" not in b["todo"] and "old place (House)" not in b["todo"]
