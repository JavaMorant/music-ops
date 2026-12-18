"""Review fixes on step 1 (duplicate rules): the reviewer's exact inputs.

Each test here failed on f779cf0 and pins one finding of the step-1 review.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from librarian import organise
from librarian import versions as V
from librarian.dedup_v2 import FileInfo, plan_groups
from librarian.identity import Identity

from test_dedup_version_safe import drops, fi, reviews, wav


# ------------------------------------------- must-fix 1: the MBID never widens

@pytest.mark.parametrize("a,b", [
    (("Song Amapiano Edit", "A"), ("Song Afro Edit", "A")),
    (("Song Jersey Club", "A"), ("Song", "A")),
    (("Song Remix Jersey", "A"), ("Song Remix", "A")),
    (("Song A x Song B", "A"), ("Song A", "A")),
    (("Song", "A"), ("Song", "Cover Band")),
])
def test_one_mbid_never_merges_different_core_titles_or_artists(a, b):
    x = fi(a[0], a[1], name="x", mbid="mbid-1")
    y = fi(b[0], b[1], name="y", mbid="mbid-1")
    groups = plan_groups([x, y])
    assert drops(groups) == [] and reviews(groups) == []


def test_one_mbid_never_merges_untagged_files_with_different_names():
    x = FileInfo(Path("/l/A - Song Acoustic.mp3"), "A", "Song", mbid="mbid-1",
                 length_s=200.0, size=10, title_source="acoustid")
    y = FileInfo(Path("/l/A - Song.mp3"), "A", "Song", mbid="mbid-1",
                 length_s=200.0, size=10, title_source="acoustid")
    assert drops(plan_groups([x, y])) == []


def test_acoustid_junk_name_and_tagged_name_are_not_merged_by_the_mbid(tmp_path):
    """The old T7: 'Promiscuous' and 'track 07' shared an MBID and one was
    dropped on the fingerprint alone. The files' own titles differ."""
    ident = Identity("Nelly Furtado", "Promiscuous", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "Promiscuous.mp3", 240.0)
    b = wav(tmp_path / "b" / "track 07.mp3", 240.5)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert drops(groups) == []


def test_acoustid_artist_does_not_replace_the_files_own_artist(tmp_path):
    """With a lookup, FileInfo.artist is the canonical artist for both files;
    the dedup identity still uses each file's own (filename) artist."""
    ident = Identity("A", "Song", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "A - Song.mp3", 200.0)
    b = wav(tmp_path / "b" / "Cover Band - Song.mp3", 200.0)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert drops(groups) == [] and reviews(groups) == []


def test_one_mbid_and_the_same_own_title_and_artist_is_still_one_drop(tmp_path):
    ident = Identity("Nelly Furtado", "Promiscuous", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "Nelly Furtado - Promiscuous.mp3", 240.0)
    b = wav(tmp_path / "b" / "Nelly Furtado - Promiscuous.mp3", 240.5)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert len(drops(groups)) == 1


def test_two_different_mbids_are_never_same():
    """An MBID may only split: two files the fingerprint calls different
    recordings are at most review, even with equal titles and lengths."""
    groups = plan_groups([fi("Song", name="x", mbid="M1"), fi("Song", name="y", mbid="M2")])
    assert drops(groups) == [] and len(reviews(groups)) == 1


# ------------------------- must-fix 2: NFKC brackets reach the signature too

@pytest.mark.parametrize("a,b", [
    ("Song（Jersey Club）", "Song"),
    ("Song（DJ A Remix）", "Song（DJ B Remix）"),
    ("Song（Amapiano Remix）", "Song（Afro House Remix）"),
    ("Song［Acoustic］", "Song"),
    ("Song ﹙Acoustic﹚", "Song"),
    ("Song ⑴", "Song"),
    ("Song ｛Acoustic｝", "Song"),
])
def test_compatibility_brackets_are_qualifiers(a, b):
    assert V.signature(a) != V.signature(b)
    groups = plan_groups([fi(a, name="x"), fi(b, name="y")])
    assert drops(groups) == [] and reviews(groups) == []


