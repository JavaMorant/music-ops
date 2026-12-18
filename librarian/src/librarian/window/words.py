"""Small shared ways of saying things on the window's pages (G10): one size format, one
way of saying seconds, and the duplicate rules' reasons in a DJ's words. The rules' own
reason strings (``dedup_v2``) are shared with the command line and stay as they are."""

from __future__ import annotations

import math
import re

_UNITS = (("GB", 1 << 30, 1), ("MB", 1 << 20, 1), ("KB", 1 << 10, 0))


def size_words(n: int) -> str:
    """A file size, written one way everywhere: "826 KB", "8.2 MB", "1.4 GB" (the pages'
    script says it the same way)."""
    n = int(n or 0)
    for unit, div, places in _UNITS:
        if n >= div:  # halves round up, as the script's toFixed does
            return f"{math.floor(n / div * 10 ** places + 0.5) / 10 ** places:.{places}f} {unit}"
    return f"{n} bytes"


def seconds_words(s: float) -> str:
    """'7 seconds', '1 second', '7.5 seconds': no decimal for whole seconds."""
    s = round(abs(float(s)), 1)
    text = f"{s:.0f}" if s == int(s) else f"{s:.1f}"
    return f"{text} second{'' if text == '1' else 's'}"


_WORDS = {  # the duplicate rules' reasons, in G10 words
    "differs only by a credit/original-mix/year qualifier": 'the titles differ only by a credit, "original mix" or a year',
    "audio vs video container": "one of them is a video file",
    "AcoustID recordings differ or are unknown": "the audio fingerprints differ or are unknown",
    "no artist and different filenames": "no artist tag, and the file names differ",
    "generic title and different file sizes": "a very common title, and the file sizes differ",
    "not provably the same": "not provably the same",
}
_DIFFERS = re.compile(r"length differs by ([0-9.]+)s")


def length_words(first: tuple[str, float | None] | None, second: tuple[str, float | None] | None,
                 fallback: float | None = None) -> str:
    """Which of two files is longer and by how many seconds: "this one is 7 seconds
    longer". ``first`` and ``second`` are (how the page names the file, its length)."""
    if first and second and first[1] and second[1] and abs(first[1] - second[1]) >= 0.05:
        (a, la), (b, lb) = first, second
        longer = a if la > lb else b
        return f"{longer} is {seconds_words(la - lb)} longer"
    if fallback is not None:
        return f"the lengths differ by {seconds_words(fallback)}"
    return "the lengths differ"


def plain_reason(reason: str, *, first: tuple[str, float | None] | None = None,
                 second: tuple[str, float | None] | None = None) -> str:
    """The rules' reason for a doubtful pair in plain words, lower case first; a length
    difference says which file is longer and by how much (``first``, ``second``)."""
    bits = []
    for b in reason.removeprefix("possible duplicate: ").split("; "):
        m = _DIFFERS.fullmatch(b)
        if m:
            b = length_words(first, second, float(m.group(1)))
        elif b.startswith("length unknown"):
            b = "a length could not be read"
        bits.append(_WORDS.get(b, b))
    return "; ".join(bits)
