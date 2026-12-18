# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Fri 18 Dec 2026 16:58. He is travelling: the Mac is
with him (on battery since 12:27 on 18 Dec); he plugged the SSD in at about 15:55 on 18 Dec; the sticks are not connected.

## State

- Step 1, duplicate rules: DONE, on `main` since 17 Dec (merge 5dc758e).
- Step 2, Rekordbox writer: DONE, on `main` since 18 Dec (merge c00e8d1). Rules:
  `~/dev/librarian-build/notes/rb-writer-rulings.md` (version 4, then "Version 5 additions"). Gate review:
  `~/dev/librarian-build/notes/rb-gate-fable.json`. It has NOT run on his real library. The supervised first run
  comes first: `~/dev/librarian-build/out/step2/first-run-runbook.md` (with `first_run_check.py`). It needs him at the
  Mac for about twenty minutes, the SSD plugged in, Rekordbox closed, the sticks unplugged, mains power.
- Steps 3 and 4, the app: ONE branch now, `feat/librarian-window` in `~/dev/music-ops-wt-lib-win` (wrapper
  `~/dev/librarian-build/bin/lpy-win`), pushed at 365acb8 (the lead's last own suite run was at c30ae1b: 1262 passed, 3 skipped, 1 expected
  failure). `feat/librarian-sets-history` (cb919fd) is merged into it (merge commit 15563f4); its worktree
  `~/dev/music-ops-wt-lib-sets` is no longer needed. Rules: `~/dev/librarian-build/notes/window-rulings.md` (read its
  last five sections first, from "Nothing he made in Rekordbox is left behind" to "After the latch builder") and
  `notes/sets-history-rulings.md`.
  - Built and reviewed on made-up data, each with an independent review and a fix round: six pages (Home, New music,
    Duplicates, Sets, History, Runs); filing and clearing with "nothing left behind" (writer edits 6 to 10; the engine
    proves an entry's audio itself before it moves); set aside; sets written as playlists; History reading snapshots;
    the first-run latch G14 (no page can change anything until the settings file says `first_run_passed` true, set by
    hand); the old pages closed inside the app (G15) and `librarian serve` closed (G15a); nothing in the package can
    replace a file; the Dock icon's script (`librarian app-bundle`, install steps in
    `~/dev/librarian-build/notes/install-checklist.md`).
  - STOPPED at 30% battery on 18 Dec at 16:57, nothing running. The second safety gate (Fable, run
    `wf_02be9655-e80`, at c30ae1b) said "ready for the supervised first run"; its result is in
    `~/dev/librarian-build/out/gate2/gate-result.txt` (with the additions for the first-run sheet). The fixer's eight
    commits (to 365acb8) are pushed; its report is `out/gate2/fixer-report.txt`. Owed on them: the lead's own suite
    run and the independent recheck.
  - One test fails while his SSD is plugged in (`tests/test_rb_db_real.py`, the real run that relinks doubled rows);
    it is the first of three small rulings in `window-rulings.md`, "After the gate's fix round".
