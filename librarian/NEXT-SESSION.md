# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Thu 17 Dec 2026 12:39, at the stop for his travel
(he said "go until 12:50"; the Mac went onto battery at about 12:38 and goes with him).

## State at the stop

- Step 1, duplicate rules: DONE and MERGED into `main` (merge 5dc758e, pushed). Suite on `main`: 500 passed, 3 skipped,
  2 expected failures. The worktree `~/dev/music-ops-wt-lib` (branch `feat/librarian-dedupe-rules`) is no longer needed.
- Step 2, Rekordbox writer: branch `feat/librarian-rb-db` in `~/dev/music-ops-wt-lib-rb` (wrapper
  `~/dev/librarian-build/bin/lpy-rb`), pushed up to 0208ff6. Rules: `~/dev/librarian-build/notes/rb-writer-rulings.md`
  (version 4, final after two reads). Workflow run `wf_f48b62a2-b04`, script
  `~/dev/librarian-build/work/step2-workflow-v4.js`, stopped by the lead at the travel stop.
  - Done and committed: the core (`rb_db.py`, `rb_probes.py`, `rb_run.py`, `rb_undo.py`, tests incl. a copy of his
    real database) and the engine running and undoing database plans.
  - UPDATE 12:46, final state at the stop: the lead stopped the run at 12:45 with the worktree CLEAN at 5d92855
    (11 commits, pushed). The second builder had also committed the "one door" changes, the two commands
    (`rekordbox-status`, `rekordbox-edits`), the engine tests on a copy of his real database and a first-run rehearsal
    (`~/dev/librarian-build/out/step2/rehearsal.md`). Lead's own run of the branch's suite at the stop: 385 passed,
    3 skipped. The second builder never filed its report, so treat its list as unchecked: the next thing is the
    independent review, not more building.
  - To resume: first merge `main` into the branch (step 1 landed after it branched; `webapp/app.py` and `organise.py`
    were touched by both), then relaunch the same script WITHOUT a run id (the builders' brief tells them to read the
    branch, keep what is right and carry on), or resume run `wf_f48b62a2-b04` if this session is still alive.
  - Still to come: the rest of the second builder's list, the independent review, the fix round, the lead's own
    review (the Fable gate), then the supervised first run with him at the Mac (steps in the rules file). Nothing
    writes to his real Rekordbox before that.
- Step 3 onward, the window: draft rules in `~/dev/librarian-build/notes/window-rulings-draft.md`. Branch it from
  `main` once step 2 has merged.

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
