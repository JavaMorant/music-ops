"""Never-delete, package-wide (R12).

Every module in the ``librarian`` package is parsed and every call that can
delete a file, or move / copy / replace one onto a path that may already hold a
file, is listed. Each such call site must be on the allow-list below with a
one-line reason (verified by reading the code). A new call site fails the test
until someone reads it and either makes it safe or explains it; a stale entry
fails too, so the list never drifts from the code.

Call sites that CAN destroy or silently replace a user's audio file are not
allowed: they live in ``KNOWN_UNSAFE`` and the strict xfail at the bottom keeps
them visible until they are fixed.

Sites are keyed by (module, enclosing function, call) and counted, so the list
survives line moves but not new calls.
"""

from __future__ import annotations

import ast
import collections
from pathlib import Path

import pytest

import librarian

PKG = Path(librarian.__file__).parent

# module.function calls that delete, or move/copy/replace onto a path.
_MODULE_CALLS = {
    "os": {"remove", "unlink", "rmdir", "removedirs", "rename", "renames", "replace", "truncate"},
    "shutil": {"rmtree", "move", "copy", "copy2", "copyfile", "copytree"},
}
# Methods (Path and friends) that delete or move/replace a file. renamex_np is the
# macOS rename reached through ctypes (copy-in's no-replace rename): it moves a file.
_METHODS = {"unlink", "rmdir", "rename", "rmtree", "renamex_np"}
# Path.replace(target) takes one argument; str.replace(old, new) takes two.


def _label(call: ast.Call, aliases: dict[str, str]) -> str | None:
    f = call.func
    if isinstance(f, ast.Attribute):
        if isinstance(f.value, ast.Name) and aliases.get(f.value.id) in _MODULE_CALLS:
            mod = aliases[f.value.id]
            return f"{mod}.{f.attr}" if f.attr in _MODULE_CALLS[mod] else None
        if f.attr in _METHODS:
            return f".{f.attr}()"
        if f.attr == "replace" and len(call.args) == 1 and not call.keywords:
            return ".replace()"
    if isinstance(f, ast.Name) and f.id in aliases and "." in aliases[f.id]:
        return aliases[f.id]  # e.g. `from os import remove` then remove(p)
    return None


def _sites(path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in _MODULE_CALLS:
                    aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module in _MODULE_CALLS:
            for a in node.names:
                if a.name in _MODULE_CALLS[node.module]:
                    aliases[a.asname or a.name] = f"{node.module}.{a.name}"

    found: list[tuple[str, str]] = []

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, scope + (child.name,))
                continue
            if isinstance(child, ast.Call):
                label = _label(child, aliases)
                if label:
                    found.append((".".join(scope) or "<module>", label))
            visit(child, scope)

    visit(tree, ())
    return found


def package_sites() -> collections.Counter:
    c: collections.Counter = collections.Counter()
    for py in sorted(PKG.rglob("*.py")):
        rel = py.relative_to(PKG).as_posix()
        for scope, label in _sites(py):
            c[(rel, scope, label)] += 1
    return c


