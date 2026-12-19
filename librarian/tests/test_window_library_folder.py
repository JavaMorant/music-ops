"""G17 (after the second safety gate): the library is never a drive's top folder or a
Rekordbox export. The folder picker does not offer, and the server refuses with a
sentence, the top folder of a drive and any folder inside a drive's top-level PIONEER or
Contents folder. Made-up folders only: the test's drives are folders under its own home,
and nothing under /Volumes is ever listed or read."""

from __future__ import annotations

from pathlib import Path

import pytest
from rb_testdb import _remove_scratch_folders  # noqa: F401  (autouse fixture)
from test_window_routes import _client

from librarian.window import settings as st


@pytest.mark.parametrize("folder, said", [
    ("/Volumes", "top"),
    ("/Volumes/STICK", "top"),
    ("/Volumes/Extreme SSD", "top"),
    ("/System/Volumes/Data/Volumes/STICK", "top"),
    ("/Volumes/STICK/PIONEER", "PIONEER"),
    ("/Volumes/STICK/PIONEER/rekordbox", "PIONEER"),
    ("/Volumes/STICK/Contents", "Contents"),
    ("/Volumes/STICK/Contents/Ana Sol/Song", "Contents"),
    ("/Volumes/STICK/pioneer/USBANLZ", "pioneer"),
    ("/Volumes/Extreme SSD/Music/Library", None),
    ("/Volumes/Extreme SSD/Music/Contents", None),  # only the drive's top-level folders are an export
])
def test_which_folders_can_never_be_the_library(folder, said):
    want = (None if said is None else st.DRIVE_TOP.format(path=folder) if said == "top"
            else st.DRIVE_EXPORT.format(path=folder, name=said))
    assert st.library_refusal(folder) == want


def _drives(tmp_path, monkeypatch):
    """A made-up folder of drives inside the test's home, standing in for /Volumes."""
    home = tmp_path / "home"
    vols = home / "Vols"
    for d in ("STICK/PIONEER/rekordbox", "STICK/Contents/Ana Sol", "SSD/Music/Library/House"):
        (vols / d).mkdir(parents=True)
    monkeypatch.setattr(st, "VOLUME_DIRS", (str(vols),))
    return home, vols


def test_the_server_refuses_a_drive_top_and_an_export_with_a_sentence(tmp_path, monkeypatch):
    """Home's folder picker posts to /api/root (/api/settings/library is closed in the app, G15)."""
    route = "/api/root"
    home, vols = _drives(tmp_path, monkeypatch)
    lib = vols / "SSD" / "Music" / "Library"
    client, ctx = _client(tmp_path, library=lib, home=home)
    for folder, said in ((vols / "STICK", st.DRIVE_TOP.format(path=vols / "STICK")),
                         (vols / "SSD", st.DRIVE_TOP.format(path=vols / "SSD")),
                         (vols / "STICK" / "PIONEER" / "rekordbox",
                          st.DRIVE_EXPORT.format(path=vols / "STICK" / "PIONEER" / "rekordbox", name="PIONEER")),
                         (vols / "STICK" / "Contents" / "Ana Sol",
                          st.DRIVE_EXPORT.format(path=vols / "STICK" / "Contents" / "Ana Sol", name="Contents"))):
        r = client.post(route, json={"path": str(folder)})
        assert r.status_code == 409 and r.json()["detail"] == said, (folder, r.text)
        assert ctx.library == lib  # nothing changed
    r = client.post(route, json={"path": str(lib / "House")})
    assert r.status_code == 200 and ctx.library == lib / "House"  # a folder on the drive is fine


def test_the_picker_offers_no_drive_and_never_looks_under_volumes(tmp_path, monkeypatch):
    looked: list[str] = []
    real = Path.iterdir

    def iterdir(self):
        if str(self).startswith("/Volumes"):
            looked.append(str(self))
            return iter(())
        return real(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    home, vols = _drives(tmp_path, monkeypatch)
    lib = vols / "SSD" / "Music" / "Library"
    client, _ctx = _client(tmp_path, library=lib, home=home)
    roots = client.get("/api/roots").json()["roots"]
    assert looked == []
    assert not [r for r in roots if r["kind"] == "usb" or st.library_refusal(r["path"])], roots


def _rb_tracks(tmp_path, paths):
    from rb_testdb import add_track, build_db

    live = build_db(tmp_path / "rb")
    for i, p in enumerate(paths):
        add_track(live, str(100 + i), str(p))
    return live


def test_the_picker_offers_the_library_the_rekordbox_folder_and_music_g17a(tmp_path, monkeypatch):
    """G17a: the current library folder; the folder most of his Rekordbox tracks live in, when
    that is another folder and it is there; and ~/Music. A drive's top folder and a Rekordbox
    export stay refused (G17)."""
    home, vols = _drives(tmp_path, monkeypatch)
    lib, music = home / "Music" / "Old library", home / "Music"
    lib.mkdir(parents=True)
    where = vols / "SSD" / "Music" / "Library"
    live = _rb_tracks(tmp_path, [where / g / f"t{i}.mp3" for i, g in enumerate(("House", "House", "Gqom", "Gqom"))])
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    ctx.facts.refresh()
    roots = client.get("/api/roots").json()["roots"]
    assert [(r["path"], r["kind"]) for r in roots] == [(str(lib), "current"), (str(where), "folder"),
                                                       (str(music), "folder")], roots
    assert roots[1]["label"] == f"~/Vols/SSD/Music/Library {st.RB_FOLDER_LABEL}"
    # Chosen, it is the library; then it is offered once, as the current folder.
    assert client.post("/api/root", json={"path": str(where)}).status_code == 200 and ctx.library == where
    roots = client.get("/api/roots").json()["roots"]
    assert [(r["path"], r["kind"]) for r in roots] == [(str(where), "current"), (str(music), "folder")], roots


@pytest.mark.parametrize("case", ["away", "export", "no-facts"])
def test_the_picker_leaves_the_rekordbox_folder_out_when_it_is_away_refused_or_unknown(tmp_path, monkeypatch, case):
    home, vols = _drives(tmp_path, monkeypatch)
    lib = home / "Music" / "Old library"
    lib.mkdir(parents=True)
    where = {"away": vols / "GONE" / "Music", "export": vols / "STICK" / "Contents" / "Ana Sol",
             "no-facts": vols / "SSD" / "Music" / "Library"}[case]
    live = _rb_tracks(tmp_path, [where / f"t{i}.mp3" for i in range(3)])
    client, ctx = _client(tmp_path, library=lib, live=live, home=home)
    if case != "no-facts":  # the picker reads the facts already read, never Rekordbox's library itself
        ctx.facts.refresh()
    roots = client.get("/api/roots").json()["roots"]
    assert [r["path"] for r in roots] == [str(lib), str(home / "Music")], roots
