"""The Rekordbox writer's core (rb_db), on a database built from the real schema's DDL.

Rulings W2-W8, W11, W14, W16 (version 4). Every test injects fake probes; no test
opens two pyrekordbox databases at once (rb_db refuses a second open).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    GENRES_FOLDER, HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_side_rows, add_track, build_db,
    JsonJournal, fake_probes, listdir, make_file, nfd, sql, table_rows,
)

from librarian import rb_db
from librarian.rb_db import (
    AddToPlaylist, AddTrack, CreatePlaylist, DbRun, RbError, RbNotSwapped, RbRefused, Relink,
    SetGenre,
)

FP = "2733b542f808b6a3"


@pytest.fixture
def live(tmp_path: Path) -> Path:
    """A stand-in for Rekordbox's folder: master.db (WAL) + masterPlaylists6.xml."""
    db = build_db(tmp_path / "live", xml=True)
    add_track(db, "1", str(tmp_path / "lib" / "a.mp3"), genre=HOUSE_GENRE)
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    add_side_rows(db, "1")
    return db


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs" / "run-1"
    d.mkdir(parents=True)
    return d


Journal = JsonJournal


def _run(live: Path, run_dir: Path, **kw) -> DbRun:
    return DbRun(live, run_dir, record=Journal(run_dir / "journal.json"), probes=kw.pop("probes", fake_probes()), **kw)


# --- W3 locate --------------------------------------------------------------------
def test_locate_reads_only_db_path(tmp_path):
    home = tmp_path / "home"
    assert rb_db.locate_db(home) is None  # no options.json: no library
    storage = home / "Library/Application Support/Pioneer/rekordboxAgent/storage"
    storage.mkdir(parents=True)
    db = make_file(tmp_path / "rb" / "master.db")
    (storage / "options.json").write_text(json.dumps(
        {"options": [["db-path", str(db)], ["dp", "not-for-us"]]}))
    assert rb_db.locate_db(home) == db
    db.unlink()
    assert rb_db.locate_db(home) is None  # options.json but no database
    (storage / "options.json").write_text("{broken")
    assert rb_db.locate_db(home) is None


# --- W2 snapshot, W11 fingerprint ---------------------------------------------------------
def test_snapshot_reads_a_private_copy_and_cleans_up(live):
    before = rb_db.sha256_file(live)
    with rb_db.snapshot(live) as snap:
        assert snap.folder != live.parent
        assert snap.query("SELECT count(*) FROM djmdContent")[0][0] == 1
        folder = snap.folder
    assert not folder.exists()
    assert rb_db.sha256_file(live) == before
    assert listdir(live.parent) == ["master.db", "masterPlaylists6.xml"]


def test_snapshot_copies_wal_and_retries_when_live_moves(live, monkeypatch):
    sql(live, "PRAGMA wal_autocheckpoint=0")
    calls = {"n": 0}
    real = rb_db._stat_sig

    def moving(db):
        calls["n"] += 1
        return ("moved", calls["n"]) if calls["n"] <= 2 else real(db)

    monkeypatch.setattr(rb_db, "_stat_sig", moving)
    with rb_db.snapshot(live) as snap:
        assert snap.query("PRAGMA integrity_check")[0][0] == "ok"
    assert calls["n"] >= 4  # first attempt's before/after differed: copied again


def test_fingerprint_of_ddl_database_is_his(live):
    with rb_db.snapshot(live) as snap:  # the plain SQL opener reads only the tool's own copies
        fp, tables, cols = rb_db.fingerprint(snap.query)
    assert (fp, tables, cols) == (FP, 47, 752)
    assert fp in rb_db.KNOWN_FINGERPRINTS


# --- W4 guard: every refusal with fake probes ------------------------------------------
@pytest.mark.parametrize("probes,code", [
    (fake_probes(processes=["rekordbox", "rekordboxAgent"]), "running"),
    (fake_probes(processes=["rekordboxAgent Helper (GPU)"]), "running"),
    (fake_probes(holders=["Finder (12)"]), "held"),
    (fake_probes(side=["master.db-wal"]), "side-files"),
    (fake_probes(free=1000), "space"),
])
def test_guard_refuses_on_live_probes(live, run_dir, probes, code):
    run = _run(live, run_dir, probes=probes)
    with pytest.raises(RbRefused) as e:
        run.prepare()
    assert e.value.code == code
    assert "\n" not in str(e.value) and "delete" not in str(e.value).lower()
    assert listdir(run_dir) == []  # refused before any backup