# (module, function, call) -> (count, reason). Each reason was checked by reading
# the code on 17 Dec 2026.
ALLOWED: dict[tuple[str, str, str], tuple[int, str]] = {
    ("engine.py", "_safe_move", "os.rename"): (
        3,
        "the engine's one move primitive: refuses an existing different dest, a "
        "directory dest and cross-volume moves just before renaming; a case-only "
        "rename goes via a temp name it first checks is free",
    ),
    ("engine.py", "_backup_sources", "shutil.copy2"): (
        1,
        "copies each at-risk file INTO this run's own new backup folder; the source is untouched",
    ),
    ("engine.py", "_apply_plan", "shutil.copy2"): (
        1,
        "copies the rekordbox XML to <run_dir>/rekordbox.orig.xml before any move; source untouched",
    ),
    ("engine.py", "_undo_run", "shutil.copy2"): (
        1,
        "undo copies the run's rekordbox XML backup to a tool-named .librarian-restore-tmp",
    ),
    ("engine.py", "_undo_run", "os.replace"): (
        1,
        "undo puts back the rekordbox XML this run rewrote (only if journal says "
        "rewritten), from its own backup; an XML, never audio",
    ),
    # COPY-IN (window ruling N6), read 18 Dec 2026.
    ("engine.py", "_place_excl", ".renamex_np()"): (
        1,
        "moves the copy-in's own hidden temp copy into its place with RENAME_EXCL: the "
        "kernel refuses when anything is at the destination, so it never replaces a file",
    ),
    ("engine.py", "_place_excl", "os.rename"): (
        1,
        "only where the drive cannot do RENAME_EXCL: the destination is checked free just "
        "before renaming the copy-in's own temp copy into the library",
    ),
    ("journal.py", "write_journal", "os.replace"): (
        1,
        "atomic write of the tool's own journal.json from its own per-process temp file",
    ),
    ("rekordbox.py", "_atomic_write", "os.replace"): (
        1,
        "atomic write of a rekordbox XML from a tool-named temp; the engine backs the "
        "live XML up before rewriting it; never audio",
    ),
    ("setplan/store.py", "_atomic_write", "os.replace"): (
        1,
        "atomic write of the set-plan store's own JSON/text file from its .tmp sibling",
    ),
    ("window/settings.py", "save", "os.replace"): (
        1,
        "atomic write of the window's own config.json (Application Support) from its .tmp "
        "sibling; never audio, never a database",
    ),
    ("window/sets.py", "SetStore.save", "os.replace"): (
        2,
        "the Sets page's own draft files (Application Support/Librarian/sets/<name>.json): an atomic write "
        "from its .tmp sibling, and a renamed set's file renamed only when the new name is free; never "
        "audio, never a database",
    ),
    ("rekordbox_sync.py", "backup_db", "shutil.copy2"): (
        1,
        "copies rekordbox master.db* files OUT to a backup folder the caller names; "
        "reads the database, never writes it; no audio",
    ),
    # Rekordbox database writer (rulings W1-W13), read 18 Dec 2026.
    ("rb_db.py", "write_json_durable", "os.replace"): (
        1,
        "atomic write of a journal from its own '<name>.<pid>.tmp'; refuses any target "
        "not ending in .json, so never audio and never master.db",
    ),
    ("rb_db.py", "Snapshot.close", "shutil.rmtree"): (
        1,
        "removes the snapshot's own mkdtemp folder (librarian-rb-snap-*), which only "
        "holds the tool's private copy of the database",
    ),
    ("rb_db.py", "snapshot", "shutil.rmtree"): (
        1,
        "removes a just-made mkdtemp folder (librarian-rb-snap-*) whose copy was taken "
        "while the live file moved; only the tool's own copy",
    ),
    ("rb_db.py", "make_scratch", "shutil.rmtree"): (
        1,
        "removes the just-made scratch mkdtemp folder when its copy fails the hash; "
        "only the tool's own copy of the backup",
    ),
    ("rb_db.py", "sweep_stale", "shutil.rmtree"): (
        1,
        "removes only folders named with the tool's own scratch/snapshot prefixes, directly in "
        "its own temp folder, more than a day old (copies a killed run left); never audio",
    ),
    ("rb_db.py", "DbRun.close", "shutil.rmtree"): (
        1,
        "removes the scratch folder, which is only ever set by make_scratch (a "
        "mkdtemp folder under the temp dir)",
    ),
    ("rb_db.py", "swap", ".unlink()"): (
        1,
        "removes the swap's own uuid-named '.librarian-swap-*.tmp' file it wrote when "
        "the run stops before the swap; never master.db",
    ),
    ("rb_db.py", "swap", "os.replace"): (
        1,
        "THE W8 SWAP itself: the verified scratch copy (as the swap temp file) replaces "
        "master.db, after backup + hash proof and the final guard + re-hash",
    ),
    ("rb_undo.py", "settle_interrupted", ".unlink()"): (
        1,
        "removes a leftover swap temp file (W10) only when it sits in master.db's "
        "folder and its name starts '.librarian-swap-'; never master.db or audio",
    ),
    # W5a (rb-writer rulings, version 5): the one place a refused run's backup goes, read
    # 18 Dec 2026. Not pruning: that backup guards a change that never happened.
    ("rb_run.py", "forget_unused_backup", "os.unlink"): (
        1,
        "W5a: a run or undo refused before it changed anything (its journal not written, or "
        "the run's journal as it was when the undo began) removes only its own backup files "
        "by their exact names (master.db, masterPlaylists6.xml in rekordbox-db), each after "
        "its SHA-256 equals the live file's; a failed proof keeps everything",
    ),
    ("rb_run.py", "forget_unused_backup", "os.rmdir"): (
        1,
        "W5a: then the folders that run or undo made (rekordbox-db, then the run's or the "
        "undo-N folder) with rmdir, which fails on a folder that is not empty; never a "
        "recursive delete",
    ),
    ("pulse_usb.py", "stick_copy", "shutil.copyfile"): (
        1,
        "copies a stick's database file INTO a fresh mkdtemp folder (W1 stick reads on "
        "copies); the stick is only read",
    ),
    ("pulse_usb.py", "stick_copy", "shutil.rmtree"): (
        1,
        "removes the stick copy's own mkdtemp folder (librarian-stick-*) after reading",
    ),
    ("webapp/app.py", "_stream_to", ".unlink()"): (
        2,
        "deletes only the upload's own half-written '<name>.<pid>.part' temp file "
        "(over the size limit, or leftover after the rename)",
    ),
}

