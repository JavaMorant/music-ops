# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then this file, then the whole sheet
`~/dev/librarian-build/out/first-run/runbook.md` before anything is run with him. The Decision Spec is
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Sat 19 Dec 2026 19:23; updated Mon 21 Dec 2026
23:02 and Sat 26 Dec 2026 14:12 (the first run has passed; the sheet now matters for its part A only).

**Sat 26 Dec 2026 21:50: THE DAY ENDS HERE. His app (the Dock icon, the pinned checkout `~/dev/librarian-app`) runs tag
`librarian-2026-12-26-2` (5f07c45), switched on his word; the suite there: 1362 passed, 3 skipped, 1 xfailed.**
It holds the code the first run passed plus T1, A1, S9 (a new set starts at 2 minutes of each track, his
answer), the four small rulings of 19 Dec and S8. Nothing of ours is running. **What is left:** (1) with him,
when he wants: the sheet's part A (the first real batches of his Downloads), by
`~/dev/librarian-build/out/first-run/part-a-addendum-2026-12-26.md`; on this pin B.1's commit is the new tag's;
the genre question is settled (the library's genre wins, his answer); (2) without him: the polish list
(`~/dev/librarian-build/notes/polish-list.md`). The ways back are in `PROGRESS.md` (the top block). The
paragraphs below are the day's history, newest first.

**26 Dec 14:12: THE SUPERVISED FIRST RUN HAS PASSED (part 1 at 07:50, part 2 at 14:11). THE LATCH IS ON FOR
GOOD** (`first_run_passed: true`): the app at the pinned checkout (`~/dev/librarian-app`, tag
`librarian-first-run`) is his to use on his real library; nobody sets the latch back. In effect on his library:
one copy cleared for good (RUN4 `20261226-140302-998b3b`; its spare entry removed in Rekordbox); the three other
runs of the day are undone. The whole record is in `PROGRESS.md` (the blocks of 26 Dec) and in
`~/librarian-first-run/` (notes, safety copies, check outputs, screenshots; track names live there only).
**Sat 26 Dec 2026 21:20: HIS APP IS SWITCHED.** On his word ("Switch now", about 21:13) the pinned checkout was moved in place
to tag `librarian-2026-12-26` (e8aa8f8); the suite there: 1358 passed, 3 skipped, 1 xfailed. His other two
answers: a new set starts at 2 minutes of each track (to build: `NEW_SET_EACH`, ruling "S9.1 amended"; then a
merge, a tag and a second switch in place, on his word, Librarian closed); on a clearing the library's genre
wins (L1/L2 stands). Items 1 and 2 below are therefore done but for that follow-up; item 3 (part A) is next
with him.

**Sat 26 Dec 2026 21:42: the follow-up is built, checked, merged (5f07c45) and tagged `librarian-2026-12-26-2`** (the lead's
suite on the merge: 1362 passed, 3 skipped, 1 xfailed). **Owed: the second switch, on his word, Librarian quit:**
`sh ~/dev/librarian-build/work/first-run-session/switch-pin.sh librarian-2026-12-26-2 5f07c456649804fa4090a1770de05ef8eb48b485`,
then the suite in the pinned checkout through `bin/lpy-app`. Until then his app (tag `librarian-2026-12-26`)
starts a new set at 3.

What was next, in this order (state of 26 Dec 16:05):
1. **The switch of his icon, on his word only.** Everything he asked is built, independently checked, merged
   into `main` (e8aa8f8) and tagged **`librarian-2026-12-26`** (the lead's suite on the merge: 1358 passed, 3
   skipped, 1 xfailed): T1 (New music: the greyed tick box answers a click and says what to do), A1 (the advice
   about spare entries says which rows), S9 (Sets: the minutes of each track, 1, 1.5, 2 or 3), with the four
   small rulings of 19 Dec and S8 that were built ahead. **His icon still runs the pinned checkout at
   `librarian-first-run`**, the code the first run passed. With Librarian quit:
   `sh ~/dev/librarian-build/work/first-run-session/switch-pin.sh librarian-2026-12-26 e8aa8f84572662a8381d82605ce509c7016ff797`,
   then the suite there through `bin/lpy-app`, then `app-bundle` from the pinned venv, then he opens the app
   and reloads the page once (`PROGRESS.md`, 26 Dec 16:05, has the steps and the way back). Never change
   `~/dev/librarian-app` while he may be using the app. He has the before and after pictures:
   `~/dev/librarian-build/work/polish1/before-after.html`.
2. His answers still open: whether a new set starts at 3 minutes of each track (as built) or at 1, 1.5 or 2
   (one value, `NEW_SET_EACH` in `window/sets.py`); whether a clearing keeps giving the entry the library copy's
   genre (ruling L1/L2) or keeps his own.
3. With him, when he wants (about 30 minutes): the sheet's part A, the first real batches of his Downloads (ten,
   fifty, the rest, then filing the new tracks). Two things to settle with him BEFORE a large batch: (a) the
   advice "File > Display All Missing Files, then Delete" is not safe as worded for his library, whose missing
   list holds 68 other tracks (his own productions): after a batch of N clearings he would have to pick N rows
   among 68 + N (the new pin's sentence says which rows; the old pin's does not); (b) the genre, above.
