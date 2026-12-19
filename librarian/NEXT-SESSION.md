# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`. Written Sat 19 Dec 2026 07:59. The Mac is with him; it
went back on battery at 07:05 on 19 Dec and reached 40% at 07:57, where the lead stopped the work. The SSD is not mounted (the lead ejected it on 18 Dec at 17:32: he unplugs
it and plugs it back in to use it); the sticks are not connected.

## State

- Step 1, duplicate rules: DONE, on `main` since 17 Dec (merge 5dc758e).
- Step 2, Rekordbox writer: DONE, on `main` since 18 Dec (merge c00e8d1). Rules:
  `~/dev/librarian-build/notes/rb-writer-rulings.md` (version 4, then "Version 5 additions"). Gate review:
  `~/dev/librarian-build/notes/rb-gate-fable.json`. It has NOT run on his real library. The supervised first run
  comes first, by the new sheet `~/dev/librarian-build/out/first-run/runbook.md` (the old one in `out/step2/` is for
  an earlier state of the code). It needs him at the Mac for about 45 minutes, the SSD plugged in, Rekordbox closed
  when the sheet says, the sticks unplugged, mains power.
- Steps 3 and 4, the app: ON `main` since 19 Dec (merge d120ad0, tag **`librarian-first-run`**, both pushed). The
  code is `feat/librarian-window` at 10cb7d1 (`~/dev/music-ops-wt-lib-win`, wrapper
  `~/dev/librarian-build/bin/lpy-win`; pushed). The lead's own suite runs on 10cb7d1 and on the merge: 1307 passed,
  3 skipped, 1 expected failure. Rules: `~/dev/librarian-build/notes/window-rulings.md` (read its last sections
  first, from "Nothing he made in Rekordbox is left behind" to "After the recheck") and
  `notes/sets-history-rulings.md`.
  - Built and reviewed on made-up data, each with an independent review and a fix round: six pages (Home, New music,
    Duplicates, Sets, History, Runs); filing and clearing with "nothing left behind" (writer edits 6 to 10; the engine
    proves an entry's audio itself before it moves); set aside; sets written as playlists; History reading snapshots;
    the first-run latch G14 (no page can change anything until the settings file says `first_run_passed` true, set by
    hand); the old pages closed inside the app (G15) and `librarian serve` closed (G15a); nothing in the package can
    replace a file; the Dock icon's script (`librarian app-bundle`, install steps in
    `~/dev/librarian-build/notes/install-checklist.md`).
  - Gated: the second safety gate (Fable, run `wf_02be9655-e80`, at c30ae1b) said "ready for the supervised first
    run" (`~/dev/librarian-build/out/gate2/gate-result.txt`, with its additions for the first-run sheet); two fix
    rounds (`out/gate2/fixer-report.txt`, `fixer2-report.txt`); the independent recheck at 10cb7d1 said **pass**
    (`out/gate2/recheck-report.txt`). What the gate and the recheck passed is exactly what the tag holds.
  - Ruled on 19 Dec, NOT built (`window-rulings.md`, "After the recheck": four small points, none needed for the
    first run). They are built AFTER the first run: `Workflow({scriptPath:
    '~/dev/librarian-build/work/gate2-fix3.js'})`, no arguments (one Opus builder, one independent Opus check), then
    the lead's suite run, the merge and a new tag for the pinned checkout.
- RESTARTED on mains on 19 Dec at 08:18 as run `wf_7d016dc3-4c4` (same script and arguments, plus the handoff
  note). If that run is not alive when you read this, the restart recipe below still holds. Before it: stopped at
  40% battery on 19 Dec at 07:58. Run `wf_f5557e09-0f2`
  (`~/dev/librarian-build/work/runbook.js`: the first-run sheet rewritten for this code, its check script, a
  rehearsal on a copy, an independent reader, the mends) was stopped forty minutes into its first stage. Its work is
  kept: the check script in `~/dev/librarian-build/out/first-run/`, the rehearsal harness and records in
  `~/dev/librarian-build/work/first-run/`, and the lead's `work/first-run/HANDOFF.md`. The sheet itself
  (`out/first-run/runbook.md`) and `rehearsal.md` are NOT written yet.
