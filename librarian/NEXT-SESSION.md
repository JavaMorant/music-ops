# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Fri 18 Dec 2026 08:52. He is travelling: the Mac is
with him, on mains when he plugs it in; the SSD and the sticks are not connected.

## State

- Step 1, duplicate rules: DONE, on `main` since 17 Dec (merge 5dc758e).
- Step 2, Rekordbox writer: DONE, on `main` since 18 Dec (merge c00e8d1). Rules:
  `~/dev/librarian-build/notes/rb-writer-rulings.md` (version 4). Gate review:
  `~/dev/librarian-build/notes/rb-gate-fable.json`. It has NOT run on his real library. The supervised first run
  comes first: `~/dev/librarian-build/out/step2/first-run-runbook.md` (with `first_run_check.py`). It needs him at the
  Mac for about twenty minutes, the SSD plugged in, Rekordbox closed, the sticks unplugged, mains power.
- Step 3, the window: rules in `~/dev/librarian-build/notes/window-rulings.md` (with the additions N1a to N8 from a dry
  run on his real Downloads). Branch `feat/librarian-window` in `~/dev/music-ops-wt-lib-win` (wrapper
  `~/dev/librarian-build/bin/lpy-win`), pushed at 5c1d8cb (suite 943 passed, 3 skipped, 2 expected failures).
  - Built and reviewed on made-up data: the foundation, New music (scan, genres, preview, filing with the COPY-IN
    action, Rekordbox rows following, new rows with genre and playlist place, undo), "clear from Downloads", and
    Duplicates (scan, preview, set aside with writer edits 6 and 7, undo). Review, fix round and recheck: run
    `wf_b7e1b72e-431`; results in that run's journal, screenshots in `~/dev/librarian-build/out/window/apply/`.
  - Running when this was written: run `wf_3c225a17-111`, script `~/dev/librarian-build/work/fix2-and-reads.js`:
    fix round 2 (rulings U1, U2, N3b-1, W5a, W13a: an interrupted undo always finishes, true words after an undo,
    clean and dirty edits are versions, a refused run leaves no stray backup, plays taken back per copy); one skeptic
    reading the DRAFT rulings "Nothing he made in Rekordbox is left behind" (edits 8, 9 and 10); and two read-only
    fact-finders for History and Sets (`notes/scout/history.md`, `notes/scout/sets.md`). If it was cut off, run the
    script again with that run id: finished agents come back from the journal.
  - WHY the draft rulings: on a copy of his database, his 196 Downloads entries are the ones he uses (194 in his
    playlists, all with a hot cue, 60 with history) and their library twins are mostly bare but 122 carry My Tags.
    Clearing or setting aside as built leaves that work on the spare entry. Counts: `work/factcheck/`.
  - After it, in order: apply the skeptic's findings to the draft rulings (once; no second read); one builder for
    "nothing left behind"; a words pass (the polish list, database IDs to names, short locations) and the Dock
    icon's script (ruling G9a); the lead's checks; the second safety gate (Fable) on everything the apply paths added
    to the engine and the writer; fixes and a recheck; merge into `main`; then the install with him (a stable checkout
    on `main` with its own venv, the Dock app) and the first real batches.
- Step 4, Sets and History (target Wed 30 Dec): fact-finding running. They are built in
  `~/dev/music-ops-wt-lib-sets` (branch `feat/librarian-sets-history`, from 5c1d8cb; wrapper `lpy-sets`), beside the
  gate, once the lead has written their rulings from the two scout reports.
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

- `feat/setplan-catalogue-toggle` (1 commit, unmerged) touches the set-builder page; settle it before the sets step.
- Two old call sites can overwrite a file (ingest's raw rename, the upload handler's replace): held open by a strict
  expected-failure test; fix them with the window step.
- His one-off jobs (outside the app): 86 Rekordbox rows pointing into iCloud Documents, 11 dead rows, 4 missing iCloud
  WAVs, 7,422 "._" files, Rekordbox backups on the gig SSD, 39 files with two Rekordbox rows, 397 true copies in the
  library (the Duplicates page will offer them).
- Unsettled: the older export file on DIBSSS reads as 3,045 tracks against 8,048 in the newer one.
