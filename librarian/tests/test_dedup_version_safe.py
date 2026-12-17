"""Version-safe dedup (step 1a): only a provable copy is ever quarantined.

A wrong merge loses a version the DJ plays; a missed duplicate costs a few
megabytes. These tests pin the three verdicts (same / review / different), the
version signature, Unicode text keys, the length rule, generic titles, soft
qualifiers, the AcoustID path and the keeper choice.
"""

from __future__ import annotations

import itertools
import wave
from pathlib import Path

import pytest

from librarian import dedup_v2 as D
from librarian import organise
from librarian import versions as V
from librarian.dedup_v2 import FileInfo, plan_groups, summarise
from librarian.identity import Identity
from librarian.model import QUARANTINE


# ---------------------------------------------------------------- helpers

def fi(title, artist="A", *, name=None, length=200.0, size=1000, **kw):
    """A FileInfo whose title is the file's own tag title (the default source)."""
    return FileInfo(path=Path(f"/lib/{name or title}.mp3"), artist=artist, title=title,
                    length_s=length, size=size, bitrate=kw.pop("bitrate", 320), **kw)


def drops(groups):
    return [d for g in groups for d in g.drops]


def reviews(groups):
    return [r for g in groups for r in g.review]


def drop_names(groups):
    return sorted(d.path.name for d in drops(groups))


