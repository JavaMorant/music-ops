"""The window's foundation, without HTTP: settings (G2), Rekordbox facts (G4), the job
runner (G5) and the metadata cache (G6, G13)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import threading
import time
from pathlib import Path

import pytest
from rb_testdb import (  # noqa: F401  (_remove_scratch_folders is an autouse fixture)
    _remove_scratch_folders,
    HOUSE_GENRE, HOUSE_PLAYLIST, add_entry, add_side_rows, add_track, build_db, fake_probes, sql,
)

from librarian import rb_db
from librarian.window import jobs as jobs_mod
from librarian.window import settings as st
from librarian.window.metacache import CLOUD_ONLY, CacheRefused, MetaCache, SF_DATALESS
from librarian.window.rbfacts import FAILED, NONE, READY, RbFacts, key

FIXTURE = Path(os.environ.get("LIBRARIAN_RB_FIXTURE", "/nonexistent"))


# --- settings (G2) ------------------------------------------------------------------------
def test_settings_created_with_defaults_in_a_fresh_home_and_read_back(tmp_path):
    home = tmp_path / "home"
    s, created = st.load_or_create(home)
    assert created
    path = home / "Library" / "Application Support" / "Librarian" / "config.json"
    assert s.path == path and path.is_file()
    data = json.loads(path.read_text())
    assert data == {"version": 1, "library": None, "sources": [str(home / "Downloads")],
                    "holding": str(home / "Music" / "Librarian holding"), "port": 8791,
                    "genre_folder": "DJ Library", "aliases": {},
                    "first_run_passed": False}  # G14: the latch, off until the lead writes true by hand
    again, created2 = st.load_or_create(home)
    assert not created2 and again == s
    assert "DJ" not in path.read_text().split(os.sep)


def test_settings_library_detected_from_rekordbox_tracks(tmp_path):
    paths = [f"/Volumes/SSD/Music/Library/{g}/t{i}.mp3" for g in ("House", "Amapiano", "Garage")
             for i in range(5)] + ["/Users/x/Downloads/one.mp3"]
    assert st.detect_library(paths, Path("/Users/x")) == Path("/Volumes/SSD/Music/Library")
    assert st.detect_library([]) is None
    assert st.detect_library(["/a/x.mp3", "/b/y.mp3"]) is None  # nothing holds more than half
    # one genre holding most tracks is not the library: the folder above it is
    lib = "/Volumes/SSD/Music/Library"
    one_genre = [f"{lib}/House/t{i}.mp3" for i in range(4)] + [f"{lib}/Loose/x.mp3", f"{lib}/Garage/y.mp3"]
    assert st.detect_library(one_genre, Path("/Users/x")) == Path(lib)
    # a flat library (no genre folders) stays where its tracks are
    assert st.detect_library([f"{lib}/t{i}.mp3" for i in range(4)], Path("/Users/x")) == Path(lib)
    # a library whose genres sit one level deeper is still found
    deep = [f"{lib}/{g}/{s_}/t{i}.mp3" for g in ("House", "Garage") for s_ in ("A", "B") for i in range(3)]
    assert st.detect_library(deep, Path("/Users/x")) == Path(lib)
    # a few stragglers beside a folder never move it up, and a drive's root is never chosen
    stragglers = [f"/Volumes/SSD/Music/t{i}.mp3" for i in range(4)] + ["/Volumes/SSD/Other/x.mp3"]
    assert st.detect_library(stragglers, Path("/Users/x")) == Path("/Volumes/SSD/Music")
    assert st.detect_library([f"{lib}/House/t{i}.mp3" for i in range(4)] + [f"{lib}/Loose/x.mp3"],
                             Path("/Users/x")) == Path(f"{lib}/House")
    assert st.detect_library([f"/Volumes/SSD/t{i}.mp3" for i in range(3)] + ["/Volumes/USB/a.mp3"]) is None
    assert st.detect_library([f"/Volumes/SSD/{g}/t.mp3" for g in "ABCD"]) is None  # the drive root
    assert st.detect_library(["/Volumes/SSD/A/t.mp3", "/Volumes/SSD/A/u.mp3", "/Volumes/X/b.mp3"]) \
        == Path("/Volumes/SSD/A")
    s, created = st.load_or_create(tmp_path / "h", detect=lambda: Path("/Volumes/SSD/Music/Library"))
    assert created and s.library == Path("/Volumes/SSD/Music/Library")
    assert st.load(tmp_path / "h").library == Path("/Volumes/SSD/Music/Library")


def test_settings_never_8765_and_a_broken_file_is_left_alone(tmp_path):
    home = tmp_path / "home"
    p = st.settings_path(home)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"library": "/x", "port": 8765}))
    s = st.load(home)
    assert s.port == 8791 and "cannot be used" in s.problem
    p.write_text("{ not json")
    s = st.load(home)
    assert s.library is None and "could not be read" in s.problem
    assert p.read_text() == "{ not json"  # untouched
    s2, created = st.load_or_create(home)
    assert not created and p.read_text() == "{ not json"


def test_no_dj_defaults_in_the_window_code():
    src = Path(st.__file__).parent
    for py in list(src.glob("*.py")) + [src.parent / "webapp" / "app.py"]:
        text = py.read_text()
        assert '"DJ"' not in text and "~/DJ" not in text, py.name
    web = src.parent / "web"
    for page in ("home.html", "runs.html", "nav.js", "pulse.html", "setplan.html"):
        assert "~/DJ" not in (web / page).read_text(), page


# --- Rekordbox facts (G4) ---------------------------------------------------------------------
@pytest.fixture
def live(tmp_path: Path) -> Path:
    db = build_db(tmp_path / "rb", xml=True)
    add_track(db, "1", "/Volumes/SSD/lib/House/Á.mp3", genre=HOUSE_GENRE, plays=4, rating=3)
    add_track(db, "2", "/Volumes/SSD/lib/House/b.mp3", genre=HOUSE_GENRE)
    add_entry(db, HOUSE_PLAYLIST, "1", 1)
    add_side_rows(db, "1")
    return db


def test_facts_from_the_schema_fixture(live):
    before = rb_db.sha256_file(live)
    f = RbFacts(Path("/nonexistent-home"), live=live, probes=fake_probes())
    facts = f.refresh()
    assert f.state == READY and f.reads == 1
    t = facts.tracks[key("/volumes/ssd/LIB/house/" + "Á.mp3")]  # NFD and case folded
    assert (t.id, t.genre, t.plays, t.rating, t.cues, t.playlists) == ("1", "House", 4, 3, 1, 1)
    assert facts.entries[HOUSE_PLAYLIST] == ["1"]
    assert {p.name for p in facts.playlists.values() if not p.folder} == {"House"}
    assert f.knows("/Volumes/SSD/lib/House/b.mp3").id == "2"
    assert f.knows("/Volumes/SSD/lib/House/c.mp3") is None
    st_ = f.status()
    assert st_["tracks"] == 2 and st_["playlists"] == 1 and st_["open"] is False and not st_["stale"]
    assert rb_db.sha256_file(live) == before  # the live file is only copied


def test_facts_snapshot_is_closed_and_refreshes_only_on_change(live, monkeypatch):
    made = []
    real = rb_db.snapshot

    def spy(p, **k):
        s = real(p, **k)
        made.append(s)
        return s

    f = RbFacts(Path("/x"), live=live, probes=fake_probes(), snapshot=spy)
    f.current()
    f.current()
    assert f.reads == 1 and len(made) == 1
    assert made[0]._con is None and not made[0].folder.exists()  # closed and removed
    add_track(live, "3", "/Volumes/SSD/lib/House/new.mp3")  # Rekordbox writes: size/time move
    os.utime(live, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))
    assert f.status()["stale"]
    assert f.knows("/Volumes/SSD/lib/House/new.mp3") is not None
    assert f.reads == 2
    f.refresh()
    assert f.reads == 3


def test_facts_with_no_rekordbox_library(tmp_path):
    f = RbFacts(tmp_path / "empty-home")
    assert f.current() is None and f.knows("/a.mp3") is None
    s = f.status()
    assert s["state"] == NONE and not s["found"] and "No Rekordbox library" in s["message"]


def test_facts_keep_the_old_facts_when_a_copy_fails(live):
    calls = {"n": 0}

    def flaky(p, **k):
        calls["n"] += 1
        if calls["n"] > 1:
            raise rb_db.RbError("it kept changing")
        return rb_db.snapshot(p, **k)

    f = RbFacts(Path("/x"), live=live, probes=fake_probes(), snapshot=flaky)
    f.refresh()
    f.refresh()
    assert f.state == FAILED and "Refresh" in f.message and len(f.facts.tracks) == 2


@pytest.mark.skipif(not FIXTURE.is_file(), reason="LIBRARIAN_RB_FIXTURE not set")
def test_facts_from_a_copy_of_the_real_library(tmp_path):
    copy = tmp_path / "real" / "master.db"
    copy.parent.mkdir()
    shutil.copyfile(FIXTURE, copy)
    os.chmod(copy, stat.S_IRUSR | stat.S_IWUSR)
    before = rb_db.sha256_file(copy)
    f = RbFacts(tmp_path, live=copy, probes=fake_probes())
    facts = f.refresh()
    assert f.state == READY, f.message
    assert len(facts.tracks) > 1000 and len(facts.playlists) > 10
    assert any(t.cues for t in facts.tracks.values()) and any(t.playlists for t in facts.tracks.values())
    assert rb_db.sha256_file(copy) == before
    detected = st.detect_library([t.path for t in facts.tracks.values()], Path.home())
    assert detected is not None  # a folder holds most of his tracks (its name is not printed)


# --- jobs (G5) -------------------------------------------------------------------------------------
def _gate_job(gate: threading.Event, steps: int = 5, nr_at: int | None = None):
    def run(h):
        for i in range(steps):
            h.check_cancel()
            if nr_at is not None and i == nr_at:
                h.point_of_no_return()
            h.progress(i, steps, f"file {i}")
            gate.wait(5)
        h.progress(steps, steps, "Done")
        return {"files": steps}
    return run


def test_job_lifecycle_progress_and_reattach():
    r = jobs_mod.JobRunner()
    gate = threading.Event()
    j = r.start("demo", "A demo", _gate_job(gate))
    for _ in range(100):
        if r.get(j.id).label:
            break
        time.sleep(0.01)
    d = r.current().to_dict()  # a reopened page re-attaches to the running job
    assert d["id"] == j.id and d["state"] == "running" and d["progress"]["total"] == 5
    with pytest.raises(jobs_mod.JobBusy, match="Wait for \"A demo\""):
        r.start("demo", "Another", _gate_job(gate))
    gate.set()
    done = r.wait(j.id)
    assert done.state == jobs_mod.DONE and done.result == {"files": 5}
    assert done.to_dict()["progress"] == {"done": 5, "total": 5, "label": "Done"}
    assert r.current().id == j.id and [x.id for x in r.list()] == [j.id]


def test_job_cancel_between_files_and_no_cancel_after_the_point_of_no_return():
    r = jobs_mod.JobRunner()
    gate = threading.Event()
    j = r.start("demo", "A demo", _gate_job(gate))
    ok, msg = r.cancel(j.id)
    assert ok and "after the current file" in msg
    gate.set()
    assert r.wait(j.id).state == jobs_mod.CANCELLED
    assert r.cancel(j.id) == (False, "That job has already finished.")
    assert r.cancel("nope")[0] is False

    gate2 = threading.Event()
    j2 = r.start("apply", "An apply", _gate_job(gate2, nr_at=0))
    for _ in range(200):
        if not r.get(j2.id).cancellable:
            break
        time.sleep(0.01)
    ok, msg = r.cancel(j2.id)
    assert not ok and msg == jobs_mod.CANNOT_CANCEL
    gate2.set()
    assert r.wait(j2.id).state == jobs_mod.DONE


def test_job_failure_is_a_plain_sentence():
    r = jobs_mod.JobRunner()

    def boom(h):
        raise RuntimeError("The library drive went away. Plug it in and try again.")

    j = r.start("demo", "A demo", boom)
    j = r.wait(j.id)
    assert j.state == jobs_mod.FAILED and j.error.startswith("The library drive went away")


# --- metadata cache (G6, G13) -------------------------------------------------------------------
class _Meta:
    def __init__(self, path):
        self.artist, self.title, self.genre, self.bpm, self.key = "A", "T", "House", None, None
        self.bitrate_kbps, self.lossless, self.length_s = 320, False, 181.5


def test_cache_hit_miss_and_invalidation_by_size_or_time(tmp_path):
    reads = []
    track = tmp_path / "lib" / "a.mp3"
    track.parent.mkdir()
    track.write_bytes(b"x" * 10)
    c = MetaCache(tmp_path / "support" / "cache.sqlite", reader=lambda p: reads.append(p) or _Meta(p))
    first = c.get(track)
    assert first["cached"] is False and first["length_s"] == 181.5 and first["genre"] == "House"
    second = c.get(track)
    assert second["cached"] is True and second["title"] == "T" and len(reads) == 1
    st_ = track.stat()
    os.utime(track, ns=(st_.st_atime_ns, st_.st_mtime_ns + 1_000_000_000))  # time moved
    assert c.get(track)["cached"] is False and len(reads) == 2
    track.write_bytes(b"x" * 11)  # size moved
    os.utime(track, ns=(st_.st_atime_ns, st_.st_mtime_ns + 1_000_000_000))
    assert c.get(track)["cached"] is False and len(reads) == 3
    assert (c.hits, c.misses) == (1, 3)
    assert c.get(tmp_path / "gone.mp3") is None
    c.close()
    again = MetaCache(tmp_path / "support" / "cache.sqlite", reader=lambda p: reads.append(p) or _Meta(p))
    assert again.get(track)["cached"] is True and len(reads) == 3  # it survives a restart
    again.close()
    (tmp_path / "support" / "cache.sqlite").unlink()  # deleting it costs only time
    fresh = MetaCache(tmp_path / "support" / "cache.sqlite", reader=lambda p: reads.append(p) or _Meta(p))
    assert fresh.get(track)["cached"] is False
    fresh.close()


def test_cache_never_reads_a_cloud_only_file(tmp_path, monkeypatch):
    from librarian.window import metacache

    track = tmp_path / "a.mp3"
    track.write_bytes(b"x")
    real = os.lstat

    class Flagged:
        def __init__(self, s):
            self._s = s

        def __getattr__(self, n):
            return SF_DATALESS if n == "st_flags" else getattr(self._s, n)

    monkeypatch.setattr(metacache.os, "lstat", lambda p: Flagged(real(p)))
    c = MetaCache(tmp_path / "c.sqlite", reader=lambda p: pytest.fail("a cloud-only file was read"))
    got = c.get(track)
    assert got["cloud"] is True and got["note"] == CLOUD_ONLY == "in iCloud, not on this Mac"
    c.close()


def test_cache_is_never_kept_inside_the_library(tmp_path):
    with pytest.raises(CacheRefused, match="never kept inside the library"):
        MetaCache(tmp_path / "lib" / ".cache" / "c.sqlite", library=tmp_path / "lib")
