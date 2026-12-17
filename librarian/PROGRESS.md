# Librarian December build: progress

Newest first. Times come from the clock.

## Thu 17 Dec 2026 12:14: step 1 (duplicate rules) reviewed and passed

- Independent reviewer: 3,066 real pairs from his library and 156 invented ones. It found 14 wrong merges, all in two
  edge paths that none of his files use today (the AcoustID fingerprint path, and full-width brackets), plus five
  smaller points. Fixer: both closed with tests that failed first; four of the smaller points closed. Recheck: pass.
- One more ruling from the lead (R3b), built and tested: a known version or stem word straight after the title in a
  file name counts even when the tags do not carry it ("Song-vocals" against "Song-drums", "Song Clean" against
  "Song Dirty"). This is the stems case that December's run got wrong.
- Lead's own check: suite 500 passed, 3 skipped, 2 expected failures; 19 of 19 hand-picked pairs judged correctly
  (versions apart, doubtful pairs to review, true copies together). Real-library report unchanged by the last fix:
  378 groups of true copies, 397 files, 79 for his eye.
- Still open on purpose (each pinned by an expected-failure test): an unknown word after a dash in a file name is not
  read as a version ("A - Song - Amapiano" with tag "Song"); two old call sites that can overwrite a file (ingest's raw
  rename, the upload handler), to be fixed with the window step.
- Next for this branch: merge into `main` and push.

## Thu 17 Dec 2026 11:52: duplicate rules built, under review; Rekordbox writer building

- Step 1 (duplicate rules): both builders finished, 8 commits on `feat/librarian-dedupe-rules`. Suite 432 passed,
  3 skipped, 1 expected failure (two old upload/ingest call sites that can overwrite a file, held open on purpose).
  The twelve-version fixture: 7 wrongly quarantined before, 0 now. On his real library's metadata (read from a copy of
  Rekordbox's database): 378 groups of true copies, 397 files, 80 more for his eye, 0 rule violations. Reports in
  `~/dev/librarian-build/out/step1/`. An independent reviewer is attacking it now; then a fixer and one recheck.
- The search for December's quarantined versions is done: of 7,135 files, 46 look like a different version by name;
  35 of those survive on a USB or in iCloud; 11 files (10 tracks) survive nowhere. List:
  `~/Skye/00-Inbox/dj-quarantine-check-2026-12-17.md`, tables in `~/dev/librarian-build/out/quarantine-check/`.
- Step 2 (Rekordbox writer): two skeptics tested my first rules (21 changes, nothing unbuildable). Final rules:
  `~/dev/librarian-build/notes/rb-writer-rulings.md` (version 2). Builder workflow started 11:50 on
  `feat/librarian-rb-db` in `~/dev/music-ops-wt-lib-rb` (run wf_94484cf8-7b1): re-read, core, engine, review, fix, recheck.
- Needs him: close Rekordbox for two minutes (to see whether its helper quits); say whether the 35 surviving versions
  should be copied off the sticks onto the SSD.
- Next: my own review of the writer before its first real run; then the window (draft rules in
  `~/dev/librarian-build/notes/window-rulings-draft.md`).

| Target | What | State |
|---|---|---|
| Sat 19 Dec | Duplicate rules (versions, non-Latin titles, length) | built, in review |
| Tue 22 Dec | Rekordbox writer, proven on copies, then one real run with him watching | building |
| Sun 27 Dec | The window: new music in and duplicates, from a double-click | draft rules written |
| Wed 30 Dec | Sets written into Rekordbox; history reading safe copies | not started |
| Thu 31 Dec | He runs the whole loop | not started |

ETA to full completion: Thu 31 Dec 2026.

## Thu 17 Dec 2026 11:15: build started

- Decided (grill closed about 11:00, his words "defaults, now workkk"): for Awande only, on his Mac, usable before
  1 Jan 2027. Decision Spec: `~/Skye/00-Inbox/grill-dj-librarian-app-2026-12-17.md`.
- Step 1 (duplicate rules) running on `feat/librarian-dedupe-rules` in `~/dev/music-ops-wt-lib`, based on the remote
  `main` (7b3d4cc). Suite at the start: 271 passed, 3 skipped.
- Also running: a read-only search of both USBs, the NAS and the iCloud copy for December's quarantined files that
  looked like distinct versions.
- Next: rulings for the Rekordbox writer, two skeptics on them, then its builder.

| Target | What | State |
|---|---|---|
| Sat 19 Dec | Duplicate rules (versions, non-Latin titles, length) | running |
| Tue 22 Dec | Rekordbox writer, proven on copies, then one real run with him watching | rulings being written |
| Sun 27 Dec | The window: new music in and duplicates, from a double-click | not started |
| Wed 30 Dec | Sets written into Rekordbox; history reading safe copies | not started |
| Thu 31 Dec | He runs the whole loop | not started |

ETA to full completion: Thu 31 Dec 2026.