def wav(path: Path, seconds: float, *, rate: int = 100) -> Path:
    """A tiny valid WAV of ``seconds`` silence (mutagen reads its real length).
    A different ``rate`` gives the same length with a different byte size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(rate)
        w.writeframes(b"\x80" * int(rate * seconds))
    return path


def outcome(groups):
    """Order-free summary of a grouping: (keep, sorted drops, sorted reviews)."""
    return sorted((g.keep.path.as_posix(), tuple(sorted(d.path.as_posix() for d in g.drops)),
                   tuple(sorted(r.file.path.as_posix() for r in g.review))) for g in groups)


# ---------------------------------------------------------------- T1

TWELVE = [
    "A - Song (Intro Clean)", "A - Song (Intro Dirty)",
    "A - Song (DJ A Remix)", "A - Song (DJ B Remix)",
    "A - Song (Transition 128-100)", "A - Song (Transition 100-128)",
    "A - Song (DJ X Extended Remix)", "A - Song (Extended Mix)",
    "A - Song", "A - Song (Jersey Club)", "A - Song (Acoustic)",
    "A - Song feat. B",
]


def test_t1_twelve_versions_end_to_end_quarantine_nothing(tmp_path):
    """The scout's twelve distinct versions (equal lengths, filename identity):
    the old engine quarantined 7 of them; none is a copy of another."""
    for stem in TWELVE:
        wav(tmp_path / "H" / f"{stem}.mp3", 200.0)
    res = organise.organise(tmp_path, key=None, run_ai=False)
    plan = organise.build_dedup_plan(tmp_path, res.dup_groups)
    assert res.total == 12
    assert [a for a in plan.actions if a.kind == QUARANTINE] == []
    assert res.dedup["drops"] == 0
    assert res.dedup["unique_keepers"] == 12
    # "Song feat. B" vs "Song" differs only by a credit -> carried as review
    assert [r.file.path.name for r in res.review] in (["A - Song feat. B.mp3"], ["A - Song.mp3"])


# ---------------------------------------------------------------- T2

@pytest.mark.parametrize("a,b", [
    ("Song (Intro Clean)", "Song (Intro Dirty)"),
    ("Song (Acapella Intro Clean)", "Song (Acapella Intro Dirty)"),
    ("Song (Short Edit Clean)", "Song (Short Edit Dirty)"),
    ("Song (DJ A Remix)", "Song (DJ B Remix)"),
    ("Song (Extended Remix)", "Song (Extended Mix)"),
    ("Song (Transition 128-100)", "Song (Transition 100-128)"),
    ("Song", "Song (Jersey Club)"),
    ("Song", "Song (Acoustic)"),
    ("Song (Jersey Club)", "Song (Acoustic)"),
    ("The Time (Dirty Bit)", "The Time (Dirty Bit) (Clean)"),
    ("Song", "Song (Dirty)"),
    ("Song", "Song (Clean)"),
    ("Song (Clean)", "Song (Explicit)"),
    ("Song - Radio Edit", "Song"),
    ("Song - DJ A Remix", "Song - DJ B Remix"),
    ("Song - 2011 Remaster", "Song"),
    ("Song (Reprise)", "Song (Interlude)"),
    ("Song (Amapiano Version)", "Song"),
])
def test_t2_hard_signature_differences_are_different(a, b):
    groups = plan_groups([fi(a), fi(b)])
    assert len(groups) == 2
    assert drops(groups) == [] and reviews(groups) == []  # different, not even review


def test_t2_word_order_and_spelling_variants_share_a_signature():
    assert V.signature("Song (Intro Dirty)") == V.signature("Song (Dirty Intro)")
    assert V.signature("Song (Explicit)") == V.signature("Song (Dirty)")
    assert V.signature("Song - Radio Edit") == V.signature("Song (Radio Edit)")
    assert V.signature("Song (Transition 128-100)") != V.signature("Song (Transition 100-128)")
    groups = plan_groups([fi("Song (Intro Dirty)"), fi("Song (Dirty Intro)")])
    assert len(drops(groups)) == 1


def test_t2_clean_bandit_in_the_filename_does_not_leak_a_version_word():
    """Unbracketed stem words are never mined when a tag title exists."""
    a = fi("Rather Be", "Clean Bandit", name="Clean Bandit - Rather Be")
    b = fi("Rather Be", "Clean Bandit", name="Rather Be")
    assert len(drops(plan_groups([a, b]))) == 1


def test_t2_filename_brackets_count_when_the_tag_title_has_none():
    a = fi("Song", name="A - Song (Intro Dirty)")
    b = fi("Song", name="A - Song")
    groups = plan_groups([a, b])
    assert drops(groups) == [] and reviews(groups) == []


def test_t2_part_numbers_keep_todays_behaviour():
    assert drops(plan_groups([fi("Sete (Pt 1)"), fi("Sete (Pt 2)")])) == []
    assert len(drops(plan_groups([fi("Sete (Pt 2)"), fi("Sete Pt 2")]))) == 1
    # a part marker only in the filename still splits
    a = fi("Sete", name="Sete (Pt 1)")
    b = fi("Sete", name="Sete (Pt 2)")
    assert drops(plan_groups([a, b])) == []


# ---------------------------------------------------------------- T3

def test_t3_non_latin_duplicates_still_collapse():
    a = fi("月亮代表我的心", "邓丽君", name="a")
    b = fi("月亮代表我的心", "邓丽君", name="b")
    assert len(drops(plan_groups([a, b]))) == 1


@pytest.mark.parametrize("a,b", [
    (("月亮代表我的心", "邓丽君"), ("甜蜜蜜", "邓丽君")),
    (("حبيبي", "عمرو دياب"), ("حبيبي", "نانسي عجرم")),
    (("LOVE 사랑", "K"), ("LOVE 이별", "K")),
    (("दिल", "X"), ("दल", "X")),
    (("Калинка", "Choir"), ("Катюша", "Choir")),
])
def test_t3_different_non_latin_titles_or_artists_stay_apart(a, b):
    groups = plan_groups([fi(a[0], a[1], name="a"), fi(b[0], b[1], name="b")])
    assert drops(groups) == [] and reviews(groups) == []


def test_t3_full_width_and_nfd_fold_to_the_same_key():
    assert V.norm_text("ＬＯＶＥ") == V.norm_text("LOVE") == "love"
    nfd, nfc = "Café", "Café"
    assert V.norm_text(nfd) == V.norm_text(nfc)
    assert len(drops(plan_groups([fi("ＬＯＶＥ", name="a"), fi("LOVE", name="b")]))) == 1
    assert len(drops(plan_groups([fi(nfd, name="a"), fi(nfc, name="b")]))) == 1
    # the artist uses the same normaliser
    assert len(drops(plan_groups([fi("Song", "Ｄｒａｋｅ", name="a"),
                                  fi("Song", "drake", name="b")]))) == 1


def test_t3_marks_are_kept_not_stripped():
    assert V.norm_text("दिल") != V.norm_text("दल")
    assert V.norm_text("ไก่") != V.norm_text("ไก")


def test_t3_emoji_titles_never_group_unless_the_stems_match():
    a = fi("🔥🔥", "A", name="A - 🔥🔥")
    b = fi("💯", "A", name="A - 💯")
    groups = plan_groups([a, b])
    assert drops(groups) == [] and reviews(groups) == []
    # untagged emoji files in two folders with different stems: apart
    c = FileInfo(Path("/x/🔥🔥.mp3"), "", "🔥🔥", length_s=200.0, size=10, title_source="filename")
    d = FileInfo(Path("/y/💯.mp3"), "", "💯", length_s=200.0, size=10, title_source="filename")
    groups = plan_groups([c, d])
    assert drops(groups) == [] and reviews(groups) == []
    # the same emoji stem twice (same size and length) may group
    e = FileInfo(Path("/y/🔥🔥.mp3"), "", "🔥🔥", length_s=200.0, size=10, title_source="filename")
    assert len(drops(plan_groups([c, e]))) == 1


def test_t3_punctuation_only_title_and_stem_is_unique():
    a = FileInfo(Path("/x/---.mp3"), "", "---", length_s=200.0, size=10, title_source="filename")
    b = FileInfo(Path("/y/---.mp3"), "", "---", length_s=200.0, size=10, title_source="filename")
    groups = plan_groups([a, b])
    assert len(groups) == 2 and drops(groups) == [] and reviews(groups) == []


# ---------------------------------------------------------------- T4

def test_t4_ten_seconds_apart_is_review_not_drop():
    groups = plan_groups([fi("Song", name="a", length=200.0), fi("Song", name="b", length=210.0)])
    assert drops(groups) == []
    assert len(reviews(groups)) == 1
    assert summarise(groups)["review"] == 1


def test_t4_within_one_second_is_a_drop():
    groups = plan_groups([fi("Song", name="a", length=200.0), fi("Song", name="b", length=200.9)])
    assert len(drops(groups)) == 1 and reviews(groups) == []


@pytest.mark.parametrize("missing", [None, 0, 0.0])
def test_t4_unknown_length_is_review_never_a_drop(missing):
    groups = plan_groups([fi("Song", name="a", length=200.0), fi("Song", name="b", length=missing)])
    assert drops(groups) == []
    assert len(reviews(groups)) == 1
    both = plan_groups([fi("Song", name="a", length=None), fi("Song", name="b", length=None)])
    assert drops(both) == [] and len(reviews(both)) == 1


def test_t4_no_chaining():
    groups = plan_groups([fi("Song", name=n, length=s)
                          for n, s in (("a", 180.0), ("b", 192.0), ("c", 204.0))])
    assert drops(groups) == []


def test_t4_anchor_on_the_shortest_member():
    groups = plan_groups([fi("Song", name=n, length=s)
                          for n, s in (("a", 180.0), ("b", 181.9), ("c", 183.5))])
    assert drop_names(groups) in (["a.mp3"], ["b.mp3"])
    assert [r.file.path.name for r in reviews(groups)] == ["c.mp3"]


def test_t4_track_and_mix_with_one_title_are_different():
    groups = plan_groups([fi("Afro Vibes", "DJ X", name="a", length=180.0),
                          fi("Afro Vibes", "DJ X", name="b", length=2700.0)])
    assert drops(groups) == [] and reviews(groups) == []


@pytest.mark.parametrize("lengths", [
    (180.0, 181.9, 183.5, 200.0, 201.0, None),
    (180.0, 192.0, 204.0, 205.5, 230.0),
])
def test_t4_result_does_not_depend_on_input_order(lengths):
    files = [fi("Song", name=f"f{i}", length=s) for i, s in enumerate(lengths)]
    results = {repr(outcome(plan_groups(list(p))))
               for p in itertools.islice(itertools.permutations(files), 0, None, 7)}
    results.add(repr(outcome(plan_groups(list(reversed(files))))))
    assert len(results) == 1


# ---------------------------------------------------------------- T5

def test_t5_numbered_intro_in_two_folders_is_kept(tmp_path):
    a = wav(tmp_path / "E" / "01 - Intro.mp3", 90.0)
    b = wav(tmp_path / "F" / "01 - Intro.mp3", 140.0)
    res = organise.organise(tmp_path, key=None, run_ai=False)
    assert res.dedup["drops"] == 0 and res.review == []
    assert {k.path for k in res.keepers} == {a, b}


def test_t5_same_artist_intro_on_two_albums_with_different_sizes_is_review():
    a = fi("Intro", "Drake", name="Album1/Intro", size=5_000_000)
    b = fi("Intro", "Drake", name="Album2/Intro", size=5_100_000)
    groups = plan_groups([a, b])
    assert drops(groups) == [] and len(reviews(groups)) == 1


def test_t5_untagged_track_copy_collapses_and_keeps_the_original_name(tmp_path):
    wav(tmp_path / "I" / "Track.mp3", 120.0)
    wav(tmp_path / "I" / "Track (1).mp3", 120.0)
    res = organise.organise(tmp_path, key=None, run_ai=False)
    assert res.dedup["drops"] == 1
    (g,) = [g for g in res.dup_groups if g.drops]
    assert g.keep.path.name == "Track.mp3"
    assert [d.path.name for d in g.drops] == ["Track (1).mp3"]


@pytest.mark.parametrize("artist", ["", "Various Artists", "VA", "Unknown Artist", "unknown", "01"])
def test_t5_missing_artist_needs_matching_stems(artist):
    a = fi("Song", artist, name="x/Song One")
    b = fi("Song", artist, name="y/Song Two")
    groups = plan_groups([a, b])
    assert drops(groups) == []
    assert len(reviews(groups)) == 1  # same core title, lengths equal -> review
    c = fi("Song", artist, name="y/Song One")
    assert len(drops(plan_groups([a, c]))) == 1


def test_t5_various_artists_is_not_an_identity():
    a = fi("Intro", "Various Artists", name="x/Intro", size=10)
    b = fi("Intro", "Various Artists", name="y/Intro", size=11)
    groups = plan_groups([a, b])
    assert drops(groups) == [] and len(reviews(groups)) == 1


@pytest.mark.parametrize("title", ["Intro", "Intro 2", "Mix 2024", "Untitled 3", "Skit",
                                   "Intro (Pt 2)", "Track 07", "🔥🔥"])
def test_t5_generic_titles_are_detected(title):
    assert V.describe(title, title).generic
    groups = plan_groups([fi(title, "Drake", name=f"a/{title}", size=1),
                          fi(title, "Drake", name=f"b/{title}", size=2)])
    assert drops(groups) == [] and len(reviews(groups)) == 1


@pytest.mark.parametrize("title", ["Yeah!", "Stay", "Intro to Love", "Mixtape Song"])
def test_t5_ordinary_titles_are_not_generic(title):
    assert not V.describe(title, title).generic


def test_t5_short_ordinary_titles_use_the_normal_rule():
    groups = plan_groups([fi("Stay", "Rihanna", name="a", size=1),
                          fi("Stay", "Rihanna", name="b", size=2)])
    assert len(drops(groups)) == 1


# ---------------------------------------------------------------- T6

def test_t6_featuring_credit_alone_is_review():
    groups = plan_groups([fi("Song"), fi("Song (feat. B)")])
    assert drops(groups) == [] and len(reviews(groups)) == 1


def test_t6_featuring_in_the_artist_field_matches_featuring_in_the_title():
    a = fi("Song", "A feat. B", name="a")
    b = fi("Song (feat. B)", "A", name="b")
    assert len(drops(plan_groups([a, b]))) == 1


def test_t6_ampersand_and_comma_artists_are_not_split():
    assert V.split_artist("Chase & Status")[0] != V.split_artist("Chase")[0]
    assert V.split_artist("Tyler, the Creator")[0] == V.norm_text("Tyler, the Creator")
    assert V.split_artist("A ft. B") == (V.norm_text("A"), ("credit:b",))


def test_t6_original_mix_is_review():
    groups = plan_groups([fi("Song (Original Mix)"), fi("Song")])
    assert drops(groups) == [] and len(reviews(groups)) == 1


@pytest.mark.parametrize("soft", ["Song (ft. B)", "Song (featuring B)", "Song (with B)",
                                  "Song (prod. by X)", "Song (Album Version)",
                                  "Song (Original Version)", "Song (2011)", "Song feat. B"])
def test_t6_every_soft_qualifier_is_review(soft):
    groups = plan_groups([fi("Song"), fi(soft)])
    assert drops(groups) == [] and len(reviews(groups)) == 1


# ---------------------------------------------------------------- noise list (R4)

@pytest.mark.parametrize("noisy,clean", [
    ("Song (Official Video)", "Song"),
    ("Song (Official Music Video)", "Song"),
    ("Song (Official Audio)", "Song"),
    ("Song (Lyrics)", "Song"),
    ("Song (Lyric Video)", "Song"),
    ("Song (Visualizer)", "Song"),
    ("Song [HD]", "Song"),
    ("Song [HQ]", "Song"),
    ("Song (4K)", "Song"),
    ("Song (320kbps)", "Song"),
    ("Song (320)", "Song"),
    ("Song [MP3]", "Song"),
    ("Song [WAV]", "Song"),
    ("Song [FLAC]", "Song"),
    ("Song (Free Download)", "Song"),
    ("Song (Free DL)", "Song"),
])
def test_noise_qualifiers_are_ignored(noisy, clean):
    assert V.signature(noisy) == V.signature(clean)
    assert len(drops(plan_groups([fi(noisy, name="a"), fi(clean, name="b")]))) == 1


@pytest.mark.parametrize("stem", ["Song (1)", "Song (2)", "Song (99)", "Song copy",
                                  "Song_spotdown.org", "Song_y2mate.com", "Song (1) copy"])
def test_noise_in_the_filename_stem_is_ignored(stem):
    assert V.clean_stem(stem) == "Song"
    a = FileInfo(Path(f"/x/{stem}.mp3"), "A", "Song", length_s=200.0, size=10,
                 title_source="filename")
    b = FileInfo(Path("/y/Song.mp3"), "A", "Song", length_s=200.0, size=10,
                 title_source="filename")
    assert len(drops(plan_groups([a, b]))) == 1


def test_a_number_in_a_tag_title_is_not_a_copy_marker():
    assert V.clean_stem("Song (100)") == "Song (100)"
    groups = plan_groups([fi("Song (2)"), fi("Song")])
    assert drops(groups) == [] and reviews(groups) == []


# ---------------------------------------------------------------- T7 (AcoustID, R10)

def test_t7_acoustid_identity_never_erases_the_files_own_version(tmp_path):
    ident = Identity("Nelly Furtado", "Promiscuous", "acoustid", 0.9, "MBID-1")
    plain = wav(tmp_path / "Nelly Furtado - Promiscuous.mp3", 240.0)
    intro = wav(tmp_path / "Nelly Furtado - Promiscuous (Intro Dirty).mp3", 240.0)
    infos = [organise._file_info(plain, ident), organise._file_info(intro, ident)]
    groups = plan_groups(infos)
    assert drops(groups) == [] and reviews(groups) == []


def test_t7_one_mbid_one_signature_equal_lengths_is_one_drop(tmp_path):
    ident = Identity("Nelly Furtado", "Promiscuous", "acoustid", 0.9, "MBID-1")
    a = wav(tmp_path / "a" / "Promiscuous.mp3", 240.0)
    b = wav(tmp_path / "b" / "track 07.mp3", 240.5)
    groups = plan_groups([organise._file_info(a, ident), organise._file_info(b, ident)])
    assert len(drops(groups)) == 1


def test_t7_mbid_never_overrides_length():
    a = fi("Song", name="a", mbid="M1", length=200.0)
    b = fi("Song", name="b", mbid="M1", length=260.0)
    groups = plan_groups([a, b])
    assert drops(groups) == [] and reviews(groups) == []


# ---------------------------------------------------------------- T8 (keeper, R9)

def test_t8_audio_beats_a_larger_music_video_and_the_pair_is_review():
    audio = FileInfo(Path("/lib/Song.m4a"), "A", "Song", bitrate=128, size=8_000_000,
                     length_s=200.0)
    video = FileInfo(Path("/lib/Song (Official Video).mp4"), "A", "Song (Official Video)",
                     bitrate=128, size=60_000_000, length_s=200.0)
    for order in ([audio, video], [video, audio]):
        groups = plan_groups(order)
        assert drops(groups) == []
        (r,) = reviews(groups)
        assert r.file is video and r.against is audio


def test_t8_original_name_beats_a_copy_on_a_full_tie_in_any_order():
    a = fi("Track", "A", name="Track")
    b = fi("Track", "A", name="Track (1)")
    c = fi("Track", "A", name="Track copy")
    for order in itertools.permutations([a, b, c]):
        groups = plan_groups(list(order))
        (g,) = [g for g in groups if g.drops]
        assert g.keep is a
        assert sorted(d.path.name for d in g.drops) == ["Track (1).mp3", "Track copy.mp3"]


def test_t8_keeper_order_rating_then_lossless_then_bitrate():
    rated = fi("Song", name="r", rating=5, bitrate=128)
    flac = FileInfo(Path("/lib/f.flac"), "A", "Song", length_s=200.0, size=1, bitrate=900)
    hi = fi("Song", name="h", bitrate=320, size=1)
    assert plan_groups([hi, flac, rated])[0].keep is rated
    assert plan_groups([hi, flac])[0].keep is flac


# ---------------------------------------------------------------- T9 (wiring)

def test_t9_file_info_carries_the_real_length(tmp_path):
    p = wav(tmp_path / "Artist - Song.mp3", 7.0)
    info = organise._file_info(p, Identity("Artist", "Song", "filename", 0.2))
    assert info.length_s == pytest.approx(7.0, abs=0.01)


def test_t9_review_candidates_are_visible_in_the_result(tmp_path):
    wav(tmp_path / "A - Song.mp3", 200.0)
    wav(tmp_path / "x" / "A - Song.mp3", 210.0)
    res = organise.organise(tmp_path, key=None, run_ai=False)
    plan = organise.build_dedup_plan(tmp_path, res.dup_groups)
    assert plan.actions == []
    assert res.dedup["review"] == 1 and len(res.review) == 1
    assert "length" in res.review[0].reason
    # both files stay in the library (and in the reorg/classify keepers)
    assert len(res.keepers) == 2


def test_t9_organise_command_prints_and_writes_the_review_list(tmp_path):
    import json

    from typer.testing import CliRunner

    from librarian.cli import app

    lib = tmp_path / "lib"
    wav(lib / "House" / "A - Song.mp3", 200.0)
    wav(lib / "Other" / "A - Song.mp3", 210.0)
    out = tmp_path / "out"
    r = CliRunner().invoke(app, ["organise", str(lib), "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert "review 1" in r.output
    assert "possible duplicate: length differs by 10.0s" in r.output
    (entry,) = json.loads((out / "dedup-review.json").read_text())
    assert entry["reason"].startswith("possible duplicate")
    assert json.loads((out / "dedup-plan.json").read_text())["actions"] == []
