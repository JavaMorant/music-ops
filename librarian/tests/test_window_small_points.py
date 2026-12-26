"""Small points after G15 (the lead's list of 18 Dec 2026): the words after an undo of a run
that had nothing in Rekordbox to change, the heading of a result by what was asked, the
Duplicates question for one file, one column name for one thing, the Runs page's lede and
layout, the Sets page's undo banner coloured by the server, an undone set in the shape of
other runs, and room under the last row for the bar that sticks to the bottom of the window.
Made-up runs and the pages' own text."""

from __future__ import annotations

import re
from pathlib import Path

from librarian.journal import Journal, JournalAction
from librarian.model import Action
from librarian.webapp.app import WEB_DIR
from librarian.window import routes, undowords

LIB = Path("/made-up/Library")


def _page(name: str) -> str:
    return (WEB_DIR / name).read_text(encoding="utf-8")


def _undone(edits: list[dict] | None, *, outcome: str = "swapped") -> Journal:
    """A run that moved one file and was undone; its Rekordbox section holds ``edits``."""
    a = Action(kind="move", src=LIB / "Loose" / "one.mp3", dest=LIB / "House" / "one.mp3", reason="t")
    db = None if edits is None else {"kind": "apply", "outcome": outcome, "edits": edits, "undos": []}
    return Journal(run_id="20261218-100000-aaaaaa", library_root=LIB, actions=[JournalAction(a, status="reverted")],
                   status="undone", created="20261218-100000", rekordbox_db=db)


def test_not_changed_by_the_undo_is_said_only_of_a_run_that_changed_rekordbox():
    """Runs and Home: "Rekordbox was not changed by the undo" only for a run that had something
    in Rekordbox to change (a relink that found no entry, a genre already set, an entry or a
    playlist already there change nothing)."""
    moved = {"old_path": str(LIB / "Loose" / "one.mp3"), "new_path": str(LIB / "House" / "one.mp3")}
    nothing = [{"type": "relink", "rows": [], **moved}, {"type": "genre", "old_genre_id": "1", "new_genre_id": "1"},
               {"type": "playlist_add", "skipped": True}, {"type": "playlist_create", "created": False}]
    for edits in ([], nothing, None):
        j = _undone(edits)
        assert undowords.rekordbox_after_undo(j) is None, edits
        assert routes.describe_run(j)["rekordbox"] is None, edits
    for edits in ([{"type": "relink", "rows": [{"id": "1"}], **moved}],
                  [{"type": "merge_stats", "keeper": "1"}], [{"type": "repoint", "entries": []}]):
        j = _undone(edits)
        assert undowords.rekordbox_after_undo(j) == "Rekordbox was not changed by the undo.", edits
        assert routes.describe_run(j)["rekordbox"] == "Rekordbox was not changed by the undo."
    assert undowords.rekordbox_after_undo(_undone([{"type": "relink", "rows": [{"id": "1"}], **moved}],
                                                  outcome="not swapped")) is None


def test_a_result_is_headed_by_what_was_asked():
    """New music: a run that only cleared copies and could not is "Not cleared", not "Not filed"."""
    page = _page("newmusic.html")
    show = page[page.index("function showResult(r)"):page.index("async function undoFiling(")]
    assert 'const asked = { clear: "Not cleared", both: "Not filed or cleared" }[r.asked] || "Not filed";' in show
    assert "${r.ok ? (r.filed || !r.cleared ? \"Filed\" : \"Cleared\") : asked}" in show


def test_the_duplicates_question_says_it_for_one_file():
    page = _page("duplicates.html")
    ask = page[page.index("async function applyPreview()"):]
    ask = ask[:ask.index("say(")]
    assert '${p.count === 1 ? "It moves" : "They move"} into your library\'s set-aside folder' in ask


def test_one_name_for_one_thing_on_history_and_sets():
    """G10: BPM (Rekordbox's own word) and Plays on both pages."""
    for name in ("history.html", "sets.html"):
        heads = " ".join(re.findall(r"<th[^>]*>([^<]*)</th>", _page(name)))
        assert "Play count" not in heads and "Tempo" not in heads, name
        assert "BPM" in heads and "Plays" in heads, name


def test_the_runs_page_says_what_undo_does_and_keeps_the_badge_beside_its_line():
    page = _page("runs.html")
    assert ("Every change the librarian applied, newest first. The newest one can be undone: any files it moved go "
            "back where they were, and what it changed in Rekordbox is put back.") in page
    assert '<div class="first">${badge(r)}<span class="what">' in page
    css = _page("window.css")
    assert ".runs .first { display:flex; gap:8px; align-items:baseline; flex-wrap:nowrap; }" in css
    assert ".runs .first .badge { flex:none; }" in css and ".runs .first .what { flex:1; min-width:0; }" in css


def test_the_sets_page_takes_the_undo_colour_from_the_server():
    page = _page("sets.html")
    undo = page[page.index("async function undo(runId, question)"):]
    undo = undo[:undo.index("load(draft.id);")]
    assert 'say(r.tone === "ok" ? "ok" : "warm"' in undo and ".test(r.message)" not in undo


def test_the_last_row_clears_the_bar_that_sticks_to_the_bottom():
    """The bar sticks 14 px above the bottom of the window. It comes after the last group, and
    main keeps 90 px under it, so scrolled to the end the last row is above the bar (measured in
    the driven run: 31 px clear on New music, 88 px on Duplicates). A row the page or the
    keyboard scrolls into view stops above the bar too."""
    css = _page("window.css")
    assert re.search(r"main \{[^}]*padding:24px 24px 90px;", css)
    assert "html:has(.applybar:not([hidden])) { scroll-padding-bottom:96px; }" in css
    for name in ("newmusic.html", "duplicates.html"):
        page = _page(name)
        assert page.index('<div class="applybar" id="bar"') > page.index('<div id="groups">'), name
        body = page[:page.index("<script")]  # the page's own elements: the bar is the last of main's
        assert body.index("</main>") > body.index('<div class="applybar" id="bar"') > body.rindex("<div id=")
    assert "applybar" not in _page("sets.html")  # Sets has no bar that sticks


