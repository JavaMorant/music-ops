"""Starting the window (ruling G9).

``run_app`` is ``librarian app``: it starts the server on 127.0.0.1 unless ours is
already listening on the port, opens the browser on Home, and stops after two
idle hours or when the "Quit Librarian" button is pressed. ``write_app_bundle``
writes a minimal ``Librarian.app`` (an Info.plist and a shell script that runs
``librarian app``) into a folder it is given.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable

from ..paths import db_runs_dir
from . import settings as settings_mod
from .routes import APP_NAME, WindowContext

IDLE_SECONDS = 2 * 60 * 60
NO_LIBRARY_DIR = "no-library-chosen"  # never created: the library is unset until he picks one


class AppError(Exception):
    """A plain sentence for the person starting the app."""


def ours_listening(port: int, timeout: float = 1.5) -> bool:
    """Is the librarian's window already answering on this port?"""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/ping", headers={"Host": f"127.0.0.1:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (local only)
            return json.loads(r.read().decode()).get("app") == APP_NAME
    except Exception:
        return False


def port_taken(port: int) -> bool:
    """Can the port not be taken? (A trial bind, like the server's own: a connection
    attempt can hang on a program that listens but never answers.)"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return True
        return False


def build_server(ctx: WindowContext, port: int):
    """The uvicorn server for the window (not started)."""
    import uvicorn

    from ..webapp.app import create_app
    from ..webapp.state import AppConfig

    lib = ctx.library or settings_mod.support_dir(ctx.home) / NO_LIBRARY_DIR
    config = AppConfig(library_root=lib, runs_dir=db_runs_dir(lib), port=port,
                       allowed_root_bases=[ctx.home, Path("/Volumes")])
    app = create_app(config, window=ctx)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           access_log=False))
    return app, server


def run_app(home: Path, *, port: int | None = None, open_browser: bool = True,
            idle_seconds: float = IDLE_SECONDS, check_every: float = 30.0,
            rb_live: Path | None = None, probes=None,
            opener: Callable[[str], object] = webbrowser.open,
            say: Callable[[str], None] = print) -> str:
    """Returns "already-running", "quit" or "idle"."""
    ctx = WindowContext.create(home, rb_live=rb_live, probes=probes)
    port = port or ctx.settings.port
    if port in settings_mod.FORBIDDEN_PORTS:
        raise AppError(f"Port {port} is kept for the old review app; use another port.")
    url = f"http://127.0.0.1:{port}/home.html"
    if ours_listening(port):
        say(f"Librarian is already running: {url}")
        if open_browser:
            opener(url)
        return "already-running"
    if port_taken(port):
        raise AppError(f"Another program is using port {port}. Quit it, or change \"port\" in "
                       f"{settings_mod.settings_path(home)}, then open Librarian again.")
    app, server = build_server(ctx, port)
    reason = {"why": "quit"}

    def quit_soon() -> None:
        reason["why"] = "quit"
        server.should_exit = True

    ctx.quit = quit_soon

    def idle_watch() -> None:
        while not server.should_exit:
            time.sleep(check_every)
            if time.monotonic() - ctx.last_seen > idle_seconds and not ctx.jobs.busy():
                reason["why"] = "idle"
                say("Librarian stopped after two idle hours. Open it again from the Dock.")
                server.should_exit = True

    def open_when_ready() -> None:
        for _ in range(200):
            if server.started or server.should_exit:
                break
            time.sleep(0.05)
        if server.started and open_browser:
            opener(url)

    threading.Thread(target=idle_watch, name="librarian-idle", daemon=True).start()
    threading.Thread(target=open_when_ready, name="librarian-open", daemon=True).start()
    say(f"Librarian is running: {url}  (Quit Librarian on the page stops it.)")
    server.run()
    if ctx._cache is not None:
        ctx._cache.close()
    return reason["why"]


INFO_PLIST = {
    "CFBundleName": "Librarian",
    "CFBundleDisplayName": "Librarian",
    "CFBundleIdentifier": "local.librarian.window",
    "CFBundleExecutable": "Librarian",
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": "0.1",
    "CFBundleVersion": "1",
    "LSMinimumSystemVersion": "12.0",
    "NSHighResolutionCapable": True,
}


def launcher_command(python: str | None = None) -> list[str]:
    """The command the bundle runs: this Python, ``-m librarian.cli app``."""
    return [python or sys.executable, "-m", "librarian.cli", "app"]


def write_app_bundle(folder: Path, *, command: list[str] | None = None) -> Path:
    """Write ``<folder>/Librarian.app``. Refuses when one is already there (nothing
    is ever overwritten or deleted)."""
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        raise AppError(f"{folder} is not a folder. Give a folder to put Librarian.app in.")
    bundle = folder / "Librarian.app"
    if bundle.exists():
        raise AppError(f"{bundle} is already there. Move it to the Trash yourself first, then try again.")
    macos = bundle / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    (bundle / "Contents" / "Resources").mkdir()
    with open(bundle / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump(INFO_PLIST, f)
    cmd = command or launcher_command()
    script = macos / "Librarian"
    script.write_text(
        "#!/bin/sh\n"
        "# Librarian: opens the librarian window in your browser, starting it first\n"
        "# unless it is already running. Written by `librarian app-bundle`.\n"
        f"exec {' '.join(shlex.quote(c) for c in cmd)}\n", encoding="utf-8")
    os.chmod(script, 0o755)
    return bundle