# Call sites that can destroy or silently replace a user's audio file. NOT
# allowed; listed so the suite stays green while they are open, and kept honest
# by the strict xfail below.
KNOWN_UNSAFE: dict[tuple[str, str, str], tuple[int, str]] = {
    ("ingest.py", "apply_ingest", "os.rename"): (
        2,
        "scout F12: raw os.rename outside the engine (no journal, no undo, no "
        "backup). The survivor's dest is chosen at plan time; os.rename silently "
        "replaces a file that exists there by apply time. The quarantine rename "
        "re-checks just before, so only a race is left there.",
    ),
    ("webapp/app.py", "_stream_to", "os.replace"): (
        1,
        "upload: dest is checked free before a long stream, then os.replace "
        "overwrites whatever is there; two concurrent uploads of the same name "
        "(same process, so the same '.part' temp) can replace one with the other.",
    ),
}


def test_package_delete_and_replace_calls_are_all_accounted_for():
    found = package_sites()
    expected = collections.Counter(
        {k: n for k, (n, _) in {**ALLOWED, **KNOWN_UNSAFE}.items()}
    )
    new = {k: n for k, n in found.items() if n != expected.get(k)}
    stale = {k: n for k, n in expected.items() if n != found.get(k)}
    assert not new and not stale, (
        "delete/replace call sites changed. Read each one: allow-list it with a "
        f"reason, or fix it.\n  found but not listed (or count differs): {new}\n"
        f"  listed but not found (or count differs): {stale}"
    )


def test_allow_list_has_reasons_and_no_overlap():
    assert not set(ALLOWED) & set(KNOWN_UNSAFE)
    for key, (n, reason) in {**ALLOWED, **KNOWN_UNSAFE}.items():
        assert n >= 1 and len(reason) > 20, key


def test_w5a_is_one_call_site_listed_with_its_ruling():
    """W5a: the removal of a refused run's backup lives in one function, listed by name."""
    w5a = {k for k, (_, why) in ALLOWED.items() if why.startswith("W5a")}
    assert {(m, f) for m, f, _ in w5a} == {("rb_run.py", "forget_unused_backup")}
    assert {c for _, _, c in w5a} == {"os.unlink", "os.rmdir"}
    assert not [k for k in package_sites() if k[2] in ("os.rmdir", ".rmdir()", "os.unlink") and k not in w5a]


def test_no_module_imports_a_delete_primitive_by_name():
    # `from os import remove` would hide a delete from a plain text search.
    for py in PKG.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in _MODULE_CALLS:
                bad = {a.name for a in node.names} & _MODULE_CALLS[node.module]
                assert not bad, f"{py.relative_to(PKG)} imports {bad} from {node.module}"


def test_the_detector_sees_each_kind_of_call(tmp_path: Path):
    src = tmp_path / "m.py"
    src.write_text(
        "import os, shutil as sh\nfrom pathlib import Path\n"
        "def f(p, q):\n"
        "    os.remove(p); os.unlink(p); sh.rmtree(p); sh.move(p, q); os.rename(p, q)\n"
        "    Path(p).unlink(); Path(p).rename(q); Path(p).replace(q); os.replace(p, q)\n"
        "    libc.renamex_np(p, q, 4)\n"
        "    'a-b'.replace('-', ' ')\n",
        encoding="utf-8",
    )
    labels = sorted(label for _, label in _sites(src))
    assert labels == sorted([
        "os.remove", "os.unlink", "shutil.rmtree", "shutil.move", "os.rename",
        ".unlink()", ".rename()", ".replace()", "os.replace", ".renamex_np()",
    ])


@pytest.mark.xfail(strict=True, reason="open: see KNOWN_UNSAFE (ingest raw os.rename, upload os.replace)")
def test_no_known_unsafe_call_sites_remain():
    found = package_sites()
    assert not [k for k in KNOWN_UNSAFE if found.get(k)]