def test_compatibility_brackets_in_an_untagged_filename_are_qualifiers():
    x = FileInfo(Path("/l/A - Song（Jersey Club）.mp3"), "A", "Song（Jersey Club）",
                 length_s=200.0, size=10, title_source="filename")
    y = FileInfo(Path("/l/A - Song.mp3"), "A", "Song", length_s=200.0, size=10,
                 title_source="filename")
    assert drops(plan_groups([x, y])) == []


def test_compatibility_brackets_in_the_filename_count_beside_a_tag_title():
    x = FileInfo(Path("/l/A - Song（Jersey Club）.mp3"), "A", "Song", tag_title="Song",
                 length_s=200.0, size=10)
    y = FileInfo(Path("/l/A - Song.mp3"), "A", "Song", tag_title="Song",
                 length_s=200.0, size=10)
    assert drops(plan_groups([x, y])) == []


def test_fullwidth_feat_is_a_soft_credit_in_title_and_artist():
    assert V.signature("Song （ｆｅａｔ． B）") == V.signature("Song (feat. B)")
    assert V.signature("Song ｆｔ B") == V.signature("Song ft B")
    assert V.split_artist("Ａ ｆｔ． B") == V.split_artist("A ft. B")


def test_fullwidth_copy_of_the_same_title_still_merges():
    """Folding is not a split by itself: the same qualifier in fullwidth and
    ASCII brackets is the same signature."""
    assert V.signature("Song（Intro Dirty）") == V.signature("Song (Intro Dirty)")
    assert len(drops(plan_groups([fi("Song（Intro Dirty）", name="x"),
                                  fi("Song (Intro Dirty)", name="y")]))) == 1


# ------------------- should-fix: every noise entry is in a test (R4)

@pytest.mark.parametrize("noisy", [
    "Song (Music Video)", "Song (Lyrics Video)", "Song (Lyric)", "Song (Audio)",
    "Song (Official)", "Song (Visualiser)", "Song (Full Song)", "Song (Full Version)",
    "Song (kbps)", "Song (128 kbps)", "Song (192kbps)",
])
def test_remaining_noise_entries_are_ignored(noisy):
    assert V.signature(noisy) == V.signature("Song")
    assert len(drops(plan_groups([fi(noisy, name="a"), fi("Song", name="b")]))) == 1


def test_every_noise_phrase_is_covered_by_a_test():
    """Guard: the noise list cannot grow without this file (or the T-noise
    tests) naming the new entry."""
    covered = {"official music video", "official video", "music video", "lyric video",
               "lyrics video", "lyrics", "lyric", "official audio", "audio", "visualizer",
               "visualiser", "hd", "hq", "4k", "full song", "full version", "official",
               "free download", "free dl", "320kbps", "320", "kbps", "mp3", "wav", "flac",
               # N3a: record-pool names found at least three times in his Collection
               # (counted on a copy, 18 Dec 2026: djcity 13, bpm supreme 4, muzik junkies 8)
               "djcity", "bpm supreme", "muzik junkies"}
    assert set(V.NOISE_PHRASES) == covered


# ---- N3a: record-pool names inside a qualifier are noise (window rulings, 18 Dec 2026)

@pytest.mark.parametrize("pooled,plain", [
    ("Song (DJcity Intro Dirty)", "Song (Intro Dirty)"),
    ("Song (BPM Supreme Clean)", "Song (Clean)"),
    ("Song (Muzik Junkies Edit)", "Song (Edit)"),
    ("Song (DJcity)", "Song"),
])
def test_pool_names_in_a_qualifier_are_ignored(pooled, plain):
    assert V.signature(pooled) == V.signature(plain)
    assert len(drops(plan_groups([fi(pooled, name="a"), fi(plain, name="b")]))) == 1


