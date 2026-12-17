"""Words after a bracketed feat credit stay in the core title.

Found on the December run's pairs (E2, 17 Dec 2026): Demucs stem files
"Outside (feat Ellie Goulding)-guitar", "-bass", "-vocals", "-piano", "-drums"
were each quarantined as a duplicate of "-other". base_title stripped an
unbracketed "feat ... to the end of the string" BEFORE it removed brackets, so
the "(feat" inside the bracket swallowed everything after it, "-guitar"
included, and every stem keyed to "outside". Stems are different audio with
identical lengths, so the length check cannot save them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from librarian import dedup_v2 as D
from librarian import versions as V


def fi(name: str, length: float = 200.0):
    stem = Path(name).stem
    return D.FileInfo(path=Path("/lib") / name, artist="Calvin Harris",
                      title=V.title_from_stem(stem), bitrate=320, size=1000,
                      length_s=length, title_source="filename")


def _verdict(a, b) -> str:
    groups = D.plan_groups([a, b])
    if any(g.drops for g in groups):
        return "same"
    return "review" if any(g.review for g in groups) else "different"


@pytest.mark.parametrize("stem", ["guitar", "bass", "vocals", "piano", "drums"])
def test_stem_files_after_a_feat_bracket_are_different(stem):
    a = fi(f"Outside (feat Ellie Goulding)-{stem}.wav")
    b = fi("Outside (feat Ellie Goulding)-other.wav")
    assert _verdict(a, b) == "different"


def test_unbracketed_words_after_a_feat_bracket_split():
    a = fi("Song (feat. X) Jersey Club.mp3")
    b = fi("Song (feat. X).mp3")
    assert _verdict(a, b) != "same"


def test_base_title_keeps_words_after_a_feat_bracket():
    assert V.base_title("Outside (feat Ellie Goulding)-guitar") == "outsideguitar"
    assert V.base_title("Outside (feat. Ellie Goulding)") == "outside"


@pytest.mark.parametrize("other", ["Song feat. X.mp3", "Song (ft. X).mp3", "Song [feat. X].mp3"])
def test_feat_credit_forms_still_collapse(other):
    assert _verdict(fi("Song (feat. X).mp3"), fi(other, length=200.5)) == "same"
