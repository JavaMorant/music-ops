"""Starting the window (ruling G9): ``librarian app`` and ``librarian app-bundle``."""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import signal
import socket
import subprocess
import sys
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
    bundle = launcher.write_app_bundle(tmp_path, command=["/opt/py/bin/python3", "-m", "librarian.cli", "app",
                                                          "--background"])
    assert bundle == tmp_path / "Librarian.app"
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "Librarian" and info["CFBundlePackageType"] == "APPL"
    assert info["CFBundleName"] == "Librarian"
    script = bundle / "Contents" / "MacOS" / "Librarian"
    assert os.access(script, os.X_OK)
    text = script.read_text()
    assert text.startswith("#!/bin/sh\n")
    assert "/opt/py/bin/python3 -m librarian.cli app --background 2>&1" in text
    assert "exec " not in text  # the script waits for the command, then ends: it never stays running
    assert sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*")) == [
        "Contents", "Contents/Info.plist", "Contents/MacOS", "Contents/MacOS/Librarian", "Contents/Resources"]
    with pytest.raises(launcher.AppError, match="already there"):
        launcher.write_app_bundle(tmp_path)
    with pytest.raises(launcher.AppError, match="not a folder"):
        launcher.write_app_bundle(tmp_path / "nope")
    assert launcher.launcher_command("/x/python")[-4:] == ["-m", "librarian.cli", "app", "--background"]


def test_cli_commands(tmp_path, monkeypatch):
    # (which code the icon runs is asked of its Python in test_app_bundle_prints_the_code_folder_and_its_commit)
    monkeypatch.setattr(launcher, "code_folder", lambda command: ("/x/librarian", "0" * 40))
    r = CliRunner().invoke(cli, ["app-bundle", str(tmp_path)])
    assert r.exit_code == 0 and (tmp_path / "Librarian.app" / "Contents" / "Info.plist").is_file()
    script = (tmp_path / "Librarian.app" / "Contents" / "MacOS" / "Librarian").read_text()
    assert "-m librarian.cli app --background" in script
    before = script
    r = CliRunner().invoke(cli, ["app-bundle", str(tmp_path)])
    assert r.exit_code == 1 and "already there" in r.output
    assert (tmp_path / "Librarian.app" / "Contents" / "MacOS" / "Librarian").read_text() == before
    r = CliRunner().invoke(cli, ["app", "--help"])
    assert r.exit_code == 0 and "--no-browser" in r.output and "--background" in r.output


# -- the Dock icon (G9a): `librarian app --background` ------------------------------------------


class _Proc:
    """A stand-in for the detached server process."""

    def __init__(self, exits_with: int | None = None):
        self.exits_with = exits_with
        self.terminated = False

    def poll(self):
        return self.exits_with

    def terminate(self):
        self.terminated = True


def _log(home: Path) -> Path:
    return home / "Library" / "Logs" / "Librarian" / "app.log"


def test_background_starts_the_server_detached_waits_opens_the_tab_and_returns(tmp_path):
    home, port = tmp_path / "home", _free_port()
    started: dict = {}

    def spawn(cmd, log):
        # Stand-in for the detached start: the real window server, in this process, with the fake home.
        started.update(cmd=cmd, log=log)
        t, out = _start(home, port)
        started.update(thread=t, out=out)
        return _Proc()

    opened, said = [], []
    why = launcher.run_app_background(home, port=port, opener=opened.append, say=said.append, spawn=spawn,
                                      child_args=["--idle-minutes", "5"])
    assert why == "started" and opened == [f"http://127.0.0.1:{port}/home.html"]
    cmd = started["cmd"]
    assert cmd[1:4] == ["-m", "librarian.cli", "app"]
    assert "--no-browser" in cmd and cmd[cmd.index("--port") + 1] == str(port)
    assert cmd[cmd.index("--home") + 1] == str(home) and cmd[-2:] == ["--idle-minutes", "5"]
    assert started["log"] == _log(home) and _log(home).parent.is_dir()
    # A second double-click finds ours already listening: it only opens the tab.
    started.clear()
    again = launcher.run_app_background(home, port=port, opener=opened.append, say=said.append, spawn=spawn)
    assert again == "already-running" and "cmd" not in started and len(opened) == 2
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", method="POST")
    urllib.request.urlopen(req, timeout=5).read()