4. The polish list (`~/dev/librarian-build/notes/polish-list.md`): the nits of today's three checks and what
   the first run itself showed.
The run's answers and what did not go by the sheet are in
`~/dev/librarian-build/out/first-run/first-run-result-2026-12-26.md`; **part A is run by the sheet as amended in
`part-a-addendum-2026-12-26.md` (same folder)**: the "before" of a batch from a copy, the lead's own read after
each batch, A.5 for the first ten before the fifty, no Delete over the whole missing-files list.
The safety rules below still hold outside a run with him: no real command against his home by the lead alone.

History of the run, newest first. 26 Dec 07:50: part 1 had passed (every check ALL PASS, every look right) and
the latch was still off. Next was
the latch (sheet L.1 to L.5: Librarian quit, `sed` true, `check latch --want on`, he opens the app) and part 2,
about 40 minutes with him; until then the app previews and changes nothing. How the run goes with him since
today: he found the Rekordbox steps confusing, so the lead does everything a command or a read of a copy can do
(choosing the track or the pair from a copy behind the guard, a unique title; folders and copies by command;
"before" facts from the copy) and he only opens Rekordbox, loads the named track, sends a screenshot (he drops
it into the chat; copy it from its temp path into `~/librarian-first-run/` at once) and quits. Rounds of at
most five small steps; never tell him what a look "should" show unless the journal or the code says so. For part
2 the same: choose the pair from `check pairs` (title unique in his Collection), give him one screen at a time.
The earlier paragraph follows.

**26 Dec 06:53: the open decision is settled and the run goes on.** He chose "Copy music back": the 268 audio
files (2.10 GB) are back at their old paths under `~/Downloads` (the SSD folder kept; its other 11 GB stays there),
and `check pairs` gives the sheet's numbers again. The app is quit (it stops itself after two idle hours), latch
off. He said he has about 75 minutes (parts 1 and 2). Next: he opens the app, New music scan (0.7, not possible on
23 Dec), names one "New tracks" track, Quit, then part 1 from 1.1. 1.5's "before" hash is in the notes. If this
session ended mid-part: read the tail of `~/librarian-first-run/notes.txt` and `vars.sh` first.

**23 Dec 11:29: THE FIRST RUN HAS BEGUN.** Part 0 passed (all but 0.11, Quit: the app is open, latch off). He
moved all of Downloads to `/Volumes/Extreme SSD/Downloads from MacBook 2026-12-22` on 22 Dec, so about 196
Rekordbox entries he uses point at missing Downloads paths; the lead asked "copy back" (recommended: copy the
contents back into `~/Downloads`, keep the SSD copy, then scan again) or "leave". Next after his answer: the copy
if he says so (plain `cp -Rp`, counts compared), New music scan again, 0.11 Quit, then part 1 (he needs one track
under "New tracks" for 1.3). Notes: `~/librarian-first-run/notes.txt`. Earlier history follows.

