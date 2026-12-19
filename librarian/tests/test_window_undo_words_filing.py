"""U2 (window rulings, 18 Dec 2026): the words after an undo of filing and clearing, on the
New music page's fixtures (see test_window_undo_words.py for the rest of U2). Made-up files
and a Rekordbox test database only."""

from __future__ import annotations

import os
import shutil

from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_clear import _file as _file_clear
from test_window_clear import _setup as _clear_setup
from test_window_newmusic import home, lib, live  # noqa: F401  (fixtures)
from test_window_undo_words import _all_text, _no_whole_paths, _undo


def test_none_back_after_the_holding_folder_was_emptied_filed_tracks_stay(tmp_path, home, lib, live):
    from test_window_filing import _file, _ready_to_file

    client, ctx, p = _ready_to_file(tmp_path, home, lib, live)
    r = _file(client, p["id"])
    assert r["undo_question"].startswith("Undo this filing? The filed tracks leave your library")
    shutil.rmtree(ctx.settings.holding / r["run_id"])
    u = _undo(client, r["run_id"])
    assert u["tone"] == "warm"
    assert u["headline"] == "Undone, but none of the 2 filed tracks could be put back (see below)."
    assert {x["where"] for x in u["files"]} == {"in your library (House)"}
    assert all(x["why"] == "Its original is no longer in the holding folder or at its old place, so the filed "
                           "copy stays." for x in u["files"])
    assert u["notes"] == []  # nothing about tracks pointing at originals that are gone
    _no_whole_paths(tmp_path, *_all_text(u))


def test_a_run_that_only_cleared_copies_is_not_called_a_filing(tmp_path, home, lib, live):
    client, ctx, rows, (nd, lift, sunday) = _clear_setup(tmp_path, home, lib, live)
    for name in ("nd copy.mp3", "lift copy.mp3"):
        client.post(f"/api/newmusic/rows/{rows[name]['id']}/clear", json={"ticked": True})
    for row in rows.values():
        if row.get("ticked"):
            client.post(f"/api/newmusic/rows/{row['id']}/tick", json={"ticked": False})
    p = client.post("/api/newmusic/preview").json()
    assert p["count"] == 0 and p["clear_count"] == 2, p
    r = _file_clear(client, p["id"])
    assert r["filed"] == 0 and r["cleared"] == 2
    q = r["undo_question"]
    assert q == ("Undo this clearing? Copies still in the holding folder go back where they were, with their "
                 "playlist places, plays, ratings, My Tags and history in Rekordbox; copies that are no longer "
                 "there stay as they are. Nothing is deleted.") and "filing" not in q
    os.unlink(ctx.settings.holding / r["run_id"] / lift.name)  # one cleared copy gone from the holding folder
    u = _undo(client, r["run_id"])
    assert u["headline"] == ("Undone in part: 1 cleared copy back where it was; 1 could not be put back; Rekordbox "
                             "was put back for the files that went back (see each file below).")
    stayed = [x for x in u["files"] if not x["back"]]
    assert stayed == [{"name": "lift copy.mp3", "back": False, "where": "not found (it was in ~/Downloads)",
                       "why": "It is no longer in the holding folder: the folder was emptied, or the file was moved.",
                       "todo": "Nothing to do if you emptied the folder on purpose: your library copy is still "
                               "there."}]
    assert [x["where"] for x in u["files"] if x["back"]] == ["back in ~/Downloads"]
    assert "filing" not in u["headline"] and "filed" not in u["headline"]
    assert nd.exists() and not lift.exists()
    run = next(x for x in client.get("/api/window/runs").json()["runs"] if x["run_id"] == r["run_id"])
    assert run["what"] == "Cleared 2 copies you already have into the holding folder (never deleted)."
    assert run["rekordbox"] == "Rekordbox was put back for the files that went back."
    assert run["undo_lines"] == stayed