def test_guard_agent_only_message_says_how_to_end_it(live):
    found = rb_db.live_refusals(live, fake_probes(processes=["rekordboxAgent"]))
    assert "Activity Monitor" in str(found[0])


def test_guard_side_files_probe_ignores_appledouble(live):
    (live.parent / "._master.db-wal").write_bytes(b"x")
    assert rb_db.live_refusals(live, fake_probes()) == []
    (live.parent / "master.db-shm").write_bytes(b"x")
    assert [r.code for r in rb_db.live_refusals(live, fake_probes())] == ["side-files"]


def test_guard_backup_drive_space(live, run_dir):
    probes = fake_probes(free=lambda p: 1 if str(p).startswith(str(run_dir)) else 1 << 50)
    assert [r.code for r in rb_db.live_refusals(live, probes, backup_dir=run_dir)] == ["space"]


def test_guard_unknown_fingerprint_refuses(live, run_dir):
    run = _run(live, run_dir, known_fingerprints={"0000000000000000": "other"})
    with pytest.raises(RbRefused) as e:
        run.prepare()
    assert e.value.code == "format" and "database format" in str(e.value)
    assert run.scratch is None


@pytest.mark.parametrize("statement", [
    "INSERT INTO djmdPlaylist (ID, Name, Attribute, ParentID, Seq, created_at, updated_at) "
    "VALUES ('100000', 'Cloud Library Sync', 0, 'root', 9, 'x', 'x')",
    "UPDATE djmdContent SET rb_local_synced = 1",
    "UPDATE djmdContent SET usn = 5",
])
def test_guard_cloud_sync_tripwire(live, run_dir, statement):
    sql(live, statement)
    with pytest.raises(RbRefused) as e:
        _run(live, run_dir).prepare()
    assert e.value.code == "cloud"


def test_guard_refuses_while_own_pyrekordbox_reader_is_open(live, tmp_path, monkeypatch):
    monkeypatch.setattr(rb_db, "_OPEN_RB", [object()])
    assert [r.code for r in rb_db.live_refusals(live, fake_probes())] == ["own-reader"]


# --- W5 backup, W6 scratch ------------------------------------------------------------------
def test_backup_is_proved_and_scratch_has_no_xml(live, run_dir):
    run = _run(live, run_dir)
    run.prepare()
    s = run.section
    assert s["before_hash"] == rb_db.sha256_file(live) == rb_db.sha256_file(Path(s["backup"]))
    assert Path(s["backup_xml"]).read_bytes() == (live.parent / "masterPlaylists6.xml").read_bytes()
    assert s["fingerprint"] == FP and s["versions"]["rekordbox"] == "7.2.14-test"
    assert listdir(run.scratch.parent) == ["master.db"]
    assert run.scratch.parent.name.startswith(rb_db.SCRATCH_PREFIX)
    run.close()


def test_backup_hash_mismatch_aborts_before_any_change(live, run_dir, monkeypatch):
    real = rb_db._copy_plain

    def torn(src, dst, *, sync=False):
        digest = real(src, dst, sync=sync)
        with open(dst, "r+b") as f:
            f.seek(100)
            f.write(b"\xff")
        return digest

    monkeypatch.setattr(rb_db, "_copy_plain", torn)
    before = rb_db.sha256_file(live)
    run = _run(live, run_dir)
    with pytest.raises(RbRefused) as e:
        run.prepare()
    assert e.value.code == "backup" and run.scratch is None
    assert rb_db.sha256_file(live) == before


def test_backup_refuses_when_runs_drive_missing(live, tmp_path):
    with pytest.raises(RbRefused) as e:
        rb_db.backup(live, tmp_path / "Volumes" / "SSD" / ".librarian-runs" / "r1" / "rekordbox-db")
    assert e.value.code == "no-runs-folder"
    assert not (tmp_path / "Volumes").exists()


