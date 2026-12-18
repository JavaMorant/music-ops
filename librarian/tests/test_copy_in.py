"""COPY-IN, the one action that crosses volumes (window ruling N6), and its undo.

Per file, each step journaled before it happens: copy to a hidden temp name in the
destination folder, flush, move into place without replacing anything, compare SHA-256
of source and copy, then move the original into <holding>/<run id>/. Undo puts the
original back when its place is free and the library copy into the run's "undone"
folder; nothing is deleted but the tool's own temp copy.

Every file is made up. Rekordbox tests use the test database built from the schema
fixture; one test also uses a copy of the real-database fixture when it is set."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders, HOUSE_PLAYLIST, add_entry, add_track, build_db, fake_probes, make_file, nfd,
)

from librarian import engine, rb_db, rb_run
from librarian.engine import EngineError, PartialApplyError, apply_plan, undo_run
from librarian.journal import APPLIED, APPLYING, DONE, REVERTED, UNDONE, list_runs, load_journal
from librarian.model import COPY_IN, MOVE, Action, Plan
from librarian.paths import db_runs_dir
from librarian.rb_db import AddToPlaylist, AddTrack, SetGenre, edit_to_dict


class Crash(BaseException):
    """Stands in for the process dying: no handler in the engine catches it."""


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "SSD" / "Music"
    make_file(root / "House" / "Old Tune.mp3", b"old" * 50)
    (root / "Amapiano").mkdir(parents=True)
    return root


@pytest.fixture
def dl(tmp_path: Path) -> Path:
    d = tmp_path / "home" / "Downloads"
    make_file(d / "Ana Sol - First.mp3", b"first song bytes" * 40)
    make_file(d / "Sub" / "Ana Sol - Second.mp3", b"second song bytes" * 40)
    return d


@pytest.fixture
def holding(tmp_path: Path) -> Path:
    return tmp_path / "home" / "Music" / "Librarian holding"


@pytest.fixture
def runs(lib: Path) -> Path:
    return db_runs_dir(lib)


def _pairs(lib: Path, dl: Path):
    return [(dl / "Ana Sol - First.mp3", lib / "House" / "Ana Sol - First.mp3"),
            (dl / "Sub" / "Ana Sol - Second.mp3", lib / "Amapiano" / "Ana Sol - Second.mp3")]


def _plan(lib: Path, holding: Path, pairs, **kw) -> Plan:
    return Plan(library_root=lib, actions=[Action(COPY_IN, s, d, "new music", holding=holding) for s, d in pairs],
                **kw)


def _files(*roots: Path) -> dict[str, bytes]:
    """Every file under the roots, by name, with its bytes (the never-lost check)."""
    out = {}
    for root in roots:
        for dirpath, _dirs, names in os.walk(root):
            for n in names:
                if not n.endswith((".json", ".tmp")) and "rekordbox-db" not in dirpath:
                    out[str(Path(dirpath) / n)] = (Path(dirpath) / n).read_bytes()
    return out


def _contents(files: dict) -> list[bytes]:
    return sorted(files.values())


# --- the model and the journal ----------------------------------------------------------------
def test_a_copy_in_names_its_holding_folder_and_round_trips(tmp_path, holding):
    a = Action(COPY_IN, tmp_path / "a.mp3", tmp_path / "lib" / "a.mp3", "new", holding=holding)
    assert Action.from_dict(a.to_dict()) == a and a.to_dict()["holding"] == str(holding)
    with pytest.raises(ValueError):
        Action(COPY_IN, tmp_path / "a.mp3", tmp_path / "b.mp3", "new")
    with pytest.raises(ValueError):
        Action(MOVE, tmp_path / "a.mp3", tmp_path / "b.mp3", "x", holding=holding)
    assert "holding" not in Action(MOVE, tmp_path / "a", tmp_path / "b", "x").to_dict()


# --- step by step -----------------------------------------------------------------------------
def test_copy_in_files_checks_and_holds_the_originals(lib, dl, holding, runs):
    pairs = _pairs(lib, dl)
    before = {s.name: s.read_bytes() for s, _ in pairs}
    mtime = pairs[0][0].stat().st_mtime
    seen = []
    j = apply_plan(_plan(lib, holding, pairs), runs, progress=lambda d, t, lab: seen.append((d, t, lab)))
    assert j.status == APPLIED and seen == [(0, 2, "Ana Sol - First.mp3"), (1, 2, "Ana Sol - Second.mp3")]
    for (src, dest), e in zip(pairs, j.actions):
        held = holding / j.run_id / src.name
        assert not src.exists() and held.read_bytes() == before[src.name] == dest.read_bytes()
        assert e.status == DONE and e.copy["step"] == "done" and e.copy["original"] == "held"
        assert e.copy["src_hash"] == e.copy["copy_hash"] == rb_db.sha256_file(dest)
        assert e.copy["held"] == str(held) and e.copy["size"] == len(before[src.name])
    assert abs(pairs[0][1].stat().st_mtime - mtime) < 1  # the copy keeps the original's times
    assert not [n for n in os.listdir(lib / "House") if n.startswith(".librarian")]  # no temp left
    assert load_journal(j.run_dir).actions[0].copy == j.actions[0].copy
    assert not (j.run_dir / "backup").exists()  # copy-ins keep their originals: nothing to back up


def test_undo_puts_originals_back_and_the_library_copies_into_undone(lib, dl, holding, runs):
    pairs = _pairs(lib, dl)
    before = _contents(_files(dl))
    j = apply_plan(_plan(lib, holding, pairs), runs)
    u = undo_run(j.run_id, runs, library_root=lib)
    assert u.status == UNDONE and all(e.status == REVERTED for e in u.actions)
    assert _contents(_files(dl)) == before  # every original back where it was
    for src, dest in pairs:
        assert src.exists() and not dest.exists()
        assert (j.run_dir / "undone" / dest.relative_to(lib)).read_bytes() == src.read_bytes()
    assert not any((holding / j.run_id).iterdir())
    assert u.undo_notes == []
    with pytest.raises(EngineError, match="already been undone"):
        undo_run(j.run_id, runs, library_root=lib)


def test_a_copy_whose_hash_does_not_match_stops_the_run_and_undo_sets_it_aside(lib, dl, holding, runs,
                                                                             monkeypatch):
    pairs = _pairs(lib, dl)
    before = _contents(_files(dl))
    real = engine._sha256
    monkeypatch.setattr(engine, "_sha256", lambda p: "0" * 64 if Path(p).parent == lib / "House" else real(p))
    with pytest.raises(PartialApplyError, match="does not match the original"):
        apply_plan(_plan(lib, holding, pairs), runs)
    monkeypatch.setattr(engine, "_sha256", real)
    j = list_runs(runs)[0]
    assert j.status == APPLYING and j.actions[0].copy["step"] == "checking" and j.actions[1].copy is None
    assert pairs[0][0].exists() and pairs[1][0].exists()  # the originals were not touched
    undo_run(j.run_id, runs, library_root=lib)
    assert _contents(_files(dl)) == before and not pairs[0][1].exists()
    assert (j.run_dir / "undone" / "House" / "Ana Sol - First.mp3").exists()  # set aside, never deleted


def test_a_destination_that_appears_mid_run_is_never_replaced(lib, dl, holding, runs, monkeypatch):
    pairs = _pairs(lib, dl)
    real = engine._copy_to_temp

    def copy_then_someone_writes(src, tmp):
        real(src, tmp)
        make_file(lib / "House" / "Ana Sol - First.mp3", b"someone else's file")

    monkeypatch.setattr(engine, "_copy_to_temp", copy_then_someone_writes)
    with pytest.raises(PartialApplyError, match="appeared"):
        apply_plan(_plan(lib, holding, pairs), runs)
    j = list_runs(runs)[0]
    tmp = Path(j.actions[0].copy["tmp"])
    assert tmp.exists() and tmp.name.startswith(".librarian-copyin-") and j.actions[0].copy["step"] == "placing"
    assert (lib / "House" / "Ana Sol - First.mp3").read_bytes() == b"someone else's file"
    undo_run(j.run_id, runs, library_root=lib)
    assert not tmp.exists()  # the unfinished copy leaves the library, kept in the run's folder
    assert (j.run_dir / "undone" / "House" / "unfinished copy of Ana Sol - First.mp3.part").exists()
    assert (lib / "House" / "Ana Sol - First.mp3").read_bytes() == b"someone else's file"
    assert pairs[0][0].exists()


def test_the_source_vanishing_mid_run_loses_nothing(lib, dl, holding, runs):
    pairs = _pairs(lib, dl)
    second = pairs[1][0].read_bytes()
    gone = dl.parent / "elsewhere.mp3"

    def progress(done, total, label):
        if done == 1:
            pairs[1][0].rename(gone)  # he moves it away between the two files
    with pytest.raises(PartialApplyError, match="No such file"):
        apply_plan(_plan(lib, holding, pairs), runs, progress=progress)
    j = list_runs(runs)[0]
    assert j.actions[0].status == DONE and j.actions[1].copy is None and not pairs[1][1].exists()
    undo_run(j.run_id, runs, library_root=lib)
    assert pairs[0][0].exists() and gone.read_bytes() == second


def test_holding_on_another_drive_keeps_the_original_where_it_is(lib, dl, holding, runs, monkeypatch):
    pairs = _pairs(lib, dl)
    real = engine._same_device
    monkeypatch.setattr(engine, "_same_device",
                        lambda a, b: False if str(b).startswith(str(holding)) else real(a, b))
    j = apply_plan(_plan(lib, holding, pairs), runs)
    for (src, dest), e in zip(pairs, j.actions):
        assert src.exists() and dest.read_bytes() == src.read_bytes()
        assert e.copy["original"] == "kept" and "holding folder is on another drive" in e.copy["note"]
    assert not holding.exists()
    undo_run(j.run_id, runs, library_root=lib)
    assert all(s.exists() and not d.exists() for s, d in pairs)


@pytest.mark.parametrize("step", ["copying", "placing", "checking", "holding", "done"])
def test_a_crash_after_each_journaled_step_is_undone_with_nothing_lost(lib, dl, holding, runs, monkeypatch,
                                                                      step):
    pairs = _pairs(lib, dl)
    before = _contents(_files(dl))
    real = engine.write_journal

    def crash_after(journal):
        real(journal)
        c = journal.actions[1].copy  # the second file: the first is fully done by then
        if c is not None and c.get("step") == step and (step != "done" or journal.actions[1].status == DONE):
            raise Crash()

    monkeypatch.setattr(engine, "write_journal", crash_after)
    with pytest.raises(Crash):
        apply_plan(_plan(lib, holding, pairs), runs)
    monkeypatch.setattr(engine, "write_journal", real)
    j = list_runs(runs)[0]
    assert j.status == APPLYING and j.actions[1].copy["step"] == step
    u = undo_run(j.run_id, runs, library_root=lib)
    assert u.status == UNDONE
    assert _contents(_files(dl)) == before  # both originals back where they were
    assert not (lib / "House" / "Ana Sol - First.mp3").exists() and not (lib / "Amapiano" / "Ana Sol - Second.mp3").exists()
    assert not [n for n in os.listdir(lib / "Amapiano") if n.startswith(".librarian")]
    assert (j.run_dir / "undone" / "House" / "Ana Sol - First.mp3").exists()


def test_a_crash_mid_copy_leaves_a_temp_that_undo_removes(lib, dl, holding, runs, monkeypatch):
    pairs = _pairs(lib, dl)[:1]

    def half(src, tmp):
        tmp.write_bytes(src.read_bytes()[:10])
        raise Crash()

    monkeypatch.setattr(engine, "_copy_to_temp", half)
    with pytest.raises(Crash):
        apply_plan(_plan(lib, holding, pairs), runs)
    j = list_runs(runs)[0]
    tmp = Path(j.actions[0].copy["tmp"])
    assert tmp.exists() and pairs[0][0].exists()
    undo_run(j.run_id, runs, library_root=lib)
    assert not tmp.exists() and pairs[0][0].exists() and not pairs[0][1].exists()
    assert (j.run_dir / "undone" / "House" / "unfinished copy of Ana Sol - First.mp3.part").read_bytes() \
        == pairs[0][0].read_bytes()[:10]


def test_undo_with_the_originals_place_taken_keeps_it_in_holding(lib, dl, holding, runs):
    pairs = _pairs(lib, dl)
    j = apply_plan(_plan(lib, holding, pairs), runs)
    make_file(pairs[0][0], b"a new download with the same name")
    u = undo_run(j.run_id, runs, library_root=lib)
    assert pairs[0][0].read_bytes() == b"a new download with the same name"
    assert (holding / j.run_id / pairs[0][0].name).exists() and pairs[0][1].exists()  # both stay as they are
    assert any("another file is now at its old place" in n for n in u.undo_notes)
    assert pairs[1][0].exists() and not pairs[1][1].exists()  # the other file went back
    assert u.actions[0].status == DONE and u.actions[1].status == REVERTED


# --- preflight -------------------------------------------------------------------------------
def test_preflight_refuses_and_changes_nothing(tmp_path, lib, dl, holding, runs, monkeypatch):
    src, dest = _pairs(lib, dl)[0]

    def refused(pairs, match, *, root=lib, hold=holding):
        before = _files(tmp_path)
        with pytest.raises(EngineError, match=match):
            apply_plan(Plan(library_root=root, actions=[Action(COPY_IN, s, d, "x", holding=hold) for s, d in pairs]),
                       runs)
        assert _files(tmp_path) == before and list_runs(runs) == []

    refused([(dl / "Missing.mp3", lib / "House" / "Missing.mp3")], "no longer at")
    (dl / "A Folder.mp3").mkdir()
    refused([(dl / "A Folder.mp3", lib / "House" / "A Folder.mp3")], "not a plain file")
    os.symlink(src, dl / "Link.mp3")
    refused([(dl / "Link.mp3", lib / "House" / "Link.mp3")], "not a plain file")
    refused([(src, lib / "House" / "Old Tune.mp3")], "already at")
    refused([(src, tmp_path / "Outside" / "x.mp3")], "outside your library")
    refused([(src, dest)], "holding folder .* cannot be reached", hold=Path("/Volumes/LibrarianTestNoSuchDrive/Holding"))
    refused([(src, dest)], "inside your library", hold=lib / "Holding")
    refused([(src, tmp_path / "Away" / "House" / "x.mp3")], "Plug in the drive", root=tmp_path / "Away")
    monkeypatch.setattr(engine, "_is_cloud_only", lambda st: True)
    refused([(src, dest)], "in iCloud")


# --- with Rekordbox ----------------------------------------------------------------------------
@pytest.fixture
def live(tmp_path: Path, dl: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    first = dl / "Ana Sol - First.mp3"
    add_track(db, "1", str(first))
    add_track(db, "2", nfd(str(first)).replace("Downloads", "DOWNLOADS"))  # a doubled file: NFD, folder case
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    return db


def _rows(live: Path) -> dict:
    with rb_db.snapshot(live) as snap:
        return {cid: (fp, size, g) for cid, fp, size, g in
                snap.query("SELECT ID, FolderPath, FileSize, GenreID FROM djmdContent")}


def _entries(live: Path) -> list:
    with rb_db.snapshot(live) as snap:
        return snap.query("SELECT ContentID, TrackNo FROM djmdSongPlaylist WHERE PlaylistID = ? ORDER BY TrackNo",
                          (HOUSE_PLAYLIST,))


def _rb_plan(lib, dl, holding) -> Plan:
    pairs = _pairs(lib, dl)
    new_src, new_dest = pairs[1]
    edits = [edit_to_dict(e) for e in (
        AddTrack(str(new_dest), source=str(new_src)), SetGenre("Amapiano", track_path=str(new_dest)),
        AddToPlaylist(track_path=str(new_dest), playlist_id=HOUSE_PLAYLIST))]
    return _plan(lib, holding, pairs, rekordbox_db=True, rb_edits=edits)


def test_relinks_follow_a_copy_in_to_both_rows_and_a_new_file_gets_its_row(lib, dl, holding, runs, live):
    plan = _rb_plan(lib, dl, holding)
    pairs = _pairs(lib, dl)
    # The rehearsal reads the source: the destination does not exist yet.
    rehearsed = rb_run.preview(plan, live)
    add = next(r for r in rehearsed if r["type"] == "track_add")
    assert add["path"] == str(pairs[1][1]) and add["source"] == str(pairs[1][0]) and not pairs[1][1].exists()
    j = apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())
    assert j.status == APPLIED and j.rekordbox_db["outcome"] == "swapped"
    rows = _rows(live)
    assert rows["1"][0] == rows["2"][0] == str(pairs[0][1])  # both rows of the doubled file followed it
    created = next(r for r in j.rekordbox_db["edits"] if r["type"] == "track_add")["track_id"]
    fp, size, genre = rows[created]
    assert fp == str(pairs[1][1]) and size == pairs[1][1].stat().st_size  # the committed row: the final path
    with rb_db.snapshot(live) as snap:
        assert snap.query("SELECT Name FROM djmdGenre WHERE ID = ?", (genre,)) == [("Amapiano",)]
    assert _entries(live) == [("1", 1), (created, 2)]  # at the end of its genre playlist


def test_undo_points_a_created_row_back_at_the_original_and_removes_its_place(lib, dl, holding, runs, live):
    pairs = _pairs(lib, dl)
    j = apply_plan(_rb_plan(lib, dl, holding), runs, rb_live=live, rb_probes=fake_probes())
    created = next(r for r in j.rekordbox_db["edits"] if r["type"] == "track_add")["track_id"]
    u = undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert u.status == UNDONE and u.rekordbox_db["undos"][-1]["outcome"] == "swapped"
    rows = _rows(live)
    assert rows[created][0] == str(pairs[1][0])  # pointed back at the original's restored place (W13)
    assert rb_db.fold(rows["1"][0]) == rb_db.fold(rows["2"][0]) == rb_db.fold(str(pairs[0][0]))
    assert _entries(live) == [("1", 1)]  # its added playlist place is removed
    assert all(s.exists() and not d.exists() for s, d in pairs)
    assert (j.run_dir / "undone" / "Amapiano" / "Ana Sol - Second.mp3").exists()


def test_undo_with_rekordbox_keeps_a_file_whose_old_place_is_taken(lib, dl, holding, runs, live):
    pairs = _pairs(lib, dl)
    j = apply_plan(_rb_plan(lib, dl, holding), runs, rb_live=live, rb_probes=fake_probes())
    make_file(pairs[0][0], b"a new download with the same name")
    u = undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    rows = _rows(live)
    assert rows["1"][0] == rows["2"][0] == str(pairs[0][1])  # rows stay with the library copy: no dead path
    assert pairs[0][1].exists() and (holding / j.run_id / pairs[0][0].name).exists()
    assert any("another file is now at its old place" in n for n in u.undo_notes)
    assert pairs[1][0].exists() and not pairs[1][1].exists()


def test_a_crash_in_a_rekordbox_run_is_settled_and_undone(lib, dl, holding, runs, live, monkeypatch):
    pairs = _pairs(lib, dl)
    before_hash = rb_db.sha256_file(live)
    real = engine.write_journal

    def crash_after_holding(journal):
        real(journal)
        c = journal.actions[1].copy
        if c is not None and c.get("step") == "holding":
            raise Crash()

    monkeypatch.setattr(engine, "write_journal", crash_after_holding)
    with pytest.raises(Crash):
        apply_plan(_rb_plan(lib, dl, holding), runs, rb_live=live, rb_probes=fake_probes())
    monkeypatch.setattr(engine, "write_journal", real)
    assert rb_db.sha256_file(live) == before_hash
    j = list_runs(runs)[0]
    notices: list = []
    undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes(), notices=notices)
    assert any("Nothing was swapped" in n for n in notices)
    assert all(s.exists() and not d.exists() for s, d in pairs) and rb_db.sha256_file(live) == before_hash


def test_track_add_with_a_source_only_for_a_copy_in(lib, dl, holding, runs, live):
    pairs = _pairs(lib, dl)
    plan = _plan(lib, holding, pairs, rekordbox_db=True,
                 rb_edits=[edit_to_dict(AddTrack(str(pairs[1][1])))])
    with pytest.raises(EngineError, match="must name the file this run copies in"):
        apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())
    make_file(lib / "House" / "Placed.mp3", b"placed")
    plan = Plan(library_root=lib, actions=[], rekordbox_db=True,
                rb_edits=[edit_to_dict(AddTrack(str(lib / "House" / "Placed.mp3"), source=str(pairs[0][0])))])
    with pytest.raises(EngineError, match="only for a file this run copies in"):
        apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())
    assert pairs[1][0].exists() and not pairs[1][1].exists()


def test_guard_refusal_files_nothing(lib, dl, holding, runs, live):
    before = _files(dl.parent)
    with pytest.raises(EngineError, match="Quit Rekordbox"):
        apply_plan(_rb_plan(lib, dl, holding), runs, rb_live=live, rb_probes=fake_probes(processes=["rekordbox"]))
    assert _files(dl.parent) == before and not (lib / "Amapiano" / "Ana Sol - Second.mp3").exists()


FIXTURE = Path(os.environ.get("LIBRARIAN_RB_FIXTURE", "/nonexistent"))


@pytest.mark.skipif(not FIXTURE.is_file(), reason="LIBRARIAN_RB_FIXTURE not set")
def test_copy_in_and_undo_on_a_copy_of_the_real_database(tmp_path, lib, dl, holding, runs):
    """A made-up file filed into a copy of the real database: one row more with the final
    path, then pointed back at the original by the undo. No value from the copy is read
    out beyond counts and the made-up row."""
    live = tmp_path / "real" / "master.db"
    live.parent.mkdir()
    shutil.copyfile(FIXTURE, live)
    os.chmod(live, 0o644)
    src, dest = _pairs(lib, dl)[1]
    plan = _plan(lib, holding, [(src, dest)], rekordbox_db=True,
                 rb_edits=[edit_to_dict(AddTrack(str(dest), source=str(src)))])

    def count() -> int:
        with rb_db.snapshot(live) as snap:
            return snap.query("SELECT count(*) FROM djmdContent")[0][0]

    n = count()
    j = apply_plan(plan, runs, rb_live=live, rb_probes=fake_probes())
    cid = j.rekordbox_db["edits"][-1]["track_id"]
    assert count() == n + 1
    with rb_db.snapshot(live) as snap:
        assert snap.query("SELECT FolderPath FROM djmdContent WHERE ID = ?", (cid,)) == [(str(dest),)]
    undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    with rb_db.snapshot(live) as snap:
        assert snap.query("SELECT FolderPath FROM djmdContent WHERE ID = ?", (cid,)) == [(str(src),)]
    assert src.exists() and not dest.exists()




def test_undone_copies_stay_on_the_library_drive_when_the_runs_folder_is_elsewhere(lib, dl, holding, runs,
                                                                                   monkeypatch):
    pairs = _pairs(lib, dl)[:1]
    j = apply_plan(_plan(lib, holding, pairs), runs)
    real = engine._same_device
    monkeypatch.setattr(engine, "_same_device", lambda a, b: False if str(b).startswith(str(runs)) else real(a, b))
    undo_run(j.run_id, runs, library_root=lib)
    assert (lib / ".librarian-undone" / j.run_id / "House" / "Ana Sol - First.mp3").exists()
    assert pairs[0][0].exists() and not pairs[0][1].exists()


# --- an undo that dies partway (W10, W13: the next undo finishes it) -------------------------
@pytest.mark.parametrize("n", range(1, 21))
def test_an_undo_that_dies_at_any_journal_write_is_finished_by_the_next(lib, dl, holding, runs, live,
                                                                        monkeypatch, n):
    pairs = _pairs(lib, dl)
    j = apply_plan(_rb_plan(lib, dl, holding), runs, rb_live=live, rb_probes=fake_probes())
    created = next(r for r in j.rekordbox_db["edits"] if r["type"] == "track_add")["track_id"]
    real = engine.write_journal
    count = {"n": 0}

    def dies_at_n(journal):
        count["n"] += 1
        real(journal)
        if count["n"] == n:
            raise Crash()

    monkeypatch.setattr(engine, "write_journal", dies_at_n)
    monkeypatch.setattr(rb_run, "write_journal", dies_at_n)
    try:
        undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    except (Crash, engine.DbSwapError):  # (the swap turns a death inside it into DbSwapError)
        pass
    monkeypatch.setattr(engine, "write_journal", real)
    monkeypatch.setattr(rb_run, "write_journal", real)
    for _ in range(2):
        try:
            undo_run(j.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
        except EngineError as exc:
            assert "already been undone" in str(exc)
    assert load_journal(j.run_dir).status == UNDONE
    assert all(s.exists() and not d.exists() for s, d in pairs)
    rows = _rows(live)
    assert rb_db.fold(rows["1"][0]) == rb_db.fold(rows["2"][0]) == rb_db.fold(str(pairs[0][0]))
    assert rows[created][0] == str(pairs[1][0])
    assert _entries(live) == [("1", 1)]


def test_the_drive_going_away_mid_run_is_a_partial_apply_not_a_raw_error(lib, dl, holding, runs, live,
                                                                         monkeypatch):
    """The runs folder is on the library's drive: when that drive goes away mid-run every
    journal write fails. The caller still gets a PartialApplyError (Undo), never a bare OSError."""
    real = engine.write_journal
    count = {"n": 0}

    def drive_gone_after_two(journal):
        count["n"] += 1
        if count["n"] > 2:
            raise PermissionError(13, "Permission denied", str(runs))
        real(journal)

    monkeypatch.setattr(engine, "write_journal", drive_gone_after_two)
    with pytest.raises(PartialApplyError) as info:
        apply_plan(_rb_plan(lib, dl, holding), runs, rb_live=live, rb_probes=fake_probes())
    assert isinstance(info.value.__cause__, PermissionError)
    monkeypatch.setattr(engine, "write_journal", real)
    undo_run(info.value.run_id, runs, library_root=lib, rb_live=live, rb_probes=fake_probes())
    assert all(s.exists() and not d.exists() for s, d in _pairs(lib, dl))


def test_a_holding_folder_that_cannot_be_written_is_refused_before_anything_moves(lib, dl, holding, runs):
    holding.mkdir(parents=True)
    os.chmod(holding, 0o555)
    try:
        before = _files(dl.parent)
        with pytest.raises(EngineError, match="cannot be written"):
            apply_plan(_plan(lib, holding, _pairs(lib, dl)), runs)
        assert _files(dl.parent) == before and not (lib / "House" / "Ana Sol - First.mp3").exists()
    finally:
        os.chmod(holding, 0o755)