def test_background_without_browser_does_not_open_a_tab(tmp_path):
    home, port = tmp_path / "home", _free_port()
    t, out = _start(home, port)
    opened = []
    assert launcher.run_app_background(home, port=port, open_browser=False, opener=opened.append,
                                       say=lambda m: None, spawn=lambda c, l: pytest.fail("spawned")) \
        == "already-running"
    assert opened == []
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", method="POST"),
                           timeout=5).read()
    t.join(10)


def test_background_a_server_that_never_answers_is_one_sentence_naming_the_log(tmp_path):
    home, port = tmp_path / "home", _free_port()
    proc = _Proc()
    opened = []
    t0 = time.monotonic()
    with pytest.raises(launcher.AppError) as e:
        launcher.run_app_background(home, port=port, opener=opened.append, say=lambda m: None,
                                    spawn=lambda c, l: proc, wait_seconds=0.6, poll_every=0.05)
    assert time.monotonic() - t0 < 5
    msg = str(e.value)
    assert "did not answer" in msg and str(_log(home)) in msg and "\n" not in msg
    assert proc.terminated and opened == []
    assert msg in _log(home).read_text()  # the sentence is kept in the log too
    assert launcher.BACKGROUND_WAIT_SECONDS == 20


def test_background_a_server_that_stops_while_starting_is_a_plain_refusal(tmp_path):
    home, port = tmp_path / "home", _free_port()
    with pytest.raises(launcher.AppError) as e:
        launcher.run_app_background(home, port=port, opener=lambda u: pytest.fail("opened"), say=lambda m: None,
                                    spawn=lambda c, l: _Proc(exits_with=1), wait_seconds=5, poll_every=0.05)
    assert "stopped while starting" in str(e.value) and str(_log(home)) in str(e.value)


def test_background_a_port_held_by_another_program_names_the_log(tmp_path):
    home = tmp_path / "home"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        with pytest.raises(launcher.AppError) as e:
            launcher.run_app_background(home, port=port, opener=lambda u: pytest.fail("opened"),
                                        say=lambda m: None, spawn=lambda c, l: pytest.fail("spawned"))
    msg = str(e.value)
    assert f"another program is using port {port}" in msg and str(_log(home)) in msg and "\n" not in msg
    with pytest.raises(launcher.AppError, match="kept for the old review app"):
        launcher.run_app_background(home, port=8765, opener=lambda u: None, say=lambda m: None,
                                    spawn=lambda c, l: pytest.fail("spawned"))


def test_background_settings_that_cannot_be_read_are_a_plain_refusal(tmp_path, monkeypatch):
    home = tmp_path / "home"

    def broken(h):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(st, "load", broken)
    with pytest.raises(launcher.AppError) as e:
        launcher.run_app_background(home, opener=lambda u: pytest.fail("opened"), say=lambda m: None,
                                    spawn=lambda c, l: pytest.fail("spawned"))
    assert "could not read its settings" in str(e.value) and str(_log(home)) in str(e.value)


def test_background_uses_the_port_in_the_settings(tmp_path):
    home, port = tmp_path / "home", _free_port()
    st.save(st.defaults(home), home)
    s = json.loads(st.settings_path(home).read_text())
    s["port"] = port
    st.settings_path(home).write_text(json.dumps(s))
    seen = {}

    def spawn(cmd, log):
        seen["port"] = cmd[cmd.index("--port") + 1]
        return _Proc(exits_with=1)

    with pytest.raises(launcher.AppError):
        launcher.run_app_background(home, opener=lambda u: None, say=lambda m: None, spawn=spawn, poll_every=0.01)
    assert seen["port"] == str(port)


def test_spawn_detached_starts_its_own_session_and_appends_to_the_log(tmp_path):
    log = tmp_path / "Logs" / "Librarian" / "app.log"
    log.parent.mkdir(parents=True)
    log.write_text("earlier\n")
    proc = launcher._spawn_detached(["/bin/sh", "-c", "echo hello-from-stand-in; exec /bin/sleep 5"], log)
    try:
        for _ in range(100):
            if "hello-from-stand-in" in log.read_text():
                break
            time.sleep(0.05)
        text = log.read_text()
        assert text.startswith("earlier\n") and "hello-from-stand-in" in text
        assert os.getsid(proc.pid) == proc.pid != os.getsid(0)  # a session of its own
    finally:
        proc.terminate()
        proc.wait(5)