def test_pyrekordbox_opens_only_scratch_and_one_at_a_time(live, run_dir):
    with pytest.raises(RbError, match="scratch"):
        with rb_db._rb_open(live):  # the stand-in live folder has its XML beside it
            pass
    run = _run(live, run_dir)
    run.prepare()
    with rb_db._rb_open(run.scratch):
        with pytest.raises(RbError, match="second"):
            with rb_db._rb_open(run.scratch):
                pass
    assert rb_db._OPEN_RB == []
    run.close()


# --- W14 edits ----------------------------------------------------------------------------
def _applied(live, run_dir, edits, **kw):
    run = _run(live, run_dir)
    run.prepare()
    records = run.apply(edits, **kw)
    return run, records


def test_edit_types_apply_and_read_back(live, run_dir, tmp_path):
    lib = tmp_path / "lib"
    new = make_file(lib / "new" / "b.mp3")
    moved_to = make_file(lib / "moved" / "a2.mp3")
    edits = [
        Relink(str(lib / "a.mp3"), str(moved_to)),
        AddTrack(str(new)),
        SetGenre("Amapiano", track_path=str(new)),
        CreatePlaylist("Librarian test", GENRES_FOLDER),
        AddToPlaylist(track_id="1", playlist_name="Librarian test", parent_id=GENRES_FOLDER),
        AddToPlaylist(track_path=str(new), playlist_name="Librarian test", parent_id=GENRES_FOLDER),
        AddToPlaylist(track_id="1", playlist_id=HOUSE_PLAYLIST),  # already there: skipped
    ]
    run, recs = _applied(live, run_dir, edits)
    assert [r["type"] for r in recs] == ["relink", "track_add", "genre", "playlist_create",
                                         "playlist_add", "playlist_add", "playlist_add"]
    assert recs[0]["rows"][0]["old_folder_path"] == str(lib / "a.mp3")
    assert recs[2]["genre_created"] and recs[3]["created"] and recs[6]["skipped"]
    assert [recs[4]["track_no"], recs[5]["track_no"]] == [1, 2]
    after = run.verify(moved=[(str(lib / "a.mp3"), str(moved_to))])
    assert after["tracks"] == 2 and after["entries"] == 3
    with rb_db.reader(run.scratch) as q:
        row = q("SELECT Title, FileNameS, DJPlayCount, Rating, ColorID, KeyID, ExtInfo, DeliveryControl "
                "FROM djmdContent WHERE ID = ?", (recs[1]["track_id"],))[0]
        assert row == ("b", "", 0, 0, "0", "0", "null", "on")
        pl = q("SELECT Seq, ParentID FROM djmdPlaylist WHERE ID = ?", (recs[3]["playlist_id"],))[0]
        assert pl == (2, GENRES_FOLDER)  # appended at the end of its folder
        assert q("SELECT FileNameL FROM djmdContent WHERE ID = '1'")[0][0] == "a2.mp3"
    assert run.section["edits"] == recs and run.section["after_hash"]
    run.close()


def test_rehearsal_rolls_back(live, run_dir, tmp_path):
    new = make_file(tmp_path / "lib" / "b.mp3")
    run = _run(live, run_dir)
    run.prepare()
    before = rb_db.sha256_file(run.scratch)
    recs = run.apply([AddTrack(str(new)), CreatePlaylist("X")], commit=False)
    assert len(recs) == 2 and run.section["edits"] == []
    assert rb_db.sha256_file(run.scratch) == before
    assert listdir(run.scratch.parent) == ["master.db"]
    run.close()


def test_create_playlist_returns_existing(live, run_dir):
    run, recs = _applied(live, run_dir, [CreatePlaylist("House", GENRES_FOLDER)])
    assert recs[0] == {"type": "playlist_create", "playlist_id": HOUSE_PLAYLIST, "parent_id": GENRES_FOLDER,
                       "name": "House", "created": False}
    run.close()


def test_genre_by_exact_name_no_case_folding(live, run_dir, tmp_path):
    add_track(live, "2", str(tmp_path / "lib" / "b.mp3"))
    run, recs = _applied(live, run_dir, [SetGenre("house", track_id="1"), SetGenre("House", track_id="2")])
    assert recs[0]["genre_created"] and recs[0]["new_genre_id"] != HOUSE_GENRE
    assert not recs[1]["genre_created"] and recs[1]["new_genre_id"] == HOUSE_GENRE
    with pytest.raises(RbError, match="twice"):
        run.apply([SetGenre("A", track_id="2"), SetGenre("B", track_id="2")], commit=False)
    run.close()