**Everything is ready for the supervised first run; it waits for him.** He wrote at about 10:20 on 19 Dec "ssd
plugged back in, sticks out". The lead was ready at 11:36 and gave him round 1 (drag the icon to the Dock,
double-click it, answer macOS's questions, say "open"). He had not answered by 19:21, when the Mac (on battery
since between 15:12 and 15:27) reached 40% and the lead stopped, as he was promised. The battery then ran to 1%
and the Mac slept from 21:56; he plugged it in at 05:12 on 20 Dec and wrote nothing until about 06:55.

**20 Dec:** at about 06:55 he wrote "check now, is it not plugged in? and I am on 100%, run like that". Seen at
06:56: the SSD mounted (it had not been at 05:13 or 06:34), no stick, on battery at 100%. The lead read that as
his go for the run on battery (the 40% stop kept), stopped the follow-up run first, ran B.1, B.3, B.4 and B.5
again (all pass) and gave him round 1 (session note of 06:56:56). No answer came. At 19:14 the watch fired at 40%
on battery and the lead stopped, as promised. So twice he has said go and then not come to round 1.

Seen at 19:14 to 19:17 on 20 Dec: **the SSD is not connected again**; no stick; battery 39%; Rekordbox closed, its
library last written 17 Dec 11:58, no side files; the app has never been started (no
`~/Library/Application Support/Librarian`, nothing on port 8791); the keyboard or mouse had been used half a
minute before, so he was at the Mac. **The run cannot be done without him:** he clicks and looks in Rekordbox, the
lead runs the commands. If its length is what stops him, offer parts 0 and 1 alone (about 40 minutes) and part 2
another day: the sheet allows a stop after each part.

**Nothing of ours is running (21 Dec, 23:02), not even a watch.** The battery had run flat on the evening of 20
Dec; he opened the Mac and plugged in the charger at 01:44 on 21 Dec and did not write; while waiting, the lead
finished the follow-up's check (State, below). At about 16:38 he asked "Is this just awaiting testing then" and
was told yes: only the supervised first run is left, it needs him at the Mac for about 40 minutes (parts 0 and
1), and until then the app previews but changes nothing; the three steps were given again (SSD in, double-click
Librarian, "open"). At 23:02 the Mac was on battery at 40% (the watch fired with nothing to stop); the SSD was not
connected and the app had never been started. **Nothing more is to be built ahead:** the next thing is the first
run. When he says "go" or "open": check the power first (on battery, begin a part only at 60% or more), start a
battery watch (`~/dev/librarian-build/work/battery-watch-19.sh`), then B.1, B.4, B.5, then round 1.

## State

- Step 1, duplicate rules: DONE, on `main` since 17 Dec (merge 5dc758e).
- Step 2, Rekordbox writer: DONE, on `main` since 18 Dec (merge c00e8d1). Rules:
  `~/dev/librarian-build/notes/rb-writer-rulings.md` (version 4, then "Version 5 additions"). Gate review:
  `~/dev/librarian-build/notes/rb-gate-fable.json`. It ran on his real library for the first time on 26 Dec, in the
  supervised first run (four runs, three of them undone; every check passed).