def test_the_sets_page_says_a_write_once():
    """Right after a write: the banner (ending "Open Rekordbox to play it.") with Undo beside the
    run; the written-state line only when the page is opened again later, with no banner."""
    from librarian.window import setwrite

    src = Path(setwrite.__file__).read_text(encoding="utf-8")
    assert "in the order of the set. Open Rekordbox to play it.')" in src
    page = _page("sets.html")
    fn = page[page.index("function written()"):page.index("async function write(w)")]
    banner, rest = fn.split("  } else if (ws) {", 1)
    assert "result.headline" in banner and "ws.words" not in banner and "${undoBtn}" in banner
    assert "ws.words" in rest and "${undoBtn}" in rest
    assert not re.search(r"\b(const|let|var)\s+undo\b", fn)  # the page's undo() must stay callable from here


# --- T1 (after the first run, 26 Dec 2026): the greyed box of a track with no genre answers a click -------
NEEDS = "This track needs a genre before it can be ticked."


def _between(page: str, start: str, end: str) -> str:
    body = page[page.index(start):]
    return body[:body.index(end)]


def test_new_music_says_choose_a_genre_and_nowhere_pick():
    page = _page("newmusic.html")
    assert "Pick a genre" not in page and "pick a genre" not in page
    assert 'new: "choosing a genre ticks the track; ticked tracks are filed into the genre shown",' in page
    assert 'possible: "not ticked: check them against the copy you have",' in page  # as before
    # when the cell says it does not change: a track with nowhere to go yet
    assert "if (!r.dest) return '<span class=\"muted\">Choose a genre first</span>';" in page
    # the note of New tracks, and no other, is in the muted colour
    assert '<span class="note${g.id === "new" ? " muted" : ""}">${esc(NOTES[g.id])}</span>' in page
    assert ".group h2 .note.muted { color:var(--dim); }" in _page("window.css")


def test_the_greyed_box_takes_a_click_and_never_carries_a_tick():
    page = _page("newmusic.html")
    assert f'const NEEDS_GENRE = "{NEEDS}";' in page
    box = _between(page, "function tickBox(r)", "\n}")
    with_genre, no_list, greyed = [x for x in box.splitlines() if "<input" in x]
    # a row with a genre: the markup of before, to the character
    assert with_genre == ('  if (r.genre) return `<input type="checkbox" data-tick="${esc(r.id)}" '
                          '${r.ticked ? "checked" : ""} >`;')
    # no genres to choose from: natively disabled, as before, with the new words
    assert no_list == ('  if (!(page.scan.genres.names || []).length) return '
                       '`<input type="checkbox" disabled title="${NEEDS_GENRE}">`;')
    # else: the same checkbox, reachable, marked as disabled, never ticked, never wired to a tick
    assert greyed == ('  return `<input type="checkbox" data-needs="${esc(r.id)}" aria-disabled="true" '
                      'title="${NEEDS_GENRE}" aria-label="${NEEDS_GENRE}">`;')
    assert "<td>${r.tickable ? tickBox(r) : \"\"}</td>" in _between(page, "function trackTable(", "\n}")


def test_the_greyed_box_answers_with_one_of_four_sentences_and_sends_nothing():
    page = _page("newmusic.html")
    says = _between(page, "function genreFirst(r)", "\n}")
    for words in ('"Choose a genre first: the box then ticks itself."',
                  "`Press Use for ${r.guess}, or choose another genre: the box then ticks itself.`",
                  '"Choose a genre first: then you can tick the box."',
                  "`Press Use for ${r.guess}, or choose another genre: then you can tick the box.`"):
        assert says.count(words) == 1, words
    ask = _between(page, "function askGenre(box)", "\n}")
    assert '<div class="reason warm" id="genreFirst">${esc(genreFirst(r))}</div>' in ask  # the genre as text
    assert "box.closest(\"tr\").cells[1].insertAdjacentHTML(\"beforeend\"" in ask  # the Track cell's last line
    assert '$("genreFirst").remove()' in ask and 'el.classList.remove("asked")' in ask  # one answer at a time
    assert 'list.classList.add("asked");' in ask and "list.focus({ preventScroll: true });" in ask
    assert '$("genreFirst").scrollIntoView({ block: "nearest" });' in ask and "smooth" not in ask
    wired = [x for x in page.splitlines() if "[data-needs]" in x]
    assert wired == ['  document.querySelectorAll("[data-needs]").forEach((el) => { el.onclick = (e) => '
                     "{ e.preventDefault(); askGenre(el); }; });"]
    for no in ("post(", "api(", "fetch(", "tick(", "setTimeout", "showPicker", "groups()"):
        assert no not in ask and no not in says, no


def test_the_greyed_box_is_dimmed_and_its_list_is_outlined_in_amber():
    """Plain rules on an attribute and a class: the stylesheet switches animations off for
    reduced motion, so neither may be one."""
    css = _page("window.css")
    dimmed = re.search(r"input\[aria-disabled=true\] \{([^}]*)\}", css).group(1)
    assert dimmed.strip() == "opacity:.4;" and "button:disabled { opacity:.4;" in css
    outline = re.search(r"select\.asked \{([^}]*)\}", css).group(1)
    assert "outline:2px solid var(--warm);" in outline
    assert "animation" not in outline and "transition" not in outline