- To restart, on mains, in order:
  1. `Workflow({scriptPath: '~/dev/librarian-build/work/gate2-fix2.js'})`, no arguments: one Opus fixer for the
     three small rulings, then the Opus recheck of everything since c30ae1b with the gate's own scripts.
  2. Read both reports (`notes/showres.py` on that run's `journal.jsonl`: labels `fix2:gate`, `recheck:gate`); rule
     on what is left; run the suite (`cd ~/dev/music-ops-wt-lib-win/librarian && ~/dev/librarian-build/bin/lpy-win -m
     pytest -q -p no:cacheprovider`); push.
  3. The sheet for the first run: `~/dev/librarian-build/work/runbook.js` with `args: {tip: <the rechecked commit>,
     additions_file: '/Users/awandedibidi/dev/librarian-build/out/gate2/gate-result.txt', notes: ...}`. In the notes
     say: the gate's check script is `work/gate2/first_run_check2.py`; on his data only 4 pairs match L8 exactly;
     the icon runs a pinned checkout with its own venv (install checklist step 1), not the gate's PYTHONPATH line;
     a read-only pass on his real library is recorded in `work/dryrun/out/dryrun-summary.md` (first scan 40 s, all
     195 copies clearable with no cue left behind).
  4. Merge `feat/librarian-window` into `main`; run the suite there; push. Tag the commit; make the pinned checkout
     `~/dev/librarian-app` at that tag with its own venv.
  5. With him (about 45 minutes at the Mac, SSD plugged in, sticks out, on mains): a dry look through the app with
     the latch off; the supervised first run by the sheet; the latch set by hand; one copy cleared and one set written
     through the app, each looked at in Rekordbox and undone; then the first real batches of his Downloads.
- The worktrees `~/dev/music-ops-wt-lib`, `~/dev/music-ops-wt-lib-rb` and `~/dev/music-ops-wt-lib-sets` are no longer
  needed (their branches are merged).

## Learned today with Rekordbox closed (11:58 to 12:00)

- Every "rekordbox" process is gone within about 90 seconds of quitting; no helper lingers.
- `master.db-wal` and `-shm` are removed on a clean quit; nothing else holds the database.
- Rekordbox writes its rotating `master.backup.db` at quit.
- A clean copy of the database taken at 12:00 (identical to the live file) is in
  `~/dev/librarian-build/fixtures/rb-snapshot-closed-2026-12-17-1200/`.

## Waiting on him

- When he is back at the Mac with the SSD plugged in: the supervised first run of the writer needs him for about
  twenty minutes (Rekordbox closed, sticks unplugged, on mains).
- "copy": whether to copy the surviving versions off the sticks onto the SSD. 30 of the 35 are on DIBSSS (207 MB),
  plan in `~/dev/librarian-build/work/recover/copy-plan.tsv`; 5 more (4 track names) show only as cloud-only files in
  iCloud. Not done without his word. Until then a stick sync could remove them: the stick is their only copy.
- Samples in `~/Downloads`: my default is to list them un-ticked and leave them alone.
- Database backups in the runs folder on the SSD (88 MB each, each holding his Rekordbox account's sign-in row): keep
  the newest five (my recommendation), keep them on the Mac, or keep them all. Until he says: keep them all.
- He asked on 18 Dec "Can you also take whatevers in downloads": the preview is in his vault inbox
  (`dj-downloads-preview-2026-12-18.md`); the real filing and "clear from Downloads" wait for the SSD, the apply paths
  and the first real run.

## Safety rules that carry over

- Never open the live `master.db` or anything under `/Volumes/*/PIONEER` with SQLite. Read copies only: read-only
  masters in `~/dev/librarian-build/fixtures`, copied before opening.
- Every dev-time Python run goes through `~/dev/librarian-build/bin/lpy` (`lpy-win` for the window's worktree,
  `lpy-sets` for the sets-and-history worktree; each has its own temp folder).
  Its guard blocks the real Rekordbox folders, the sticks' PIONEER folders, `~/Documents`, and any file change
  outside the build folder, the build worktrees and temp folders.
  Suite: `cd librarian && ~/dev/librarian-build/bin/lpy -m pytest -q -p no:cacheprovider`
- `librarian serve` is closed on `feat/librarian-window` (it prints one sentence and starts nothing); on `main` it
  still starts the old pages until the merge, so never start it. Do not start `librarian app` against his real home
  until the install with him.
- Never open audio under `~/Documents` (iCloud placeholders download when opened).
- No `--apply`, no `APPLY=1`, no `run_*.py` against a real folder.
- Agents must never print credential values found in a database copy (one did on 17 Dec; masked at once).

## Where things are

- `~/dev/librarian-build/notes`: his rebuild plan, scout reports (`scout/*.md`), the writer's rules, both skeptics'
  results, the window draft.
- `~/dev/librarian-build/out`: `step1/` (real-library and December reports), `quarantine-check/` (the lost-versions list).
- `/Volumes/Extreme SSD/Music/_plan-2026-12-15`: December's plans, journal and scripts (reference only).

## Open items

- `feat/setplan-catalogue-toggle` (1 commit, unmerged): ruled "not merged" on 18 Dec. The new Sets page replaces the
  old set-builder page, which the window cannot reach. The branch is left in place; tell him at the merge.
- The two old call sites that could overwrite a file are closed on `feat/librarian-window` (b9ca6e1): the never-delete
  test's list of known unsafe call sites is empty.
- His one-off jobs (outside the app): 86 Rekordbox rows pointing into iCloud Documents, 11 dead rows, 4 missing iCloud
  WAVs, 7,422 "._" files, Rekordbox backups on the gig SSD, 39 files with two Rekordbox rows, 397 true copies in the
  library (the Duplicates page will offer them).
- Unsettled: the older export file on DIBSSS reads as 3,045 tracks against 8,048 in the newer one.
