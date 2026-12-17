# Librarian December build: next session

START HERE: read `librarian/PROGRESS.md` (newest first), then the Decision Spec at
`~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`.

## State (Thu 17 Dec 2026 11:15)

- Branch `feat/librarian-dedupe-rules` in `~/dev/music-ops-wt-lib`, based on the remote `main` (7b3d4cc).
  Local `main` in `~/dev/music-ops-wt-serve` is 3 commits behind the remote (site-only commits): fast-forward it
  before merging a step.
- One branch per step, merged after a green suite and a reviewer pass (his rebuild plan). Nothing pushed yet.
- `feat/setplan-catalogue-toggle` (1 commit, unmerged) touches the set-builder page; settle it before the sets step.

## Safety rules that carry over

- Rekordbox is usually running. Never open the live `master.db` or anything under `/Volumes/*/PIONEER`. Read copies
  only: read-only masters in `~/dev/librarian-build/fixtures`, copied before opening.
- Every dev-time Python run goes through `~/dev/librarian-build/bin/lpy`. Its guard blocks the real Rekordbox
  folders, the sticks' PIONEER folders, `~/Documents`, and any file change outside the build folder, the build
  worktree and temp folders. Suite: `cd librarian && ~/dev/librarian-build/bin/lpy -m pytest -q -p no:cacheprovider`
- Never start `librarian serve` bare: its pages open the live Rekordbox database and the sticks. A scout did this on
  17 Dec at 07:12; five "._" files appeared on the sticks and nothing else changed.
- Never open audio under `~/Documents` (iCloud placeholders download when opened).
- No `--apply`, no `APPLY=1`, no `run_*.py` against a real folder.

## Where things are

- `~/dev/librarian-build/notes`: his rebuild plan and the scout reports (`scout/*.md`).
- `~/dev/librarian-build/out`: reports the build produces.
- `/Volumes/Extreme SSD/Music/_plan-2026-12-15`: December's plans, journal and scripts (reference only).

## Open items

- Step 1 result and review (see PROGRESS.md).
- Rekordbox writer: rulings, skeptics, builder, Fable review, then the first real run with him watching.
- His one-off jobs (outside the app): 86 Rekordbox rows pointing into iCloud Documents, 11 dead rows, 4 missing iCloud
  WAVs, 7,422 "._" files, Rekordbox backups sitting on the gig SSD.
- Unsettled: the older export file on DIBSSS reads as 3,045 tracks against 8,048 in the newer one.