def test_add_track_refusals(live, run_dir, tmp_path):
    run = _run(live, run_dir)
    run.prepare()
    for edit, msg in [
        (AddTrack(str(make_file(tmp_path / "lib" / "x.ogg"))), "Only mp3"),
        (AddTrack(str(tmp_path / "lib" / "missing.mp3")), "final place"),
        (AddTrack(str(tmp_path / "LIB" / "A.MP3")), "already exists"),  # NFC + case folded
    ]:
        with pytest.raises(RbError, match=msg):
            run.apply([edit], commit=False)
    run.close()


def test_relink_reaches_every_row_of_a_doubled_file(live, run_dir, tmp_path):
    """Both rows of an identical pair, an NFC/NFD pair and a folder-case pair."""
    lib = tmp_path / "lib"
    add_track(live, "2", str(lib / "a.mp3"))                       # identical path
    add_track(live, "3", nfd(str(lib / "Beyoncé.mp3")))           # NFD ...
    add_track(live, "4", str(lib / "Beyoncé.mp3"))                 # ... and NFC
    add_track(live, "5", str(lib / "House" / "c.mp3"))
    add_track(live, "6", str(lib / "house" / "c.mp3"))             # folder differs only in case
    dests = [make_file(lib / "m" / n) for n in ("a.mp3", "Beyoncé.mp3", "c.mp3")]
    srcs = [lib / "a.mp3", lib / "Beyoncé.mp3", lib / "HOUSE" / "c.mp3"]
    run, recs = _applied(live, run_dir, [Relink(str(s), str(d)) for s, d in zip(srcs, dests)])
    assert [sorted(r["id"] for r in rec["rows"]) for rec in recs] == [["1", "2"], ["3", "4"], ["5", "6"]]
    run.verify(moved=list(zip(map(str, srcs), map(str, dests))))
    with rb_db.reader(run.scratch) as q:
        paths = dict(q("SELECT ID, FolderPath FROM djmdContent"))
    assert paths["3"] == paths["4"] == str(dests[1])  # written in NFC
    run.close()


def test_relink_ignores_stale_filesize(live, run_dir, tmp_path):
    sql(live, "UPDATE djmdContent SET FileSize = 999999 WHERE ID = '1'")
    dest = make_file(tmp_path / "lib" / "m" / "a.mp3", b"twelve bytes")
    run, recs = _applied(live, run_dir, [Relink(str(tmp_path / "lib" / "a.mp3"), str(dest))])
    assert [r["id"] for r in recs[0]["rows"]] == ["1"]
    run.close()


def test_relink_refuses_onto_a_path_a_row_already_has(live, run_dir, tmp_path):
    add_track(live, "2", str(tmp_path / "lib" / "b.mp3"))
    run = _run(live, run_dir)
    run.prepare()
    with pytest.raises(RbError, match="already points"):
        run.apply([Relink(str(tmp_path / "lib" / "a.mp3"), str(tmp_path / "lib" / "B.mp3"))])
    run.close()


def test_cues_mytags_history_unchanged_by_every_edit_type(live, run_dir, tmp_path):
    new = make_file(tmp_path / "lib" / "b.mp3")
    dest = make_file(tmp_path / "lib" / "m" / "a.mp3")
    edits = [Relink(str(tmp_path / "lib" / "a.mp3"), str(dest)), AddTrack(str(new)),
             SetGenre("Gqom", track_id="1"), CreatePlaylist("Set"),
             AddToPlaylist(track_id="1", playlist_name="Set")]
    side = {t: table_rows(live, t) for t in ("djmdCue", "djmdSongMyTag", "djmdSongHistory")}
    run, _ = _applied(live, run_dir, edits)
    for t, rows in side.items():
        assert table_rows(run.scratch, t) == rows
    run.close()