def test_spawn_detached_holds_none_of_the_callers_pipes(tmp_path):
    # The icon's script reads the command's output with $(...): a started server that kept the
    # pipe open would make that wait until the server stops. A stand-in (sleep) plays the server.
    log = tmp_path / "app.log"
    code = ("import sys; from pathlib import Path; from librarian.window.launcher import _spawn_detached; "
            "p = _spawn_detached(['/bin/sleep', '30'], Path(sys.argv[1])); print(p.pid)")
    t0 = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code, str(log)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    pid = int(done.stdout.strip().splitlines()[-1])
    try:
        assert time.monotonic() - t0 < 15
        os.kill(pid, 0)  # still running after its starter returned
    finally:
        os.kill(pid, signal.SIGTERM)


def test_cli_background_flag(tmp_path, monkeypatch):
    home = tmp_path / "home"
    calls = {}

    def fake(h, **kw):
        calls.update(home=h, **kw)
        raise launcher.AppError("Librarian did not answer within 20 seconds; see the log at /x/app.log.")

    monkeypatch.setattr(launcher, "run_app_background", fake)
    monkeypatch.setattr(launcher, "run_app", lambda *a, **k: pytest.fail("ran in the foreground"))
    r = CliRunner().invoke(cli, ["app", "--background", "--home", str(home), "--port", "9123",
                                 "--idle-minutes", "30"])
    assert r.exit_code == 1 and "did not answer within 20 seconds" in r.output
    assert calls["home"] == home.absolute() and calls["port"] == 9123 and calls["open_browser"] is True
    assert calls["child_args"] == ["--idle-minutes", "30.0"]
    monkeypatch.setattr(launcher, "run_app_background", lambda h, **kw: "started")
    r = CliRunner().invoke(cli, ["app", "--background", "--home", str(home)])
    assert r.exit_code == 0


# -- the bundle's script, run for real with stand-ins ---------------------------------------------


def _stub(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)
    return path


def _run_bundle(tmp_path: Path, exit_code: int, sentence: str) -> tuple[subprocess.CompletedProcess, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rec = tmp_path / "rec"
    rec.mkdir()
    # The stand-in for `librarian app --background`: records its arguments, says the sentence, exits.
    stand_in = _stub(bin_dir / "librarian-stand-in",
                     f'printf "%s\\n" "$@" > "{rec}/librarian-args"\n'
                     f'printf "%s\\n" {shlex.quote(sentence)} >&2\n'
                     f"exit {exit_code}\n")
    # The stand-in for osascript: records each argument on its own line, and what it was given to run.
    _stub(bin_dir / "osascript",
          f'for a in "$@"; do printf "[%s]\\n" "$a"; done > "{rec}/osascript-args"\n'
          f'cat > "{rec}/osascript-stdin"\n')
    out_dir = tmp_path / "apps"
    out_dir.mkdir()
    bundle = launcher.write_app_bundle(out_dir, command=[str(stand_in), "app", "--background"])
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(home)}
    done = subprocess.run([str(bundle / "Contents" / "MacOS" / "Librarian")], env=env, capture_output=True,
                          text=True, timeout=20)
    return done, rec


def test_bundle_script_on_success_shows_no_dialog(tmp_path):
    done, rec = _run_bundle(tmp_path, 0, "Librarian is running: http://127.0.0.1:8791/home.html")
    assert done.returncode == 0
    assert (rec / "librarian-args").read_text().split() == ["app", "--background"]
    assert not (rec / "osascript-args").exists()


def test_bundle_script_on_failure_shows_the_sentence_and_the_log_in_a_dialog(tmp_path):
    sentence = 'Librarian couldn\'t start: "port 8791" is taken; see the log at /h/Library/Logs/Librarian/app.log.'
    done, rec = _run_bundle(tmp_path, 1, sentence)
    assert done.returncode == 1
    args = (rec / "osascript-args").read_text()
    home = tmp_path / "home"
    log = home / "Library" / "Logs" / "Librarian" / "app.log"
    assert args == f"[-]\n[{sentence}]\n[{log}]\n"  # the sentence arrives whole, quotes and apostrophe too
    script = (rec / "osascript-stdin").read_text()
    assert "display dialog" in script and 'buttons {"OK"}' in script and 'default button "OK"' in script
    assert 'with title "Librarian"' in script
    assert "item 1 of argv" in script and "item 2 of argv" in script  # text comes in as data, never as code


