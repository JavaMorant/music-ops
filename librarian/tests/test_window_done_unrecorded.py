"""A run whose every change was made, but whose last record is missing, reads as done (after the
recheck, FINAL). The state, exactly: the record's status is "applying", its Rekordbox outcome is
"swapped", every file step is recorded done, and no undo has begun. Runs, Home's last-run card and
the Sets page then say "Done. The app was interrupted just before it could record this run as
finished; every change had been made." followed by what they say of any done run, with no
"unfinished" badge and Undo offered with the same question. Words only: the record on disk is not
changed. Every other "applying" run reads exactly as today (pinned here on made-up runs). The state
reached as in life, by the last record failing, is in the drive-pull tests of filing
(test_window_apply_drive_away.py), setting aside (test_window_setaside.py) and writing a set
(test_window_setwrite_drive_away.py), which use ``reads_done`` below."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from librarian.journal import APPLIED, Journal, JournalAction, load_journal
from librarian.model import Action
from librarian.window import routes

LIB = Path("/made-up/Library")
UNFINISHED = "Unfinished: it stopped partway. Undo puts back everything it moved."
MOVED = "Moved or renamed 1 file."
QUESTION = ("Undo this run? Every file it moved goes back where it was, unless another file is there now. "
            "Nothing is deleted.")


def _run(status="applying", outcome="swapped", act="done", undos=None, db=True) -> Journal:
    a = Action(kind="move", src=LIB / "Loose" / "one.mp3", dest=LIB / "House" / "one.mp3", reason="t")
    sec = None
    if db:
        sec = {"kind": "run", "outcome": outcome, "edits": []}
        if undos is not None:
            sec["undos"] = undos
    return Journal(run_id="20261220-100000-aaaaaa", library_root=LIB, actions=[JournalAction(a, status=act)],
                   status=status, created="20261220-100000", rekordbox_db=sec)


def _words(j, **kw) -> tuple:
    r = routes.describe_run(j, **kw)
    return r["status_words"], r["what"], r["rekordbox"], r["unfinished"], r["undo_question"]


def test_the_sentence_is_the_rulings():
    assert routes.INTERRUPTED_DONE == ("Done. The app was interrupted just before it could record this run as "
                                       "finished; every change had been made.")


def test_a_run_done_but_not_recorded_as_finished_reads_as_done():
    for undos in (None, []):
        j = _run(undos=undos)
        done = _words(_run(status=APPLIED, undos=undos))
        assert done == ("Done.", MOVED, "Rekordbox was updated.", False, QUESTION)
        assert _words(j) == (routes.INTERRUPTED_DONE,) + done[1:]
        r = routes.describe_run(j)
        assert r["status"] == "applying" and not r["running"] and j.status == "applying"  # the record stays as it is


def test_while_it_is_working_it_is_still_working():
    r = routes.describe_run(_run(), working="apply")
    assert r["status_words"] == routes.WORKING_APPLY and r["running"] and not r["unfinished"]


def test_every_other_applying_run_reads_exactly_as_today():
    """The words each of these got before this ruling (pinned from the commit before it)."""
    today = {
        "stopped before the swap": (_run(outcome="not swapped"),
                                    (UNFINISHED, MOVED, "Rekordbox was not changed.", True, QUESTION)),
        "not settled yet": (_run(outcome=None),
                            (UNFINISHED, MOVED, "Rekordbox: this run has not been settled yet. Open the Runs page, or "
                                                "reload it, to settle it.", True, QUESTION)),
        "a step not confirmed": (_run(act="pending"),
                                 (UNFINISHED, "1 change not confirmed: it may have been made before the run stopped.",
                                  "Rekordbox was updated.", True, QUESTION)),
        "an undo begun": (_run(undos=[{"kind": "undo", "outcome": None}]),
                          (UNFINISHED, MOVED, "Rekordbox was updated.", True, QUESTION)),
        "an undo stopped before its swap": (_run(undos=[{"kind": "undo", "outcome": "undo-partial"}]),
                                            (UNFINISHED, MOVED, "Rekordbox was updated.", True, QUESTION)),
        "a file put back": (_run(act="reverted"),
                            ("An undo stopped partway after putting 1 file back. Press Undo again to finish it.", MOVED,
                             "Rekordbox was updated.", True, QUESTION)),
        "a file-only run": (_run(db=False), (UNFINISHED, MOVED, None, True, QUESTION)),
    }
    for name, (j, words) in today.items():
        assert _words(j) == words, name


def test_the_sets_page_offers_undo_for_a_set_that_reads_as_done():
    """The Sets page's Undo is offered for a written set that reads as done (``done``: recorded as
    done, or done whose last record is missing), not only for one recorded as applied."""
    from librarian.webapp.app import WEB_DIR

    page = (WEB_DIR / "sets.html").read_text(encoding="utf-8")
    assert "const undoBtn = ws && ws.done && ws.undo_here ?" in page
    assert 'ws.status === "applied"' not in page


def reads_done(client, ctx, run_id: str) -> dict:
    """For the drive-pull tests: with the drive back, the run whose last record failed reads as
    done on Runs and on Home's last-run card, as the same run recorded as finished would, with
    Undo offered and its question; the record on disk is still "applying" and nothing was settled."""
    listing = client.get("/api/window/runs").json()
    row = next(r for r in listing["runs"] if r["run_id"] == run_id)
    rec = load_journal(ctx.runs_dir() / run_id)
    assert rec.status == "applying" and rec.rekordbox_db["outcome"] == "swapped", rec.status
    assert not rec.rekordbox_db.get("undos") and all(a.status == "done" for a in rec.actions)
    done = routes.describe_run(dataclasses.replace(rec, status=APPLIED), home=ctx.home)  # recorded as finished
    assert done["status_words"] == "Done." and not done["unfinished"]
    assert row["status_words"] == routes.INTERRUPTED_DONE and not row["unfinished"] and not row["running"], row
    assert (row["what"], row["rekordbox"], row["undo_question"]) == (done["what"], done["rekordbox"],
                                                                     done["undo_question"])
    assert row["rekordbox"].startswith("Rekordbox was updated") and row["undo_question"]
    assert row["undoable"] and row["undo_refusal"] is None and listing["settled"] == []
    card = next(r for r in client.get("/api/home").json()["runs"] if r["run_id"] == run_id)
    for k in ("status_words", "what", "rekordbox", "unfinished", "undoable", "undo_refusal", "undo_question"):
        assert card[k] == row[k], k
    assert load_journal(ctx.runs_dir() / run_id).to_dict() == rec.to_dict()  # words only: nothing written
    return row