def test_pool_edits_whose_lengths_differ_by_more_than_two_seconds_stay_apart():
    """Two pools' edits of one song: same words once the pool names go, but lengths
    2.5 s apart are never "same" (at most review); 20 s apart they are different."""
    a = fi("Song (DJcity Intro Dirty)", name="a", length=200.0)
    b = fi("Song (BPM Supreme Intro Dirty)", name="b", length=202.5)
    c = fi("Song (Muzik Junkies Intro Dirty)", name="c", length=222.0)
    assert drops(plan_groups([a, b])) == [] and len(reviews(plan_groups([a, b]))) == 1
    groups = plan_groups([a, c])
    assert drops(groups) == [] and reviews(groups) == []


# ---- should-fix: source words are noise only as a trailing qualifier

@pytest.mark.parametrize("a,b", [
    ("Official Girl", "Girl"), ("Audio Love", "Love"), ("Lyrics Of Love", "Of Love"),
    ("HD Love", "Love"), ("Music Video Star", "Star"),
])
def test_source_words_inside_a_title_are_part_of_it(a, b):
    groups = plan_groups([fi(a, name="x"), fi(b, name="y")])
    assert drops(groups) == [] and reviews(groups) == []


@pytest.mark.parametrize("noisy", ["Song Official Video", "Song Official Audio",
                                   "Song Lyrics", "Song HD", "Song - Official Video"])
def test_trailing_unbracketed_source_words_are_still_noise(noisy):
    assert len(drops(plan_groups([fi(noisy, name="x"), fi("Song", name="y")]))) == 1


# ---- should-fix: a number belongs to its word (a split-only extension of R3)

@pytest.mark.parametrize("a,b", [
    ("Song (Intro 16 Outro 8)", "Song (Outro 16 Intro 8)"),
    ("Song (Remix 2) (Edit 1)", "Song (Edit 2) (Remix 1)"),
])
def test_numbers_moved_between_words_are_different(a, b):
    assert V.signature(a) != V.signature(b)
    groups = plan_groups([fi(a, name="x"), fi(b, name="y")])
    assert drops(groups) == [] and reviews(groups) == []


@pytest.mark.parametrize("a,b", [
    ("Song (Intro 16 Outro 8)", "Song (Intro 16) (Outro 8)"),
    ("Song (2011 Remaster)", "Song (Remaster 2011)"),
])
def test_the_same_word_number_pairs_in_another_order_still_match(a, b):
    """Pairing only adds a split; numbers still compare in order (R3), so
    '(Edit 1) (Remix 2)' against '(Remix 2) (Edit 1)' stays different."""
    assert V.signature(a) == V.signature(b)


# ---- should-fix: filename version labels beside a tag title (cheap cases)

def _tagged(stem, title="Song"):
    return FileInfo(Path(f"/l/{stem}.mp3"), "A", title, tag_title=title,
                    length_s=200.0, size=10)


@pytest.mark.parametrize("a,b", [
    ("A - Song – Acapella", "A - Song"),          # en dash tail
    ("A - Song — Instrumental", "A - Song"),      # em dash tail
    ("Song - Instrumental", "Song"),              # no artist part
    ("Song - Instrumental", "A - Song"),
])
def test_a_filename_tail_after_the_tag_title_is_a_qualifier(a, b):
    groups = plan_groups([_tagged(a), _tagged(b)])
    assert drops(groups) == [] and reviews(groups) == []


def test_the_same_filename_tail_on_both_copies_still_merges():
    assert len(drops(plan_groups([_tagged("Song - Instrumental"),
                                  _tagged("Song - Instrumental (1)")]))) == 1


@pytest.mark.parametrize("a,b", [
    # Real library (E1): the same recording under another naming habit.
    ('Pharrell Williams - Happy - From "Despicable Me 2"', "Pharrell Williams - Happy"),
    ("J Hus - Massacre - A COLORS SHOW", "J Hus - Massacre"),
])
def test_an_unhinted_filename_tail_is_not_mined(a, b):
    assert len(drops(plan_groups([_tagged(a, "T"), _tagged(b, "T")]))) == 1