def test_bundle_script_when_the_command_says_nothing_still_names_the_log(tmp_path):
    done, rec = _run_bundle(tmp_path, 3, "")
    args = (rec / "osascript-args").read_text().splitlines()
    assert args[0] == "[-]" and args[1] == "[Librarian could not start.]"
    assert args[2].endswith("/Library/Logs/Librarian/app.log]")


# --- G15a: `librarian serve` is closed ------------------------------------------------------------
SERVE_CLOSED = ("librarian serve has been replaced by the Librarian app. Use the Dock icon, or run: "
                "librarian app")


@pytest.mark.parametrize("args", [
    ["serve"], ["serve", "{lib}"], ["serve", "{lib}", "--port", "8793"],
    ["serve", "{lib}", "--rekordbox-xml", "{lib}/x.xml", "--runs-dir", "{lib}/runs"], ["serve", "--help-me"],
])
def test_librarian_serve_prints_the_sentence_and_starts_nothing(tmp_path, monkeypatch, args):
    """The old command prints the ruling's sentence, exits non-zero and starts nothing: no
    server, no web app, no browser, whatever it is given."""
    import uvicorn

    from librarian.webapp import app as webapp_app
    from librarian.webapp import server as webapp_server

    started = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: started.append("uvicorn.run"))
    monkeypatch.setattr(uvicorn.Server, "run", lambda *a, **k: started.append("uvicorn.Server.run"))
    monkeypatch.setattr(webapp_server, "serve", lambda *a, **k: started.append("webapp.server.serve"))
    monkeypatch.setattr(webapp_app, "create_app", lambda *a, **k: started.append("create_app"))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda *a, **k: started.append("browser"))
    lib = tmp_path / "Library"
    lib.mkdir()
    before = sorted(p.name for p in tmp_path.rglob("*"))
    r = CliRunner().invoke(cli, [a.replace("{lib}", str(lib)) for a in args])
    assert r.exit_code != 0 and r.exit_code == 1, (r.exit_code, r.output)
    assert SERVE_CLOSED in r.output and r.output.strip().count("\n") == 0, r.output
    assert started == [] and sorted(p.name for p in tmp_path.rglob("*")) == before


def test_the_dock_icon_and_the_launcher_never_name_serve():
    """What starts the window runs `librarian app` (G9a), never the old command."""
    script = launcher.bundle_script(launcher.launcher_command("/usr/bin/python3"))
    assert "serve" not in script and " app --background" in script
    assert "serve" not in " ".join(launcher.server_command(Path("/h"), 8791))
    assert "serve" not in " ".join(launcher.launcher_command("/usr/bin/python3"))


# --- which code the icon runs (after the second safety gate: the icon runs a pinned checkout) -------
def _code_tree(tmp_path: Path, *, git: bool) -> Path:
    """A made-up source tree holding a librarian package, as a git checkout with one commit."""
    pkg = tmp_path / "pinned" / "librarian" / "src" / "librarian"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    if git:
        top = tmp_path / "pinned"
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"]):
            subprocess.run(["git", "-C", str(top), *args], check=True, capture_output=True)
    return pkg


def _icon_python(tmp_path: Path, pkg: Path) -> Path:
    """A stand-in for the icon's Python: it answers the probe with ``pkg`` only when it is
    asked as the icon would start it (no PYTHONPATH from a shell, from the top folder)."""
    return _stub(tmp_path / "bin" / "python-stand-in",
                 'if [ -z "$PYTHONPATH" ] && [ "$PWD" = / ] && [ "$1" = -c ]; then echo ' + shlex.quote(str(pkg))
                 + '; else echo "asked the wrong way" >&2; exit 3; fi\n')


