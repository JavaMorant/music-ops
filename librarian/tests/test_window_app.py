"""Starting the window (ruling G9): ``librarian app`` and ``librarian app-bundle``."""

from __future__ import annotations

import json
import os
import plistlib
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from librarian.cli import app as cli
from librarian.window import launcher
from librarian.window import settings as st


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(home: Path, port: int, **kw):
    out: dict = {}
    t = threading.Thread(target=lambda: out.setdefault("why", launcher.run_app(
        home, port=port, open_browser=False, say=lambda m: None, **kw)), daemon=True)
    t.start()
    for _ in range(200):
        if launcher.ours_listening(port):
            return t, out
        time.sleep(0.05)
    raise AssertionError("the app did not start")


def test_app_starts_reports_already_running_and_stops_when_idle(tmp_path):
    home, port = tmp_path / "home", _free_port()
    t, out = _start(home, port, idle_seconds=1.5, check_every=0.1)
    opened = []
    again = launcher.run_app(home, port=port, open_browser=True, opener=opened.append, say=lambda m: None)
    assert again == "already-running" and opened == [f"http://127.0.0.1:{port}/home.html"]
    t.join(10)
    assert not t.is_alive() and out["why"] == "idle"
    assert not launcher.port_taken(port)
    s = json.loads(st.settings_path(home).read_text())  # created on the first start
    assert s["port"] == 8791 and s["library"] is None


def test_quit_button_stops_the_server(tmp_path):
    home, port = tmp_path / "home", _free_port()
    t, out = _start(home, port)
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", method="POST",
                                 headers={"Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        assert "stopped" in json.loads(r.read())["message"]
    t.join(10)
    assert not t.is_alive() and out["why"] == "quit"


def test_the_browser_opens_on_home_once_the_server_is_up(tmp_path):
    home, port = tmp_path / "home", _free_port()
    opened = []
    out: dict = {}
    t = threading.Thread(target=lambda: out.setdefault("why", launcher.run_app(
        home, port=port, opener=opened.append, say=lambda m: None)), daemon=True)
    t.start()
    for _ in range(200):
        if opened:
            break
        time.sleep(0.05)
    assert opened == [f"http://127.0.0.1:{port}/home.html"]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", method="POST")
    urllib.request.urlopen(req, timeout=5).read()
    t.join(10)


def test_a_port_held_by_another_program_is_a_plain_refusal(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        with pytest.raises(launcher.AppError, match="Another program is using port"):
            launcher.run_app(tmp_path / "home", port=port, open_browser=False, say=lambda m: None)
    with pytest.raises(launcher.AppError, match="kept for the old review app"):
        launcher.run_app(tmp_path / "home", port=8765, open_browser=False, say=lambda m: None)


def test_app_bundle_files(tmp_path):
    bundle = launcher.write_app_bundle(tmp_path, command=["/opt/py/bin/python3", "-m", "librarian.cli", "app"])
    assert bundle == tmp_path / "Librarian.app"
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "Librarian" and info["CFBundlePackageType"] == "APPL"
    assert info["CFBundleName"] == "Librarian"
    script = bundle / "Contents" / "MacOS" / "Librarian"
    assert os.access(script, os.X_OK)
    text = script.read_text()
    assert text.startswith("#!/bin/sh\n") and "exec /opt/py/bin/python3 -m librarian.cli app\n" in text
    assert sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*")) == [
        "Contents", "Contents/Info.plist", "Contents/MacOS", "Contents/MacOS/Librarian", "Contents/Resources"]
    with pytest.raises(launcher.AppError, match="already there"):
        launcher.write_app_bundle(tmp_path)
    with pytest.raises(launcher.AppError, match="not a folder"):
        launcher.write_app_bundle(tmp_path / "nope")
    assert launcher.launcher_command("/x/python")[-3:] == ["-m", "librarian.cli", "app"]


def test_cli_commands(tmp_path):
    r = CliRunner().invoke(cli, ["app-bundle", str(tmp_path)])
    assert r.exit_code == 0 and (tmp_path / "Librarian.app" / "Contents" / "Info.plist").is_file()
    r = CliRunner().invoke(cli, ["app-bundle", str(tmp_path)])
    assert r.exit_code == 1
    r = CliRunner().invoke(cli, ["app", "--help"])
    assert r.exit_code == 0 and "--no-browser" in r.output
