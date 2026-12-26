"""Starting the window (ruling G9).

``run_app`` is ``librarian app``: it starts the server on 127.0.0.1 unless ours is
already listening on the port, opens the browser on Home, and stops after two
idle hours or when the "Quit Librarian" button is pressed.

``run_app_background`` is ``librarian app --background`` (the Dock icon, G9a): it
opens the tab when ours is already listening; otherwise it starts the server as its
own detached process (output appended to ``~/Library/Logs/Librarian/app.log``),
waits until it answers (20 seconds at most), opens the tab and returns. When it
cannot, it raises ``AppError`` with one plain sentence that names the log.

``write_app_bundle`` writes a minimal ``Librarian.app`` (an Info.plist and a shell
script that runs ``librarian app --background`` and, when that fails, shows its
sentence in a dialog) into a folder it is given.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import socket
import subprocess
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
BACKGROUND_WAIT_SECONDS = 20.0
LOG_PARTS = ("Library", "Logs", "Librarian", "app.log")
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


def log_path(home: Path) -> Path:
    """Where the detached server's output goes: ``<home>/Library/Logs/Librarian/app.log``."""
    return Path(home).joinpath(*LOG_PARTS)


def _note(log: Path, line: str) -> None:
    """Append one stamped line to the log; a log that cannot be written is not an error."""
    try:
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass


def _spawn_detached(cmd: list[str], log: Path) -> subprocess.Popen:
    """Start ``cmd`` as its own process in a new session, so it outlives the icon's
    script; its output is appended to ``log`` and it holds none of our pipes."""
    with open(log, "ab") as out:
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)


def server_command(home: Path, port: int, child_args: list[str] | tuple[str, ...] = (),
                   python: str | None = None) -> list[str]:
    """The detached server: ``librarian app`` in the foreground, without a browser
    (the starting command opens the tab once it answers)."""
    return [python or sys.executable, "-m", "librarian.cli", "app", "--no-browser", "--port", str(port),
            "--home", str(home), *child_args]


def run_app_background(home: Path, *, port: int | None = None, open_browser: bool = True,
                       child_args: list[str] | tuple[str, ...] = (),
                       wait_seconds: float = BACKGROUND_WAIT_SECONDS, poll_every: float = 0.2,
                       opener: Callable[[str], object] = webbrowser.open,
                       say: Callable[[str], None] = print,
                       spawn: Callable[[list[str], Path], object] | None = None) -> str:
    """``librarian app --background``. Returns "already-running" or "started";
    raises ``AppError`` (one sentence naming the log) when the server cannot start."""
    home = Path(home)
    log = log_path(home)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AppError(f"Librarian could not make its log folder {log.parent} ({exc.strerror or exc}), "
                       "so it did not start.") from exc

    def fail(sentence: str) -> AppError:
        _note(log, sentence)
        return AppError(sentence)

    if port is None:
        try:
            saved = settings_mod.load(home)
        except OSError as exc:
            raise fail(f"Librarian could not read its settings in {settings_mod.settings_path(home)} "
                       f"({exc.strerror or exc}); see the log at {log}.") from exc
        port = saved.port if saved else settings_mod.DEFAULT_PORT
    if port in settings_mod.FORBIDDEN_PORTS:
        raise fail(f"Port {port} is kept for the old review app, so Librarian did not start; "
                   f"use another port (see the log at {log}).")
    url = f"http://127.0.0.1:{port}/home.html"
    if ours_listening(port):
        say(f"Librarian is already running: {url}")
        if open_browser:
            opener(url)
        return "already-running"
    if port_taken(port):
        raise fail(f"Librarian could not start because another program is using port {port}; quit it, "
                   f"or change \"port\" in {settings_mod.settings_path(home)}, then open Librarian again "
                   f"(see the log at {log}).")
    cmd = server_command(home, port, child_args)
    _note(log, f"starting Librarian on port {port}")
    try:
        proc = (spawn or _spawn_detached)(cmd, log)
    except OSError as exc:
        raise fail(f"Librarian could not be started ({exc.strerror or exc}); see the log at {log}.") from exc
    deadline = time.monotonic() + wait_seconds
    while True:
        if ours_listening(port):
            break
        if proc.poll() is not None:
            raise fail(f"Librarian stopped while starting; see the log at {log}.")
        if time.monotonic() >= deadline:
            try:
                proc.terminate()
            except OSError:
                pass
            raise fail(f"Librarian did not answer within {wait_seconds:g} seconds, so it was stopped; "
                       f"see the log at {log}.")
        time.sleep(poll_every)
    say(f"Librarian is running: {url}  (Quit Librarian on the page stops it.)")
    if open_browser:
        opener(url)
    return "started"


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
    """The command the bundle runs: this Python, ``-m librarian.cli app --background``."""
    return [python or sys.executable, "-m", "librarian.cli", "app", "--background"]