def test_edit_dicts_round_trip():
    for e in [Relink("/a", "/b"), SetGenre("G", track_id="1"), AddToPlaylist(track_id="1", playlist_id="2"),
              CreatePlaylist("P", "5"), AddTrack("/c.mp3", "T")]:
        assert rb_db.edit_from_dict(json.loads(json.dumps(rb_db.edit_to_dict(e)))) == e


# --- W8 verify and swap ---------------------------------------------------------------------
def test_verify_catches_dead_paths_missing_files_and_counts(live, run_dir, tmp_path):
    lib = tmp_path / "lib"
    run, recs = _applied(live, run_dir, [Relink(str(lib / "a.mp3"), str(lib / "m" / "a.mp3"))])
    with pytest.raises(RbNotSwapped, match="does not exist on disk"):
        run.verify()
    make_file(lib / "m" / "a.mp3")
    run.verify(moved=[(str(lib / "a.mp3"), str(lib / "m" / "a.mp3"))])
    with pytest.raises(RbNotSwapped, match="still points"):  # some other file moved away under a row
        add_track(run.scratch, "9", str(lib / "z.mp3"))
        run.verify(moved=[(str(lib / "Z.mp3"), str(lib / "y.mp3"))])
    with pytest.raises(RbNotSwapped, match="tracks: expected"):
        run.verify()
    run.close()


def test_verify_skips_case_only_moves_in_the_dead_path_check(live, run_dir, tmp_path):
    lib = tmp_path / "lib"
    dest = make_file(lib / "A.mp3")
    run, _ = _applied(live, run_dir, [Relink(str(lib / "a.mp3"), str(dest))])
    run.verify(moved=[(str(lib / "a.mp3"), str(dest))])
    run.close()


def test_full_run_swaps_and_never_touches_the_xml(live, run_dir, tmp_path):
    xml = live.parent / "masterPlaylists6.xml"
    xml_bytes, mode = xml.read_bytes(), os.stat(live).st_mode
    src, dest = tmp_path / "lib" / "a.mp3", make_file(tmp_path / "lib" / "m" / "a.mp3")
    run = _run(live, run_dir)
    run.prepare()
    run.apply([Relink(str(src), str(dest)), CreatePlaylist("Librarian test")])
    run.verify(moved=[(str(src), str(dest))])
    assert run.swap() == []
    section = Journal(run_dir / "journal.json").load()
    assert section["outcome"] == "swapped" and section["temp_file"] is None
    assert rb_db.sha256_file(live) == section["after_hash"] != section["before_hash"]
    assert xml.read_bytes() == xml_bytes and os.stat(live).st_mode == mode
    assert listdir(live.parent) == ["master.db", "masterPlaylists6.xml"]
    with rb_db.snapshot(live) as snap:
        assert snap.query("SELECT FolderPath FROM djmdContent WHERE ID = '1'")[0][0] == str(dest)
    run.close()


def test_live_hash_changed_before_swap_aborts_and_removes_temp(live, run_dir, tmp_path):
    run = _run(live, run_dir)
    run.prepare()
    run.apply([CreatePlaylist("X")])
    run.verify()
    sql(live, "UPDATE djmdContent SET DJPlayCount = 7 WHERE ID = '1'")  # Rekordbox wrote meanwhile
    changed = rb_db.sha256_file(live)
    with pytest.raises(RbNotSwapped, match="Press Undo"):
        run.swap()
    assert rb_db.sha256_file(live) == changed
    assert not [n for n in listdir(live.parent) if n.startswith(rb_db.SWAP_TMP_PREFIX)]
    assert Journal(run_dir / "journal.json").load()["outcome"] == "not swapped"
    run.close()


def test_final_guard_refusal_aborts_swap(live, run_dir):
    calls = {"n": 0}

    def procs():
        calls["n"] += 1
        return [] if calls["n"] == 1 else ["rekordbox"]

    probes = fake_probes()
    probes.processes = procs
    run = _run(live, run_dir, probes=probes)
    run.prepare()
    run.apply([CreatePlaylist("X")])
    before = rb_db.sha256_file(live)
    with pytest.raises(RbNotSwapped, match="still running"):
        run.swap()
    assert rb_db.sha256_file(live) == before
    run.close()