- To restart, on mains: `Workflow({scriptPath: '~/dev/librarian-build/work/runbook.js', args: {tip, additions_file,
  notes}})` with the three arguments of the stopped run (first line of its `journal.jsonl` under
  `~/.claude/projects/-Users-awandedibidi-dev/<session>/subagents/workflows/wf_f5557e09-0f2/`; the lead's notes for
  the writer are `work/runbook-notes.md`), and add to `notes`: "FIRST read `work/first-run/HANDOFF.md`: an earlier
  writer was stopped at 40% battery and left most of the work." Reports afterwards with `notes/showres.py` (labels
  `sheet:write`, `sheet:follow`, `sheet:mend`). Do NOT make `~/dev/librarian-app` while those agents run: an agent
  following the sheet's commands literally must find no real `librarian` command there.
- Then, in order:
  1. Read the sheet, the check script and the reader's verdict; mend what is left.
  2. The pinned checkout for the icon: a plain clone at the tag, `~/dev/librarian-app`, with its own venv holding
     the same package versions as the build venv (`~/dev/librarian-build/bin/lpy -m pip freeze`); then the suite
     there through `~/dev/librarian-build/bin/lpy-app` (expected: 1307 passed, 3 skipped, 1 expected failure).
  3. With him (about 45 minutes at the Mac, SSD plugged in, sticks out, on mains): the suite once more with the SSD
     in; a dry look through the app with the latch off; the supervised first run by the sheet; the latch set by
     hand; one copy cleared and one set written through the app, each looked at in Rekordbox and undone; then the
     first real batches of his Downloads (10, 50, the rest).
  4. After the first run: the four small rulings (`gate2-fix3.js`), then the polish list
     (`~/dev/librarian-build/notes/polish-list.md`).
- The worktrees `~/dev/music-ops-wt-lib`, `~/dev/music-ops-wt-lib-rb` and `~/dev/music-ops-wt-lib-sets` are no longer
  needed (their branches are merged).

## Learned today with Rekordbox closed (11:58 to 12:00)

- Every "rekordbox" process is gone within about 90 seconds of quitting; no helper lingers.
- `master.db-wal` and `-shm` are removed on a clean quit; nothing else holds the database.
- Rekordbox writes its rotating `master.backup.db` at quit.
- A clean copy of the database taken at 12:00 (identical to the live file) is in
  `~/dev/librarian-build/fixtures/rb-snapshot-closed-2026-12-17-1200/`.

## Waiting on him

- A time for the supervised first run: about 45 minutes with him at the Mac (SSD plugged in, sticks unplugged, on
  mains). Asked on 18 and 19 Dec; no answer yet.
- Whether he objects to ruling G16: the app keeps no hidden second copy of a file it only moves (the holding folder
  and the set-aside folder hold the only copy until he empties them). Told on 18 Dec; no answer; built as ruled.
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
  `lpy-app` for the pinned checkout `~/dev/librarian-app` and its own venv; each has its own temp folder).
  For `main` in `~/dev/music-ops-wt-serve`: `LIBRARIAN_WT=~/dev/music-ops-wt-serve` with `lpy-win`'s other settings.
  Its guard blocks the real Rekordbox folders, the sticks' PIONEER folders, `~/Documents`, and any file change
  outside the build folder, the build worktrees and temp folders.
  Suite: `cd librarian && ~/dev/librarian-build/bin/lpy -m pytest -q -p no:cacheprovider`
- `librarian serve` is closed (it prints one sentence and starts nothing) on `main` since the merge; the checkout
  `~/dev/music-ops` is on another branch where it still starts the old pages, so never start it. Do not start
  `librarian app` against his real home until the install with him.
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
  old set-builder page, which the window cannot reach. The branch is left in place; he was told on 19 Dec, with the
  merge.
- The two old call sites that could overwrite a file are closed on `feat/librarian-window` (b9ca6e1): the never-delete
  test's list of known unsafe call sites is empty.
- His one-off jobs (outside the app): 86 Rekordbox rows pointing into iCloud Documents, 11 dead rows, 4 missing iCloud
  WAVs, 7,422 "._" files, Rekordbox backups on the gig SSD, 39 files with two Rekordbox rows, 397 true copies in the
  library (the Duplicates page will offer them).
- Unsettled: the older export file on DIBSSS reads as 3,045 tracks against 8,048 in the newer one.