def test_code_folder_asks_the_icons_python_as_the_icon_starts_it(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")  # a shell's, which the icon does not have
    pkg = _code_tree(tmp_path, git=True)
    py = _icon_python(tmp_path, pkg)
    head = subprocess.run(["git", "-C", str(pkg), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert launcher.code_folder([str(py), "-m", "librarian.cli", "app", "--background"]) == (str(pkg), head)
    # a command that sets its own source tree keeps it (as the runbook's pinned line does)
    env_cmd = ["/usr/bin/env", "PYTHONPATH=", str(py), "-m", "librarian.cli", "app", "--background"]
    assert launcher.code_folder(env_cmd) == (str(pkg), head)


def test_code_folder_when_the_folder_is_no_checkout_or_the_python_cannot_answer(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    pkg = _code_tree(tmp_path, git=False)
    py = _icon_python(tmp_path, pkg)
    assert launcher.code_folder([str(py), "-m", "librarian.cli", "app", "--background"]) == (str(pkg), None)
    bad = _stub(tmp_path / "bin" / "broken", "exit 1\n")
    assert launcher.code_folder([str(bad), "-m", "librarian.cli", "app", "--background"]) == (None, None)
    assert launcher.code_folder([str(tmp_path / "bin" / "missing"), "-m", "librarian.cli", "app"]) == (None, None)


def test_app_bundle_says_when_the_icons_folder_has_uncommitted_changes(tmp_path, monkeypatch):
    """After the recheck (FINAL): the commit is followed by "with uncommitted changes" when
    `git status --porcelain` in that folder is not empty (an untracked file that is not ignored
    counts); an ignored file leaves it clean; when git cannot answer, the state could not be told,
    never clean by default. Small git repositories under the test's own temp folder."""
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    pkg = _code_tree(tmp_path, git=False)
    top = tmp_path / "pinned"
    (top / ".gitignore").write_text("*.log\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(top), *args], check=True, capture_output=True)
    py = _icon_python(tmp_path, pkg)
    head = subprocess.run(["git", "-C", str(pkg), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(launcher, "launcher_command",
                        lambda python=None: [str(py), "-m", "librarian.cli", "app", "--background"])

    def commit_line() -> str:
        out = tmp_path / f"out-{len(list(tmp_path.glob('out-*')))}"
        out.mkdir()
        r = CliRunner().invoke(cli, ["app-bundle", str(out)])
        assert r.exit_code == 0 and f"The icon runs the code in {pkg}" in r.output, r.output
        return next(x for x in r.output.splitlines() if x.startswith("That folder's commit:"))

    clean = f"That folder's commit: {head}"
    assert commit_line() == clean
    (pkg / "debug.log").write_text("ignored")  # an ignored file: still clean
    assert commit_line() == clean
    (pkg / "new.py").write_text("x = 1\n")  # an untracked file that is not ignored
    assert commit_line() == f"{clean} with uncommitted changes"
    (pkg / "new.py").unlink()
    assert commit_line() == clean
    (pkg / "__init__.py").write_text("# edited\n")  # a tracked file edited
    assert commit_line() == f"{clean} with uncommitted changes"
    subprocess.run(["git", "-C", str(top), "checkout", "-q", "--", "."], check=True)
    assert commit_line() == clean
    (top / ".git" / "index").write_bytes(b"not an index")  # git cannot answer: never "clean" by default
    assert commit_line() == f"{clean} {launcher.UNCOMMITTED_UNKNOWN}"
    assert launcher.uncommitted(str(pkg)) is None and launcher.uncommitted(str(tmp_path / "nowhere")) is None


def test_app_bundle_prints_the_code_folder_and_its_commit(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    pkg = _code_tree(tmp_path, git=True)
    py = _icon_python(tmp_path, pkg)
    head = subprocess.run(["git", "-C", str(pkg), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(launcher, "launcher_command",
                        lambda python=None: [str(py), "-m", "librarian.cli", "app", "--background"])
    r = CliRunner().invoke(cli, ["app-bundle", str(out)])
    assert r.exit_code == 0, r.output
    assert f"The icon runs the code in {pkg}" in r.output
    assert f"That folder's commit: {head}" in r.output
    assert shlex.quote(str(py)) + " -m librarian.cli app --background" in (
        out / "Librarian.app" / "Contents" / "MacOS" / "Librarian").read_text()
    # no checkout: said so, and the bundle is still written
    (out / "Librarian.app").rename(tmp_path / "old.app")
    pkg2 = _code_tree(tmp_path / "other", git=False)
    _icon_python(tmp_path, pkg2)
    r = CliRunner().invoke(cli, ["app-bundle", str(out)])
    assert r.exit_code == 0 and f"The icon runs the code in {pkg2}" in r.output
    assert "That folder is not in a git checkout, so it has no commit to show." in r.output
