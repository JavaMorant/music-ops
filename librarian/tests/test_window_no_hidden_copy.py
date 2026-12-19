"""G16 (after the second safety gate): the app makes no hidden second copy of a file it only
moves. A run made by a page copies no cleared or set-aside file into the run's backup
folder: such a file is renamed, never rewritten. A page's run writes a file's bytes only
when it files a new track (COPY-IN). A clearing or a set-aside can never turn into
copy-and-delete across drives. The verified backup of the Rekordbox library stays, and so
does the engine's own default for the command line. Made-up files and a test database."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_clear import _file, _setup
from test_window_newmusic import home, lib, live  # noqa: F401  (fixtures)

from librarian import engine
from librarian.engine import EngineError, apply_plan
from librarian.journal import load_journal
from librarian.model import Action, Plan

AUDIO = {".mp3", ".m4a", ".wav", ".aif", ".aiff", ".flac"}


def _watch_bytes(monkeypatch) -> dict:
    """Every audio file whose bytes a run writes anew: by the copy-in's own copy, or by any
    copy through shutil (the backup's copy2 among them)."""
    seen: dict[str, list] = {"copy_in": [], "shutil": []}
    real_copy_in, real_copyfile = engine._copy_to_temp, shutil.copyfile

    def copy_in(src, tmp):
        seen["copy_in"].append(Path(src).name)
        return real_copy_in(src, tmp)

    def copyfile(src, dst, *a, **k):
        if Path(src).suffix.lower() in AUDIO:
            seen["shutil"].append(Path(src).name)
        return real_copyfile(src, dst, *a, **k)

    monkeypatch.setattr(engine, "_copy_to_temp", copy_in)
    monkeypatch.setattr(shutil, "copyfile", copyfile)
    return seen


def _no_backup_of_files(run_dir: Path) -> None:
    assert not (run_dir / "backup").exists(), sorted(p.name for p in (run_dir / "backup").rglob("*"))
    assert load_journal(run_dir).backup is None
    assert (run_dir / "rekordbox-db" / "master.db").is_file()  # the Rekordbox library's backup stays


def test_clearing_and_filing_copy_only_the_filed_track(tmp_path, home, lib, live, monkeypatch):
    client, ctx, rows, (nd, lift, _sunday) = _setup(tmp_path, home, lib, live)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    client.post(f"/api/newmusic/rows/{rows['nd copy.mp3']['id']}/clear", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    assert p["count"] == 1 and p["clear_count"] == 2
    seen = _watch_bytes(monkeypatch)
    r = _file(client, p["id"])
    assert r["ok"] and r["filed"] == 1 and r["cleared"] == 2
    assert seen == {"copy_in": ["Rio Lane - Harbour.mp3"], "shutil": []}  # the filed track, nothing else
    _no_backup_of_files(ctx.runs_dir() / r["run_id"])
    hold = ctx.settings.holding / r["run_id"]
    assert (hold / nd.name).exists() and (hold / lift.name).exists() and not nd.exists() and not lift.exists()


@pytest.mark.parametrize("kind", ["hold", "quarantine"])
def test_a_clear_or_a_set_aside_never_becomes_copy_and_delete_across_drives(tmp_path, kind, monkeypatch):
    """With the destination on another drive the engine refuses before anything is done:
    nothing copied, the file where it was (never a copy and a delete in place of a move)."""
    lib, dl = tmp_path / "lib", tmp_path / "Downloads"
    (lib / "House").mkdir(parents=True)
    dl.mkdir()
    src = (dl if kind == "hold" else lib / "House") / "song.mp3"
    src.write_bytes(b"ID3" + b"\x00" * 2000)
    if kind == "hold":
        holding = tmp_path / "holding"
        action = Action(kind="hold", src=src, dest=holding / "r1" / "song.mp3", reason="clear", holding=holding)
    else:
        action = Action(kind="quarantine", src=src, dest=lib / "_quarantine" / "House" / "song.mp3", reason="dup")
    seen = _watch_bytes(monkeypatch)
    monkeypatch.setattr(engine, "_same_device", lambda a, b: False)  # as if the destination were on another drive
    with pytest.raises(EngineError):
        apply_plan(Plan(library_root=lib, actions=[action]), tmp_path / "runs", backup=False)
    assert src.read_bytes() == b"ID3" + b"\x00" * 2000 and not action.dest.exists()
    assert seen == {"copy_in": [], "shutil": []}


def test_the_command_line_default_still_backs_up_the_files_a_plan_moves(tmp_path):
    lib = tmp_path / "lib"
    (lib / "House").mkdir(parents=True)
    src = lib / "House" / "song.mp3"
    src.write_bytes(b"ID3" + b"\x01" * 100)
    j = apply_plan(Plan(library_root=lib, actions=[Action(kind="quarantine", src=src,
                                                          dest=lib / "_quarantine" / "House" / "song.mp3",
                                                          reason="dup")]), tmp_path / "runs")
    assert j.backup and j.backup["files"] == 1
    assert (Path(j.backup["dir"]) / "House" / "song.mp3").read_bytes() == b"ID3" + b"\x01" * 100


# --- the words about space (after the second safety gate): no sentence says "freeing" -----------
def test_clearing_says_how_much_is_in_the_holding_folder_and_that_emptying_it_frees_the_space(
        tmp_path, home, lib, live):
    from librarian.window.words import size_words

    client, ctx, rows, (nd, lift, _sunday) = _setup(tmp_path, home, lib, live)
    client.post("/api/newmusic/clear-all", json={"ticked": True})
    p = client.post("/api/newmusic/preview").json()
    size = lift.stat().st_size
    r = _file(client, p["id"])
    assert r["ok"] and r["cleared"] == 1 and r["filed"] == 1
    hold = ctx.settings.holding / r["run_id"]
    total = sum(f.stat().st_size for f in hold.iterdir())
    assert total >= size
    said = [s for s in r["originals"] if "holding folder" in s]
    assert len(said) == 1 and f"{size_words(total)} in all" in said[0], said
    assert said[0].endswith("the space is freed then."), said
    assert "freeing" not in str(r)


def test_the_duplicates_page_never_says_freeing():
    from librarian.window import setaside

    page = (Path(setaside.__file__).parent.parent / "web" / "duplicates.html").read_text()
    assert "freeing" not in page and "would be freed" not in page and "frees " not in page
