# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Fri 18 Dec 2026 13:07. He is travelling: the Mac is
with him (on battery since 12:27 on 18 Dec); the SSD and the sticks are not connected.

## State

- Step 1, duplicate rules: DONE, on `main` since 17 Dec (merge 5dc758e).
- Step 2, Rekordbox writer: DONE, on `main` since 18 Dec (merge c00e8d1). Rules:
  `~/dev/librarian-build/notes/rb-writer-rulings.md` (version 4, then "Version 5 additions"). Gate review:
  `~/dev/librarian-build/notes/rb-gate-fable.json`. It has NOT run on his real library. The supervised first run
  comes first: `~/dev/librarian-build/out/step2/first-run-runbook.md` (with `first_run_check.py`). It needs him at the
  Mac for about twenty minutes, the SSD plugged in, Rekordbox closed, the sticks unplugged, mains power.
- Step 3, the window: rules in `~/dev/librarian-build/notes/window-rulings.md` (read its last four sections first:
  "Nothing he made in Rekordbox is left behind", "The Dock icon (G9a)", "The first-run latch (G14)", "After the review
  of nothing left behind"). Branch `feat/librarian-window` in `~/dev/music-ops-wt-lib-win` (wrapper
  `~/dev/librarian-build/bin/lpy-win`), pushed at 8d5dc80 (the lead's suite run: 1069 passed, 3 skipped, 2 expected
  failures).
  - Built and reviewed on made-up data: the foundation; New music (scan, genres, preview, filing, clearing copies he
    already has, undo); Duplicates (scan, preview, set aside, undo); "nothing left behind" (writer edits 8, 9 and 10:
    My Tags and history follow, a cleared copy's entry takes the library copy when the audio is the same, with the
    engine checking the audio itself); the words pass (names, never database IDs).
  - Running when this was written: run `wf_e2b1622d-652`, script `~/dev/librarian-build/work/ruled-merge.js` with
    `only: 'ruled'`: one builder for the rulings after the review and the first-run latch G14. If it was cut off:
    read `git -C ~/dev/music-ops-wt-lib-win log` (it commits each item), then start the script again with the same
    arguments (the builder is told to carry on from what it finds).
- Step 4, Sets and History: built and reviewed on made-up data and on a copy of his database. Branch
  `feat/librarian-sets-history` in `~/dev/music-ops-wt-lib-sets` (wrapper `lpy-sets`), pushed at cb919fd (the
  builder's suite run: 1063 passed). Rules: `~/dev/librarian-build/notes/sets-history-rulings.md`. The Dock icon's
  script is on this branch too (`librarian app-bundle`); the install steps are in
  `~/dev/librarian-build/notes/install-checklist.md`.
- After the running builder, in order:
  1. The lead runs the suite on `feat/librarian-window` and pushes.
  2. The merge builder: the same script with `only: 'merge'`, `sets_tip: 'cb919fd'` and `prev` set to the first
     builder's report (from that run's `journal.jsonl`). It merges `feat/librarian-sets-history` into
     `feat/librarian-window` and drives the whole app on made-up data (screenshots in `out/window/merged/`).
  3. The lead's checks (suite, screenshots), push.
  4. The safety gate: `~/dev/librarian-build/work/gate2.js` with `args: {tip, notes}` (Fable, with an Opus
     fallback; then an Opus fix round and a recheck).
  5. The runbook for the first run gets the gate's additions; merge into `main`; push.
  6. With him: the supervised first run (at its end the lead sets `first_run_passed: true` in the settings file by
     hand), then the install by the checklist, then the real filing and clearing of his Downloads.
- The worktrees `~/dev/music-ops-wt-lib` and `~/dev/music-ops-wt-lib-rb` are no longer needed (their branches are on `main`).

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
- Never start `librarian serve` bare: its pages open the live Rekordbox database and the sticks. Do not start
  `librarian app` against his real home either until the install with him.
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
- Two old call sites can overwrite a file (ingest's raw rename, the upload handler's replace): held open by a strict
  expected-failure test (`tests/test_never_delete_package.py`, `KNOWN_UNSAFE`). The merge builder is asked to close
  both (point 7 of its brief); if it leaves them, the gate's fix round takes them.
- His one-off jobs (outside the app): 86 Rekordbox rows pointing into iCloud Documents, 11 dead rows, 4 missing iCloud
  WAVs, 7,422 "._" files, Rekordbox backups on the gig SSD, 39 files with two Rekordbox rows, 397 true copies in the
  library (the Duplicates page will offer them).
- Unsettled: the older export file on DIBSSS reads as 3,045 tracks against 8,048 in the newer one.
