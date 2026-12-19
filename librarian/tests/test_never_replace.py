"""Nothing in the package can replace a file (window rulings, "After the latch builder"): the
two call sites the never-delete test listed as known unsafe now place each file with the
engine's own never-replacing rename (``engine._place_excl``: macOS ``renamex_np`` with
RENAME_EXCL). A file that appears at the destination just before the rename is never
replaced: the move is refused with a sentence and nothing is changed.

Made-up files only, in the test's own folders."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from librarian import engine, ingest
from librarian.webapp import app as webapp_app
from librarian.webapp.app import create_app
from librarian.webapp.state import AppConfig

LOCAL = "http://127.0.0.1"
THEIRS = b"a file that is already there"


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _appears_first(monkeypatch, module, *, bytes_=THEIRS):
    """Just before the module's rename, a file appears at the destination."""
    real = engine._place_excl
    seen = []

    def place(tmp, dest):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(bytes_)
        seen.append(Path(dest))
        return real(tmp, dest)

    monkeypatch.setattr(module, "_place_excl", place)
    return seen


def _write(p: Path, data: bytes) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# --- ingest.apply_ingest ------------------------------------------------------------------------
def _ingest_world(tmp_path: Path):
    lib = tmp_path / "Library"
    drop = tmp_path / "Drop"
    new = _write(drop / "Ana Sol - New One.mp3", b"\xff\xfb" + b"new" * 50)
    dupe = _write(drop / "Ana Sol - Old One.mp3", b"\xff\xfb" + b"old" * 50)
    plan = {"survivors": [{"src": str(new), "dest": str(lib / "House" / new.name), "genre": "House",
                           "leaf": "House", "crates": ["Warm-up"]}],
            "dupes": [{"src": str(dupe), "reason": "already in library"}]}
    return lib, drop, new, dupe, plan


def test_ingest_never_replaces_a_file_that_appears_at_the_destination(tmp_path, monkeypatch):
    lib, drop, new, dupe, plan = _ingest_world(tmp_path)
    seen = _appears_first(monkeypatch, ingest)
    drop_before = _tree(drop)
    out = ingest.apply_ingest(lib, plan)
    assert [p.name for p in seen] == [new.name, dupe.name]
    assert (lib / "House" / new.name).read_bytes() == THEIRS  # never replaced
    assert (lib.parent / "_quarantine" / dupe.name).read_bytes() == THEIRS
    assert _tree(drop) == drop_before  # both stay where they were, bytes and tags unchanged
    assert out["filed"] == 0 and out["quarantined"] == 0
    assert out["crates_updated"] == [] and out["genres_updated"] == []
    assert len(out["not_replaced"]) == 2
    for sentence, f in zip(out["not_replaced"], (new, dupe)):
        assert f.name in sentence and "was not replaced" in sentence and "left where it is" in sentence
    assert not (lib / "_Playlists").exists()  # nothing was filed, so no playlist was written


def test_ingest_still_files_when_the_destination_is_free(tmp_path):
    lib, drop, new, dupe, plan = _ingest_world(tmp_path)
    data_new, data_dupe = new.read_bytes(), dupe.read_bytes()
    out = ingest.apply_ingest(lib, plan)
    assert out["filed"] == 1 and out["quarantined"] == 1 and out["not_replaced"] == []
    assert (lib / "House" / new.name).read_bytes()[:2] == data_new[:2] and not new.exists()
    assert (lib.parent / "_quarantine" / dupe.name).read_bytes() == data_dupe and not dupe.exists()
    assert out["crates_updated"] == ["Warm-up"] and out["genres_updated"] == ["House"]


# --- the old upload handler -------------------------------------------------------------------------
@pytest.fixture
def old_app(tmp_path, first_run_home):
    lib = tmp_path / "Library"
    (lib / "Inbox").mkdir(parents=True)
    cfg = AppConfig(library_root=lib, runs_dir=tmp_path / "runs", allowed_root_bases=[tmp_path])
    return TestClient(create_app(cfg), base_url=LOCAL), lib


def test_the_upload_never_replaces_a_file_that_appears_at_the_destination(old_app, monkeypatch):
    client, lib = old_app
    seen = _appears_first(monkeypatch, webapp_app)
    r = client.post("/api/inbox/upload", files={"files": ("Kaya Mo - Up.mp3", b"\xff\xe3" + bytes(400), "audio/mpeg")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["saved"] == [] and len(d["rejected"]) == 1
    reason = d["rejected"][0]["reason"]
    assert "Kaya Mo - Up.mp3" in reason and "was not replaced" in reason
    assert [p.name for p in seen] == ["Kaya Mo - Up.mp3"]
    assert _tree(lib / "Inbox") == {"Kaya Mo - Up.mp3": THEIRS}  # never replaced, and no temp file left


def test_two_uploads_of_one_name_never_share_a_temp_file_or_replace_each_other(old_app):
    client, lib = old_app
    body = [("files", ("Kaya Mo - Up.mp3", b"\xff\xe3" + b"1" * 400, "audio/mpeg")),
            ("files", ("Kaya Mo - Up.mp3", b"\xff\xe3" + b"2" * 400, "audio/mpeg"))]
    d = client.post("/api/inbox/upload", files=body).json()
    assert [s["name"] for s in d["saved"]] == ["Kaya Mo - Up.mp3", "Kaya Mo - Up (2).mp3"]
    inbox = _tree(lib / "Inbox")
    assert sorted(inbox) == ["Kaya Mo - Up (2).mp3", "Kaya Mo - Up.mp3"]
    assert inbox["Kaya Mo - Up.mp3"].endswith(b"1" * 400) and inbox["Kaya Mo - Up (2).mp3"].endswith(b"2" * 400)


def test_the_engines_rename_refuses_any_file_at_the_destination(tmp_path):
    """The primitive both sites now use: a file at the destination is never replaced."""
    src, dest = _write(tmp_path / "a.mp3", b"mine"), _write(tmp_path / "b.mp3", THEIRS)
    with pytest.raises(engine.EngineError, match="was not replaced"):
        engine._place_excl(src, dest)
    assert src.read_bytes() == b"mine" and dest.read_bytes() == THEIRS