def test_rekordbox_appearing_after_swap_is_recorded(live, run_dir):
    calls = {"n": 0}

    def procs():
        calls["n"] += 1
        return [] if calls["n"] <= 2 else ["rekordbox"]

    probes = fake_probes()
    probes.processes = procs
    run = _run(live, run_dir, probes=probes)
    run.prepare()
    run.apply([CreatePlaylist("X")])
    warnings = run.swap()
    assert warnings and "Quit Rekordbox without changing anything" in warnings[0]
    section = Journal(run_dir / "journal.json").load()
    assert section["outcome"] == "swapped" and section["post_swap"]
    run.close()


def test_journal_section_is_json_and_durable(live, run_dir):
    run = _run(live, run_dir)
    run.prepare()
    run.apply([CreatePlaylist("X")])
    j = Journal(run_dir / "journal.json")
    loaded = j.load()
    assert loaded == json.loads(json.dumps(run.section))
    for key in ("versions", "fingerprint", "backup", "before_hash", "after_hash", "edits"):
        assert loaded[key]
    assert not [n for n in listdir(run_dir) if n.endswith(".tmp")]
    run.close()


def test_commit_refuses_a_path_that_is_not_scratch(live, run_dir):
    class Fake:
        _librarian_path = live
        playlist_xml = None

    with pytest.raises(RbError, match="commit refused"):
        rb_db._commit(Fake())


def test_failure_at_the_swap_is_a_distinct_error(live, run_dir):
    journal = Journal(run_dir / "journal.json")

    def record(section):
        if section["outcome"] == "swapped":
            raise OSError("runs drive unplugged")
        journal(section)

    run = DbRun(live, run_dir, record=record, probes=fake_probes())
    run.prepare()
    run.apply([CreatePlaylist("X")])
    with pytest.raises(rb_db.RbSwapError, match="Do not press Undo"):
        run.swap()
    assert not isinstance(rb_db.RbSwapError("x"), RbNotSwapped)
    assert rb_db.sha256_file(live) == journal.load()["after_hash"]  # settled later by hashes
    run.close()


def test_real_probes_on_a_temp_file(tmp_path):
    from librarian import rb_probes

    db = make_file(tmp_path / "master.db")
    make_file(tmp_path / "master.db-wal")
    make_file(tmp_path / "._master.db-shm")
    assert rb_probes.side_files(db) == ["master.db-wal"]
    assert rb_probes.free_bytes(tmp_path / "missing" / "deeper") > 0
    assert isinstance(rb_probes.rekordbox_processes(), list)
    with open(db, "rb"):
        held = rb_probes.holders([db])
    assert any(f"({os.getpid()})" in h for h in held)


def test_verify_dead_path_check_compares_real_places(live, run_dir, tmp_path):
    """A row left at a moved file's old place is caught however the move spells that
    place (a symlinked folder, a '..'): the check does not share the relink's spelling."""
    lib = tmp_path / "lib"
    run, _ = _applied(live, run_dir, [CreatePlaylist("Librarian test")])
    link = tmp_path / "DJ"
    os.symlink(lib, link)
    make_file(lib / "m" / "a.mp3")  # row 1 still points at lib/a.mp3, which is gone
    for spelled in (link / "a.mp3", Path(str(tmp_path / "live" / ".." / "lib" / "a.mp3"))):
        with pytest.raises(RbNotSwapped, match="still points"):
            run.verify(moved=[(str(spelled), str(link / "m" / "a.mp3"))])
    run.close()


def test_a_kill_while_the_temp_file_is_written_leaves_it_journaled(live, run_dir, monkeypatch):
    """W10 first bullet: the temp file's name is in the journal before a byte of it is
    written, so settling after a kill in that window removes it (no orphan copy of the
    library is left beside it)."""
    from librarian import rb_undo

    run, _ = _applied(live, run_dir, [CreatePlaylist("Librarian test")])
    run.verify()

    class Killed(BaseException):
        pass

    seen = {}
    real_copy = rb_db._copy_plain

    def copy_then_die(src, dst, *, sync=False):
        if not Path(dst).name.startswith(rb_db.SWAP_TMP_PREFIX):
            return real_copy(src, dst, sync=sync)
        seen["journal"] = Journal(run_dir / "journal.json").load()  # as the dead process left it
        Path(dst).write_bytes(Path(src).read_bytes()[:4096])  # half written
        seen["tmp"] = Path(dst)
        raise Killed()

    monkeypatch.setattr(rb_db, "_copy_plain", copy_then_die)
    with pytest.raises(Killed):
        run.swap()
    monkeypatch.undo()
    seen["tmp"].write_bytes(b"half")  # a real kill runs no clean-up: the file stays
    section = seen["journal"]
    assert section["outcome"] is None
    s = rb_undo.settle_interrupted(section, live)
    assert s.outcome == "not swapped" and s.removed_temp == str(seen["tmp"])
    assert listdir(live.parent) == ["master.db", "masterPlaylists6.xml"]
    run.close()


