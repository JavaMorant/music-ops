"""The smaller untrue or raw words after an undo (the second safety gate's should-fix 6, fixed
where small): no "Rekordbox now lists the spare entry as missing" when he has deleted it in
Rekordbox, and when it is said, which rows of Rekordbox's list are his to delete (A1); a
copy-in stopped before its copy began is not "taken back out of your library"; the swap's
error names the disk's answer, never raw errno text with a path. Made-up files and a test
database only."""

from __future__ import annotations

from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders, fake_probes  # noqa: F401  (autouse fixture)
from test_rb_db import Journal, live, run_dir  # noqa: F401  (fixtures)
from test_window_follow_clear import _cleared_then, _sql, home, pair  # noqa: F401  (fixtures)

from librarian import engine, rb_db
from librarian.engine import PartialApplyError, apply_plan, undo_run
from librarian.journal import Journal as RunJournal
from librarian.journal import JournalAction, load_journal
from librarian.model import Action, Plan
from librarian.rb_db import CreatePlaylist, DbRun
from librarian.window.clearing import follow_counts, missing_todo
from librarian.window.undowords import headline, notes

SPARE_NOTE = "Rekordbox now lists the spare entr"


def test_no_missing_spare_entry_note_when_he_deleted_it_in_rekordbox(tmp_path, home, pair):
    def session(live, hold):  # he empties the holding folder and deletes the spare entry (10) in Rekordbox
        hold.unlink()
        _sql(live, ("DELETE FROM djmdContent WHERE ID = '10'", ()))

    u, _hold = _cleared_then(tmp_path, home, pair, session)
    assert u["files"][0]["where"] == "not found (it was in ~/Downloads)"
    assert not any(n.startswith(SPARE_NOTE) for n in u["notes"]), u["notes"]


def test_the_missing_spare_entry_note_stays_when_the_entry_is_still_there(tmp_path, home, pair):
    u, _hold = _cleared_then(tmp_path, home, pair, lambda live, hold: hold.unlink())
    assert [n for n in u["notes"] if n.startswith(SPARE_NOTE)] == [
        "Rekordbox now lists the spare entry of the copy you removed from the holding folder as missing. In Rekordbox, "
        "choose File > Display All Missing Files. That window can list other tracks of yours too: select only rows with "
        "\"Librarian holding\" in their location, then press Delete."]


def _emptied(tmp_path, holds: int, asides: int) -> RunJournal:
    """A made-up run undone after he emptied the folders: every copy gone, its entry still listed."""
    lib, holding, rid = tmp_path / "Library", tmp_path / "Music" / "Librarian holding", "20261226-141100-aaaaaa"
    actions, edits, files = [], [], []
    for kind, n in (("hold", holds), ("quarantine", asides)):
        for i in range(n):
            src = tmp_path / "Downloads" / f"h{i}.mp3" if kind == "hold" else lib / "House" / f"q{i}.mp3"
            dest = holding / rid / src.name if kind == "hold" else lib / "_quarantine" / src.name
            a = Action(kind=kind, src=src, dest=dest, reason="t", **({"holding": holding} if kind == "hold" else {}))
            actions.append(JournalAction(a, status="done"))
            edits.append({"type": "relink", "old_path": str(src), "new_path": str(dest), "rows": [{"id": f"{kind}{i}"}]})
            files.append({"name": src.name, "kind": kind, "back": False, "reason": "gone", "now": None, "src": str(src),
                          "dest": str(dest)})
    j = RunJournal(run_id=rid, library_root=lib, actions=actions, status="undone", created=rid[:15],
                   rekordbox_db={"kind": "apply", "outcome": "swapped", "edits": edits, "undos": []})
    j.undo_report = {"files": files, "back": 0, "stayed": len(files), "added_stay": 0, "notes": [],
                     "rekordbox": {"changed_by_run": True, "reversed": False}}
    return j


def test_the_spare_entries_sentence_after_an_undo_in_every_form(tmp_path):
    """A1: one tail for one entry or many, with the folder's own name on disk; both names
    when copies are gone from both folders (no run the app makes has both)."""
    assert notes(_emptied(tmp_path, 2, 0)) == [
        "Rekordbox now lists the spare entries of the copies you removed from the holding folder as missing. In "
        "Rekordbox, choose File > Display All Missing Files. That window can list other tracks of yours too: select "
        "only rows with \"Librarian holding\" in their location, then press Delete."]
    assert notes(_emptied(tmp_path, 0, 1)) == [
        "Rekordbox now lists the spare entry of the copy you removed from the set-aside folder as missing. In "
        "Rekordbox, choose File > Display All Missing Files. That window can list other tracks of yours too: select "
        "only rows with \"_quarantine\" in their location, then press Delete."]
    assert notes(_emptied(tmp_path, 1, 1)) == [
        "Rekordbox now lists the spare entries of the copies you removed from the holding folder and the set-aside "
        "folder as missing. In Rekordbox, choose File > Display All Missing Files. That window can list other tracks "
        "of yours too: select only rows with \"Librarian holding\" or \"_quarantine\" in their location, then press "
        "Delete."]


def test_the_spare_entries_sentence_after_a_clearing_for_several(tmp_path):
    c = follow_counts(_emptied(tmp_path, 2, 0))
    assert missing_todo(c, "holding folder", "Librarian holding") == (
        "After you empty the holding folder, Rekordbox lists the spare entries as missing. In Rekordbox, choose File > "
        "Display All Missing Files. That window can list other tracks of yours too: select only rows with \"Librarian "
        "holding\" in their location, then press Delete.")
    assert missing_todo(follow_counts(_emptied(tmp_path, 0, 0)), "holding folder", "Librarian holding") is None


def test_a_copy_in_stopped_before_its_copy_began_is_not_taken_back_out_of_the_library(tmp_path, monkeypatch):
    lib, dl, holding = tmp_path / "lib", tmp_path / "Downloads", tmp_path / "holding"
    (lib / "House").mkdir(parents=True)
    dl.mkdir()
    src = dl / "new.mp3"
    src.write_bytes(b"ID3" + b"\x02" * 500)

    def dies(src, tmp):  # the run stops after "copying" was journaled, before a byte is copied
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(engine, "_copy_to_temp", dies)
    plan = Plan(library_root=lib, actions=[Action(kind="copy_in", src=src, dest=lib / "House" / "new.mp3",
                                                  reason="file", holding=holding)])
    with pytest.raises(PartialApplyError) as exc:
        apply_plan(plan, tmp_path / "runs", backup=False)
    j = undo_run(exc.value.run_id, tmp_path / "runs", library_root=lib)
    assert src.exists() and not (lib / "House" / "new.mp3").exists()
    j = load_journal(tmp_path / "runs" / j.run_id)
    assert j.undo_report["files"] == []
    assert headline(j) == "Undone. It had not moved anything, so nothing needed putting back."


def test_the_swap_error_names_the_disks_answer_not_errno_text(live, run_dir):  # noqa: F811
    journal = Journal(run_dir / "journal.json")

    def record(section):
        if section["outcome"] == "swapped":
            raise PermissionError(13, "Permission denied", str(Path(live).parent / "master.db"))
        journal(section)

    run = DbRun(live, run_dir, record=record, probes=fake_probes())
    run.prepare()
    run.apply([CreatePlaylist("X")])
    with pytest.raises(rb_db.RbSwapError) as exc:
        run.swap()
    assert str(exc.value).startswith("The swap of your Rekordbox library was interrupted (Permission denied).")
    assert "Errno" not in str(exc.value) and str(Path(live).parent) not in str(exc.value)
    run.close()