def test_a_title_that_holds_the_artist_does_not_mine_a_truncated_stem():
    """Real library (E1): no artist field, title 'Artist - Title (Remix)', and
    a copy whose filename was cut short. Still a review pair, as before."""
    t = "Jamie Jones - Hungry For The Power (Jamie Jones Ridge Street Remix)"
    x = FileInfo(Path(f"/l/{t}.mp3"), "", t, tag_title=t, length_s=406.0, size=6509621)
    y = FileInfo(Path("/l/Jamie Jones - Hungry For The Power (Jamie Jo.mp3"), "",
                 t + " (128 kbps)", tag_title=t + " (128 kbps)", length_s=406.0, size=6518231)
    groups = plan_groups([x, y])
    assert drops(groups) == [] and len(reviews(groups)) == 1


@pytest.mark.xfail(strict=True, reason="R3: unbracketed filename words beside a tag title "
                   "are not mined; mining an unhinted ' - X' tail split 15 true copies "
                   "on the real library (lead's decision)")
def test_gap_an_unhinted_filename_tail_beside_the_tag_title():
    groups = plan_groups([_tagged("A - Song - Amapiano"), _tagged("A - Song")])
    assert drops(groups) == []


def test_an_en_dash_tag_tail_reads_like_a_hyphen_tail():
    assert V.signature("Song – Radio Edit") == V.signature("Song - Radio Edit")


# ---- should-fix (test gap c): order independence across classes and scopes

def test_order_independence_with_review_links_across_classes_and_scopes():
    import random

    from test_dedup_version_safe import outcome

    files = []
    for t in ("Song", "Song (feat. B)", "Song (Original Mix)", "Song (Intro Dirty)",
              "Other", "Other (2011)"):
        for i, (length, ext, mbid) in enumerate([(200.0, "mp3", None), (201.0, "mp3", "M1"),
                                                  (209.0, "mp4", None), (None, "mp3", None),
                                                  (230.0, "m4a", "M2")]):
            files.append(FileInfo(Path(f"/lib/{i}/{t}.{ext}"), "A", t, tag_title=t,
                                  length_s=length, size=1000 + i, mbid=mbid))
    base = outcome(plan_groups(files))
    rng = random.Random(7)
    for _ in range(10):
        shuffled = files[:]
        rng.shuffle(shuffled)
        assert outcome(plan_groups(shuffled)) == base
    groups = plan_groups(files)
    seen = [g.keep.path for g in groups] + [d.path for g in groups for d in g.drops]
    assert sorted(seen) == sorted(f.path for f in files)
    assert reviews(groups), "the set must exercise review links"


# ---- R3b: known version and stem words directly after the tag title's text

@pytest.mark.parametrize("a,b,title", [
    ("A - Song Instrumental", "A - Song", "Song"),
    ("A - Song Clean", "A - Song Dirty", "Song"),
    ("A - Song-Instrumental", "A - Song", "Song"),
    ("A - Song-vocals", "A - Song-drums", "Song"),
    ("A - Song_vocals", "A - Song_drums", "Song"),
    ("Song - Clean", "Song - Dirty", "Song - Instrumental"),
])
def test_known_version_words_after_the_tag_title_in_the_filename_split(a, b, title):
    groups = plan_groups([_tagged(a, title), _tagged(b, title)])
    assert drops(groups) == [] and reviews(groups) == []


@pytest.mark.parametrize("a,b,title", [
    ("A - Song (Radio Edit)", "Song – Radio Edit", "Song"),
    ("A - Song Instrumental", "A - Song Instrumental (1)", "Song Instrumental"),
    ("A - Each Other", "A - Each Other (1)", "Each Other"),
    ("A - Live", "A - Live (1)", "Live"),
    ("A - Song - Instrumental", "A - Song Instrumental", "Song - Instrumental"),
])
def test_known_version_words_after_the_tag_title_still_merge_true_copies(a, b, title):
    assert len(drops(plan_groups([_tagged(a, title), _tagged(b, title)]))) == 1


def test_a_version_word_in_both_tag_title_and_filename_is_counted_once():
    assert V.signature("Song Instrumental", "A - Song Instrumental").words == ("instrumental",)
    assert V.signature("Song - Instrumental", "Song - Instrumental").words == ("instrumental",)
    assert V.signature("Song (Instrumental)", "A - Song Instrumental").words == ("instrumental",)