def test_test_cleanup_removes_only_this_processs_scratch_copies(live, run_dir):
    """The suite's clean-up must not delete a scratch copy another process is using."""
    import tempfile

    from rb_testdb import scratch_cleanup

    with scratch_cleanup():
        other = Path(tempfile.mkdtemp(prefix=rb_db.SCRATCH_PREFIX))  # another process's run
        run = _run(live, run_dir)
        run.prepare()  # this test's own, never closed
        mine = run.scratch.parent
    try:
        assert other.is_dir() and not mine.exists()
    finally:
        other.rmdir()


# --- gate step 2, should-fix 3: a snapshot that cannot be opened leaves nothing behind -------------
@pytest.mark.parametrize("what", ["not-a-database", "plain-sqlite-garbage", "missing"])
def test_a_snapshot_that_cannot_be_opened_removes_its_copy_and_says_so(tmp_path, monkeypatch, what):
    import tempfile

    bad = tmp_path / "rb" / "master.db"
    bad.parent.mkdir()
    if what == "not-a-database":
        bad.write_bytes(os.urandom(64 * 1024))
    elif what == "plain-sqlite-garbage":
        bad.write_bytes(b"SQLite format 3\x00" + os.urandom(64 * 1024))
    made, real = [], tempfile.mkdtemp
    monkeypatch.setattr(rb_db.tempfile, "mkdtemp",
                        lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    with pytest.raises(rb_db.RbError, match="Could not take a clean copy of your Rekordbox library"):
        rb_db.snapshot(bad)
    assert made and not [d for d in made if os.path.exists(d)]


# --- gate step 2, should-fix 5: stale working copies ------------------------------------------------
def test_a_database_run_removes_only_its_own_stale_working_copies(live, run_dir, tmp_path, monkeypatch):
    """At the start of a database run or undo, scratch and snapshot folders this tool
    made (its name prefixes, in its own temp folder) and more than a day old go;
    a fresh one, a foreign one and one elsewhere stay."""
    import time

    tmp = tmp_path / "own-tmp"
    tmp.mkdir()
    monkeypatch.setattr(rb_db.tempfile, "tempdir", str(tmp))
    old = time.time() - 2 * 86400

    def folder(path: Path, *, stale: bool) -> Path:
        make_file(path / "master.db", b"copy")
        if stale:
            os.utime(path / "master.db", (old, old))
            os.utime(path, (old, old))
        return path

    stale = [folder(tmp / f"{rb_db.SCRATCH_PREFIX}old1", stale=True),
             folder(tmp / f"{rb_db.SNAP_PREFIX}old2", stale=True)]
    keep = [folder(tmp / f"{rb_db.SCRATCH_PREFIX}fresh", stale=False),
            folder(tmp / f"{rb_db.SNAP_PREFIX}fresh", stale=False),
            folder(tmp / "someone-elses-old-folder", stale=True),
            folder(tmp_path / "elsewhere" / f"{rb_db.SCRATCH_PREFIX}old3", stale=True)]
    make_file(tmp / f"{rb_db.SCRATCH_PREFIX}a-file-not-a-folder", b"x")
    os.utime(tmp / f"{rb_db.SCRATCH_PREFIX}a-file-not-a-folder", (old, old))
    run = _run(live, run_dir)
    run.prepare()
    try:
        assert not any(p.exists() for p in stale)
        assert all(p.exists() for p in keep)
        assert (tmp / f"{rb_db.SCRATCH_PREFIX}a-file-not-a-folder").exists()
        assert run.scratch.exists()
    finally:
        run.close()