- Steps 3 and 4, the app: ON `main` since 19 Dec (merge d120ad0, tag **`librarian-first-run`**, both pushed). The
  code is `feat/librarian-window` at 10cb7d1 (`~/dev/music-ops-wt-lib-win`, wrapper
  `~/dev/librarian-build/bin/lpy-win`; pushed). Rules: `~/dev/librarian-build/notes/window-rulings.md` (read its
  last sections first, from "Nothing he made in Rekordbox is left behind" to the two sections on the first-run
  sheet's questions) and `notes/sets-history-rulings.md`.
  - Gated: the second safety gate (Fable, run `wf_02be9655-e80`, at c30ae1b) said "ready for the supervised first
    run" (`~/dev/librarian-build/out/gate2/gate-result.txt`); two fix rounds; the independent recheck at 10cb7d1
    said **pass** (`out/gate2/recheck-report.txt`). What the gate and the recheck passed is exactly what the tag
    holds.
  - The four small rulings of 19 Dec (`window-rulings.md`, "After the recheck"; none needed for the first run)
    are **built ahead on the branch** since 20 Dec: `feat/librarian-window` at 8b87a0e (four commits on 10cb7d1;
    run `wf_05fb3eeb-41c`; the independent check said **pass**, reports in `out/gate2/fixer3-report.txt` and
    `fix3-check-report.txt`; the lead's suite there: 1326 passed, 3 skipped, 1 xfailed; pushed).
  - One follow-up, ruling **S8** (`window-rulings.md`, "After the check of the four rulings": a set's draft remembers
    the run that is writing it): **built, checked and pushed.** One commit, fa2bbab, on `feat/librarian-window`
    (the builder's run `wf_638ae167-f4e` of 20 Dec was stopped at 06:56 when he wrote, with the build finished;
    the lead read the source diff against S8's letter). The independent check, run `wf_99c4e813-2e9` (21 Dec,
    01:56 to 02:13), said **pass**, no must-fix: 16 real kills and 10 real drive pulls of a set write, judged by
    content (`out/gate2/fix4-check-report.txt`; `window-rulings.md`, "After the check of S8"). The lead's suite on
    fa2bbab: 1340 passed, 3 skipped, 1 xfailed. Origin's branch is at fa2bbab since 21 Dec 02:20. The check's one
    should-fix and two nits are on the polish list; no further round (S8 ruled one round).
  - **Not merged, not tagged, not pinned yet. The first run passed on 26 Dec, so the merge is now next** ("After
    the first run", step 1). Until then the tag and `~/dev/librarian-app` stay at d120ad0 (code 10cb7d1): what
    the gate, the recheck and the first run passed is what the icon runs.
- **The first-run sheet: FINAL** (run `wf_7d016dc3-4c4`, ended 19 Dec 11:26; three stages: writer, independent
  reader, mender). Files in `~/dev/librarian-build/out/first-run/`: `runbook.md` (the sheet), `first_run_check.py`
  (the checks; sha256 begins `a009876a`, noted in the session notes), `rehearsal.md` (the record). Last whole
  rehearsal on a made-up world: 193 checks, 0 wrong, all 18 check stages ALL PASS; every failure case: 0 wrong.
  The lead read it all, ruled both rounds of questions, and mended three places (who does what; B.2's session
  file; B.5's Time Machine entries).
- **The pinned checkout: MADE** (19 Dec 11:28): `~/dev/librarian-app`, a plain clone at the tag (HEAD d120ad0,
  nothing uncommitted), its own venv with the dev venv's 48 package versions (installed offline from
  `~/dev/librarian-build/work/wheelhouse`; script `work/first-run-session/make-pin.sh`). The suite there, through
  `~/dev/librarian-build/bin/lpy-app`, with the SSD in: **1307 passed, 3 skipped, 1 xfailed** (11:29 to 11:34).
  The sheet's B.1 to B.6 are done; if more than a day passes or the Mac restarts, run B.1, B.4 and B.5 again
  (seconds), not the suite.
- **The icon: in use** (written 19 Dec, sheet step 0.1; in his Dock since 23 Dec): `~/Applications/Librarian.app`;
  it runs the pinned folder at d120ad0. **The latch is on since 26 Dec 07:53 and stays on since the first run
  passed (14:11): a double-click by him alone can now file, clear and write sets.**
- **The session folder:** `~/librarian-first-run/` on his Mac: `b2.sh` (the sheet's B.2 as a file; every command
  of the run starts with `source ~/librarian-first-run/b2.sh`), `notes.txt` (timed notes), later `vars.sh` and
  the check script's state files. His track names may be in there and nowhere else.

## The run with him: how it goes

- He does everything on screen (the Dock, the app's pages and buttons, Rekordbox, Finder) in short rounds and
  sends a screenshot or a few words. The lead runs every command and check and says the next click. The lead may
  read the running app with GET only (`http://127.0.0.1:8791/api/home`, `/api/jobs`, ...), never a POST.
- Conditions before part 1 (the sheet's rules): **mains power**, the SSD in, both sticks out, Rekordbox closed
  until a step opens it, nothing else of ours running. Part 0 (the dry look, latch off) changes nothing, but do
  the whole run on mains anyway. On 20 Dec he said to run on battery ("I am on 100%, run like that"): if he says
  so again it is his choice, but the 40% stop stays, so begin a part on battery only when it can end well above
  40% (the lead's rule of thumb: 60% or more at the start of a part). Get his go before 1.10 (the first command that changes Rekordbox).
- Order: part 0 (Dock, first start, latch check `check latch --want off`, Home, New music scan and preview,
  Duplicates, Sets draft "Librarian test set", History, Quit; ask him to remember one track listed under "New
  tracks"); part 1 (one cued track moved and put back by the command line, checks `before`, `after-run`,
  `after-rekordbox`, `after-undo`); the latch set by hand (L.3) only when part 1 has passed; part 2 through the app
  (one pair cleared and undone, a `Sets` folder, one small set written and undone, the pair cleared again and its
  spare entry removed); then, if he has time, the first real batches of his Downloads (A.1 to A.4: ten, fifty, the
  rest, then filing the new tracks). Safe stops after each part. Honest length: 75 to 90 minutes in all.
- 1.5 (open Rekordbox, touch nothing, quit) may be folded into his first Rekordbox session: take the library's
  hash and inode before he opens Rekordbox in 1.1 and again after he quits in 1.4. It is an observation, not a
  safety check.
- A path comes from him dragging the file onto the prompt; set it with a quoted heredoc
  (`CUED=$(cat <<'P' ... P)`), then `keep CUED` and `ls -l "$CUED"`.
- If anything fails: the sheet's failure line (F1 to F13, P1 to P12), then Quit Librarian and the latch back to
  false (L.6) before leaving. A FAIL is a stop; the lead reads the line before anything else is done.
- If Rekordbox offers an update when it opens: he chooses Later.

## After the first run

1. Merge `feat/librarian-window` (the four small rulings and S8, built and checked ahead) into `main`, the lead's
   suite on the merge, a new tag, a new pinned checkout (`work/first-run-session/make-pin.sh` shows how), the
   icon written again by `app-bundle` from the new checkout.
2. The polish list (`~/dev/librarian-build/notes/polish-list.md`).
3. Duplicates (set aside) in rising sizes on another day (A.6); emptying the holding folder when he is happy (A.5).
- The worktrees `~/dev/music-ops-wt-lib`, `~/dev/music-ops-wt-lib-rb` and `~/dev/music-ops-wt-lib-sets` are no longer
  needed (their branches are merged).

## Learned with Rekordbox closed (17 Dec, 11:58 to 12:00)

- Every "rekordbox" process is gone within about 90 seconds of quitting; no helper lingers.
- `master.db-wal` and `-shm` are removed on a clean quit; nothing else holds the database.
- Rekordbox writes its rotating `master.backup.db` at quit.
- A clean copy of the database taken at 12:00 (identical to the live file) is in
  `~/dev/librarian-build/fixtures/rb-snapshot-closed-2026-12-17-1200/`.

## Waiting on him

- **The run itself: DONE, passed on 26 Dec.** Owed with him now only if he wants it: the sheet's part A (the first
  real batches), about 30 minutes, on mains, SSD in, sticks out.
- Whether he objects to ruling G16: the app keeps no hidden second copy of a file it only moves (the holding folder
  and the set-aside folder hold the only copy until he empties them). Told on 18 Dec; no answer; built as ruled.
- "copy": whether to copy the surviving versions off the sticks onto the SSD. 30 of the 35 are on DIBSSS (207 MB),
  plan in `~/dev/librarian-build/work/recover/copy-plan.tsv`; 5 more (4 track names) show only as cloud-only files in
  iCloud. Not done without his word. Until then a stick sync could remove them: the stick is their only copy.
- Samples in `~/Downloads`: my default is to list them un-ticked and leave them alone.
- Database backups in the runs folder on the SSD (88 MB each, each holding his Rekordbox account's sign-in row): keep
  the newest five (my recommendation), keep them on the Mac, or keep them all. Until he says: keep them all.
- He asked on 18 Dec "Can you also take whatevers in downloads": the preview is in his vault inbox
  (`dj-downloads-preview-2026-12-18.md`); the real filing and "clear from Downloads" are the sheet's part A, after
  parts 1 and 2 have passed.

## Safety rules that carry over

- Never open the live `master.db` or anything under `/Volumes/*/PIONEER` with SQLite. Read copies only: read-only
  masters in `~/dev/librarian-build/fixtures`, copied before opening. (The app and the check script read the live
  library only through `rb_db.snapshot`, a plain copy into a private temp folder.)
- Every dev-time Python run goes through `~/dev/librarian-build/bin/lpy` (`lpy-win` for the window's worktree,
  `lpy-app` for the pinned checkout `~/dev/librarian-app` and its own venv; each has its own temp folder).
  For `main` in `~/dev/music-ops-wt-serve`: `LIBRARIAN_WT=~/dev/music-ops-wt-serve` with `lpy-win`'s other settings.
  Its guard blocks the real Rekordbox folders, the sticks' PIONEER folders, `~/Documents`, and any file change
  outside the build folder, the build worktrees and temp folders.
  Suite: `cd librarian && ~/dev/librarian-build/bin/lpy -m pytest -q -p no:cacheprovider`
- The real commands (`lib`, `check`, `py` of `b2.sh`) run against his real home ONLY in the supervised run, by the
  sheet, with him there. Outside it: no `--apply`, no `APPLY=1`, no `run_*.py`, no
  `librarian inbox|organise|organize|cleanup|retag|apply|undo` against a real folder.
- `librarian serve` is closed (it prints one sentence and starts nothing) on `main` since the merge; the checkout
  `~/dev/music-ops` is on another branch where it still starts the old pages, so never start it. The lead never
  starts `librarian app` himself: the icon does, by his double-click.
- Never open audio under `~/Documents` (iCloud placeholders download when opened).
- Agents must never print credential values found in a database copy (one did on 17 Dec; masked at once). Never
  read Rekordbox's `options.json` ourselves. His track, artist and playlist names never go into the repo, a sheet
  or a report: counts and IDs only.
- The work stops when the Mac is on battery at or below 40% (promised to him twice; done on 19 Dec at 07:58 and
  at 19:21, and on 20 Dec at 19:14). One agent at a time on this Mac: memory is short (swap nearly full while FL Studio is open).

## Where things are

- `~/dev/librarian-build/notes`: his rebuild plan, scout reports (`scout/*.md`), the writer's rules, both skeptics'
  results, the window draft, `window-rulings.md`, `install-checklist.md`, `polish-list.md`; helpers `showres.py`
  (a workflow agent's result by label), `agtail.py` (the tail of an agent's transcript) and `findcmd.py` (an
  agent's shell commands that match a pattern, to check a run against the hard rules).
- `~/dev/librarian-build/out`: `first-run/` (the sheet, the check script, the record), `gate2/` (the gate, the fix
  rounds, the recheck), `step1/` (real-library and December reports), `quarantine-check/` (the lost-versions list).
- `~/dev/librarian-build/work`: `first-run/` (the rehearsal harness and its logs `out/world-*.log`),
  `first-run-follow/` (the reader's record), `first-run-session/` (`b2.sh`, `make-pin.sh`), `wheelhouse/` and
  `pin-requirements.txt` (the pinned package versions), `battery-watch-19.sh`, `battery-watch-mains-back.sh`.
- `/Volumes/Extreme SSD/Music/_plan-2026-12-15`: December's plans, journal and scripts (reference only).

## Open items

- `feat/setplan-catalogue-toggle` (1 commit, unmerged): ruled "not merged" on 18 Dec. The new Sets page replaces the
  old set-builder page, which the window cannot reach. The branch is left in place; he was told on 19 Dec, with the
  merge.
- The two old call sites that could overwrite a file are closed on `feat/librarian-window` (b9ca6e1): the never-delete
  test's list of known unsafe call sites is empty.
- His one-off jobs (outside the app): 86 Rekordbox rows pointing into iCloud Documents, 11 dead rows, 4 missing iCloud
  WAVs, 7,422 "._" files, Rekordbox backups on the gig SSD, 39 files with two Rekordbox rows, 397 true copies in the
  library (the Duplicates page will offer them).
- Unsettled: the older export file on DIBSSS reads as 3,045 tracks against 8,048 in the newer one.
