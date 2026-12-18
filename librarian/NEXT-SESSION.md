# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Fri 18 Dec 2026 05:46. He is travelling: the Mac is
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
  `~/dev/librarian-build/bin/lpy-win`), pushed at b06a5b8 with `main` merged in.
  - Built: the foundation (settings, guarded routes, Rekordbox facts from snapshots, jobs, cache, Home, Runs, the
    `librarian app` command and bundle writer), New music up to the preview, Duplicates up to the preview.
  - Running when this was written: run `wf_b7e1b72e-431`, script `~/dev/librarian-build/work/window-apply.js`:
    filing (the COPY-IN action, Rekordbox edits, undo), then setting aside (writer edits 6 and 7, "clear from
    Downloads"), then one review of both pages, a fix round and a recheck. If it was cut off, run the script again
    with that run id: finished stages come back from the journal.
  - After it: a second, narrower gate review by the lead of what the apply paths added to the engine and the writer
    (COPY-IN, the track-add rehearsal, edits 6 and 7, their undo); the small points in
    `~/dev/librarian-build/notes/polish-list.md`; merge into `main`; then the install with him (a stable checkout on
    `main` with its own venv, the Dock app) and the first real batches.
- Not started: sets written into Rekordbox; the History page reading safe copies (target Wed 30 Dec).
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
- Every dev-time Python run goes through `~/dev/librarian-build/bin/lpy` (or `lpy-rb` for the writer's worktree).
  Its guard blocks the real Rekordbox folders, the sticks' PIONEER folders, `~/Documents`, and any file change
  outside the build folder, the build worktrees and temp folders.
  Suite: `cd librarian && ~/dev/librarian-build/bin/lpy -m pytest -q -p no:cacheprovider`
- Never start `librarian serve` bare: its pages open the live Rekordbox database and the sticks.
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