_PROBE = "import os, librarian; print(os.path.dirname(os.path.abspath(librarian.__file__)))"


def code_folder(command: list[str]) -> tuple[str | None, str | None]:
    """Which code the icon will run (after the second safety gate: the icon runs a pinned
    checkout): the folder of the librarian package that ``command``'s Python imports when
    started as the icon starts it (from the top folder, with no PYTHONPATH from a shell;
    a PYTHONPATH the command itself sets is kept), and that folder's git commit, or None
    for either when it cannot be told. Nothing is started but that Python's import."""
    try:
        cut = command.index("-m")
    except ValueError:
        return None, None
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON") and k != "PWD"}
    try:
        out = subprocess.run([*command[:cut], "-c", _PROBE], cwd="/", env=env, capture_output=True, text=True,
                             timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None, None
    lines = out.stdout.strip().splitlines()
    if out.returncode != 0 or not lines or not os.path.isabs(lines[-1].strip()):
        return None, None
    folder = lines[-1].strip()
    try:
        git = subprocess.run(["git", "-C", folder, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return folder, None
    commit = git.stdout.strip()
    return folder, (commit if git.returncode == 0 and commit else None)


UNCOMMITTED = "with uncommitted changes"
UNCOMMITTED_UNKNOWN = "(whether it has uncommitted changes could not be told: run git status in that folder)"


def uncommitted(folder: str) -> bool | None:
    """Has the checkout of ``folder`` changes that are not committed (after the recheck,
    FINAL)? True when ``git status --porcelain`` there is not empty (an untracked file that is
    not ignored counts), False when it is empty, None when git cannot answer (never "clean"
    by default)."""
    try:
        git = subprocess.run(["git", "-C", folder, "status", "--porcelain", "--untracked-files=normal"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if git.returncode != 0:
        return None
    return bool(git.stdout.strip())


# The dialog's text comes in as osascript's arguments (data), never spliced into the
# AppleScript, so quotes and apostrophes in the sentence cannot break it.
_DIALOG = """on run argv
	set msg to item 1 of argv
	set logPlace to item 2 of argv
	if msg does not contain logPlace then set msg to msg & return & return & "The log is in " & logPlace & "."
	display dialog msg buttons {"OK"} default button "OK" with title "Librarian" with icon caution
end run
"""


def bundle_script(command: list[str]) -> str:
    """The bundle's shell script: runs ``command`` (``librarian app --background``),
    waits for it, and when it fails shows its last line in a dialog with the log's
    place. It never stays running, so every double-click opens the tab."""
    return (
        "#!/bin/sh\n"
        "# Librarian: opens the librarian window in your browser, starting it first\n"
        "# unless it is already running. Written by `librarian app-bundle`.\n"
        "# It never stays running: the window runs on its own until Quit Librarian or two idle hours.\n"
        'PATH="${PATH:-/usr/bin:/bin}:/usr/bin:/bin"\n'
        'LOG="$HOME/Library/Logs/Librarian/app.log"\n'
        f"out=$({' '.join(shlex.quote(c) for c in command)} 2>&1)\n"
        "status=$?\n"
        '[ "$status" -eq 0 ] && exit 0\n'
        "msg=$(printf '%s\\n' \"$out\" | sed '/^[[:space:]]*$/d' | tail -n 1)\n"
        '[ -n "$msg" ] || msg="Librarian could not start."\n'
        'osascript - "$msg" "$LOG" >/dev/null 2>&1 <<\'LIBRARIAN_DIALOG\'\n'
        f"{_DIALOG}"
        "LIBRARIAN_DIALOG\n"
        'exit "$status"\n'
    )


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
    script = macos / "Librarian"
    script.write_text(bundle_script(command or launcher_command()), encoding="utf-8")
    os.chmod(script, 0o755)
    return bundle
