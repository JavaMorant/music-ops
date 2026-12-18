"""Track-version detection — shared by dedup v2 and quarantine recovery.

Two questions about a title:

  * Is this a **distinct version** that must be KEPT separately (intro edit,
    extended, radio, remix, instrumental, acapella, live, VIP, flip, …)? These
    are different DJ tools even when the underlying song matches.
  * Is this merely an **alternate source** of the SAME recording (an "official
    music video" / "lyrics video" / "official audio" rip)? Those collapse —
    keep the best-quality audio copy.

The recording-level dedup rule (per the design spec) is: collapse exact copies
and alternate-source rips of the same recording, but never collapse two distinct
versions. `base_title()` + `version_label()` give callers the pieces to do that.
"""

from __future__ import annotations

import collections
import re
import unicodedata
from dataclasses import dataclass

# Tokens that mark a DISTINCT version (keep it separately).
_VERSION_TOKENS = [
    "intro", "outro", "extended", "extended mix", "radio edit", "radio mix",
    "remix", "rmx", "bootleg", "mashup", "mash up", "flip", "vip", "edit",
    "rework", "refix", "dub", "club mix", "club edit", "instrumental", "inst",
    "acapella", "acappella", "accapella", "live", "session", "sped up", "spedup",
    "slowed", "nightcore", "transition", "short edit", "quick hit", "loop",
    "starter", "intro edit", "intro clean", "dirty", "clean",
]
# Tokens that mark the SAME recording from a different SOURCE (collapse these).
_SOURCE_TOKENS = [
    "official music video", "official video", "music video", "lyric video",
    "lyrics video", "lyrics", "lyric", "official audio", "audio", "visualizer",
    "visualiser", "hd", "hq", "4k", "full song", "full version", "official",
]

_VERSION_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in _VERSION_TOKENS) + r")\b", re.I)
_SOURCE_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in _SOURCE_TOKENS) + r")\b", re.I)
# Source words as a trailing run only ("Song Official Video", "Song - HD"): at the
# start or in the middle they are part of the title ("Official Girl", "HD Love").
_SOURCE_END_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in sorted(_SOURCE_TOKENS, key=len, reverse=True))
    + r")$", re.I)


def _strip_trailing_source(t: str) -> str:
    """Remove a trailing run of source words (and the punctuation around them).
    A loop, not one regex: a nested quantifier backtracks badly on long
    punctuation runs."""
    while True:
        end = len(t)
        while end and not t[end - 1].isalnum():
            end -= 1
        m = _SOURCE_END_RE.search(t, max(0, end - 32), end)
        if not m:
            return t
        t = t[:m.start()]


# "with" is deliberately NOT a feat marker: it is an ordinary English word, and
# treating it as one truncated real titles ("Dancing With A Stranger" → "dancing",
# colliding with "Dancing") — merging two distinct songs and quarantining one.
# Real featurings use feat/ft/featuring; the trailing credit after them is stripped.
_FEAT_RE = re.compile(r"\b(feat|ft|featuring)\b.*", re.I)
_BRACKET_RE = re.compile(r"[\(\[\{].*?[\)\]\}]")

# Part/volume/disc numbers are IDENTITY-bearing — "(Pt 1)" and "(Pt 2)" are
# different tracks, and "Sete (Pt 2)" and "Sete Pt 2" are the SAME one. Capture
# the marker before brackets are stripped and fold a canonical token back into the
# base, so both directions dedup correctly regardless of bracketing.
_PART_RE = re.compile(r"\b(pt|part|vol|volume|disc|disk)\.?\s*(\d+)\b", re.I)
_PART_CANON = {"pt": "pt", "part": "pt", "vol": "vol", "volume": "vol",
               "disc": "disc", "disk": "disc"}


def version_label(title: str) -> str | None:
    """The distinct-version token in ``title`` (e.g. 'intro', 'remix'), or None.

    'clean'/'dirty' alone don't make a version distinct enough to keep apart from
    its plain form unless paired with another token, so they're reported but a
    caller may choose to ignore them. Source-only markers return None.
    """
    m = _VERSION_RE.search(title or "")
    return m.group(1).lower() if m else None


def is_distinct_version(title: str) -> bool:
    """True if the title carries a keep-it-separately version token."""
    return version_label(title) is not None


def is_alt_source(title: str) -> bool:
    """True if the title is only an alternate SOURCE of the same recording
    (music video / lyrics / audio rip) and carries no distinct-version token."""
    t = title or ""
    return bool(_SOURCE_RE.search(t)) and not is_distinct_version(t)


def base_title(title: str, *, trailing_source_only: bool = False) -> str:
    """Normalised song identity: strip featurings, bracketed asides, source and
    version tokens, and punctuation. Two titles share a ``base_title`` when they
    are the same underlying song regardless of version or source. Unicode-aware
    (see ``norm_text``): non-Latin titles keep their letters.

    ``trailing_source_only`` (the dedup core title) removes unbracketed source
    words only as a trailing run, so "Official Girl" keys apart from "Girl"."""
    t = _fold(title)
    m = _PART_RE.search(t)
    part_sig = f"{_PART_CANON[m.group(1)]}{m.group(2)}" if m else ""
    # Brackets first: an unbracketed feat strips to the end of the string, so a
    # "(feat X)" bracket must be gone before that, or it would swallow whatever
    # follows it ("Outside (feat X)-guitar" must not key to "outside").
    t = _BRACKET_RE.sub(" ", t)
    t = _FEAT_RE.sub("", t)
    t = _VERSION_RE.sub(" ", t)
    t = _strip_trailing_source(t) if trailing_source_only else _SOURCE_RE.sub(" ", t)
    # Strip any part marker from the body too, so a bracketed "(Pt 2)" and an
    # unbracketed "Pt 2" both reduce to the same base before the canonical token
    # is appended once.
    t = _PART_RE.sub(" ", t)
    return norm_text(t) + part_sig


# ---------------------------------------------------------------------------
# Version-safe identity (dedup v2, step 1a)
#
# A wrong merge loses a version the DJ plays; a missed duplicate costs a few
# megabytes. So every helper below may only SPLIT: when in doubt two titles
# come out different (or soft, i.e. "review"), never equal.
# ---------------------------------------------------------------------------

def _fold(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").casefold()


def _nfkc(s: str) -> str:
    """Compatibility-fold once, BEFORE brackets are found: fullwidth （）［］｛｝,
    small ﹙﹚ and parenthesised ⑴ become ASCII brackets, so their contents
    reach the signature instead of silently leaving the core title."""
    return unicodedata.normalize("NFKC", s or "")


def norm_text(s: str) -> str:
    """The one text key for artists and titles: NFKC, casefold, then keep only
    letters, marks and digits (Unicode categories L*, M*, N*). Marks matter:
    Hindi दिल and दल, Thai ไก่ and ไก stay different."""
    return "".join(c for c in _fold(s) if unicodedata.category(c)[0] in "LMN")


def stem_key(s: str) -> str:
    """A filename-stem key that keeps symbols (emoji) and drops only spaces,
    punctuation and controls, so "A - 🔥🔥" and "A - 💯" stay different."""
    return "".join(c for c in _fold(s) if unicodedata.category(c)[0] in "LMNS")


def _tokens(s: str) -> list[tuple[str, str]]:
    """Folded text split into ("a", letters+marks) and ("n", digits) runs."""
    out: list[tuple[str, str]] = []
    cur, kind = "", None
    for c in _fold(s):
        cat = unicodedata.category(c)[0]
        k = "a" if cat in "LM" else "n" if cat == "N" else None
        if k != kind and cur:
            out.append((kind, cur))
            cur = ""
        if k:
            cur += c
        kind = k
    if cur:
        out.append((kind, cur))
    return out


# --- filename noise (R4): a copy marker at the very end, " copy", site tags ---
SITE_TAGS = ("spotdown.org", "y2mate.com")
_SITE_RE = re.compile(r"[\s_\-.]*(?:" + "|".join(re.escape(s) for s in SITE_TAGS) + r")",
                      re.I)
_COPY_MARK_RE = re.compile(r"\s*\((?:[1-9]\d?)\)\s*$")      # "(1)" .. "(99)"
_COPY_WORD_RE = re.compile(r"\s+copy\s*$", re.I)


def clean_stem(stem: str) -> str:
    """A filename stem without download-site tags and trailing copy markers."""
    s = _SITE_RE.sub("", _nfkc(stem)).strip()
    while True:
        t = _COPY_WORD_RE.sub("", _COPY_MARK_RE.sub("", s)).strip()
        if t == s:
            return s
        s = t


def has_copy_marker(stem: str) -> bool:
    """True for "Track (1)" / "Track copy" style names (a copy, not the original)."""
    s = _SITE_RE.sub("", _nfkc(stem)).strip()
    return bool(_COPY_MARK_RE.search(s) or _COPY_WORD_RE.search(s))


def title_from_stem(stem: str) -> str:
    """The title part of an "Artist - Title" stem (the whole stem otherwise)."""
    s = clean_stem(stem)
    return s.split(" - ", 1)[1].strip() if " - " in s else s


# --- qualifier vocabulary -------------------------------------------------
# Noise: ignored. Keep this list short and explicit (each entry is tested).
NOISE_PHRASES = tuple(_SOURCE_TOKENS) + (
    "free download", "free dl", "320kbps", "320", "kbps", "mp3", "wav", "flac",
    # Record-pool names (window ruling N3a): only those found at least three times
    # in his own Collection. Different pools' edits stay apart by the length rule.
    "djcity", "bpm supreme", "muzik junkies")
_NOISE_RE = re.compile(r"\b(?:\d{2,3}\s?kbps|"
                       + "|".join(re.escape(t) for t in sorted(NOISE_PHRASES, key=len,
                                                               reverse=True))
                       + r")\b", re.I)
# Soft: files differing only in these go to review, never to quarantine.
SOFT_PHRASES = ("original mix", "original version", "album version")
_SOFT_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in SOFT_PHRASES) + r")\b", re.I)
_CREDIT_RE = re.compile(
    r"^\s*(?:feat|ft|featuring|with|prod(?:uced)?\.?(?:\s+by)?)\b\.?\s*(.*)$", re.I | re.S)
_YEAR_RE = re.compile(r"^\s*((?:19|20)\d{2})\s*$")
_WORD_SYNONYMS = {"explicit": "dirty"}
# Unbracketed version words: the existing vocabulary, longest phrase first so
# "Extended Mix" reads as two words, not just "extended".
_VERSION_LONG_RE = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in sorted(_VERSION_TOKENS, key=len, reverse=True))
    + r")\b", re.I)
# A trailing " - X" of a title is a qualifier when X carries one of these.
_TAIL_HINTS = set(_VERSION_TOKENS) | {
    "mix", "remaster", "remastered", "version", "explicit", "radio", "club", "acoustic",
    "demo", "original", "album", "single", "mono", "stereo", "reprise", "instrumental"}
_TAIL_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in sorted(_TAIL_HINTS, key=len,
                                                                     reverse=True))
                      + r")\b", re.I)

GENERIC_TITLES = frozenset({
    "intro", "outro", "interlude", "skit", "untitled", "track", "bonus", "prelude",
    "reprise", "mix", "freestyle", "remix", "instrumental", "acapella", "edit", "live",
    "mashup"})
MISSING_ARTISTS = frozenset({"variousartists", "various", "va", "unknownartist", "unknown"})
_ARTIST_FEAT_RE = re.compile(r"[\s(\[]*\b(?:feat|ft|featuring)\b\.?(.*)$", re.I | re.S)


@dataclass(frozen=True)
class Signature:
    """Everything that qualifies a title. ``words`` is a sorted multiset of hard
    words, ``numbers`` keeps its order (Transition 128-100 is not 100-128),
    ``soft`` holds credits / original-mix / year markers (difference = review).
    ``pairs`` ties each number to its word (the one before it in its segment,
    else the one after), as a sorted multiset: "Intro 16 Outro 8" is not
    "Outro 16 Intro 8". It only ever splits."""
    words: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    soft: tuple[str, ...] = ()
    pairs: tuple[tuple[str, str], ...] = ()

    @property
    def hard(self) -> tuple:
        return (self.words, self.numbers, self.pairs)

    def text(self) -> str:
        return " ".join(self.words + self.numbers)


@dataclass(frozen=True)
class TitleFacts:
    core: str | None          # None = nothing to key on: the file is unique
    signature: Signature
    generic: bool
    stem: str                 # stem_key of the cleaned filename stem


def _part_sig(text: str) -> str:
    m = _PART_RE.search(_fold(text))
    return f"{_PART_CANON[m.group(1)]}{m.group(2)}" if m else ""


_DASH_SEP_RE = re.compile(r"\s+[\u2013\u2014]\s+")     # " – " / " — " read as " - "


def _split_tail(title: str) -> tuple[str, str | None]:
    title = _DASH_SEP_RE.sub(" - ", title)
    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if head.strip() and _TAIL_RE.search(_fold(tail)):
            return head, tail
    return title, None


def _segment(seg: str, core_part: str) -> tuple[list, list, list, list]:
    """(hard words, numbers, soft markers, word-number pairs) of one segment."""
    s = _NOISE_RE.sub(" ", _fold(seg))
    m = _CREDIT_RE.match(s)
    if m:
        return [], [], [f"credit:{w}" for _, w in _tokens(m.group(1))], []
    soft = [p.replace(" ", "") for p in _SOFT_RE.findall(s)]
    s = _SOFT_RE.sub(" ", s)
    y = _YEAR_RE.match(s)
    if y:
        return [], [], soft + [f"year:{y.group(1)}"], []
    if core_part:
        s = _PART_RE.sub(lambda p: " " if f"{_PART_CANON[p.group(1)]}{p.group(2)}" == core_part
                         else p.group(0), s)
    words, nums, pairs = [], [], []
    toks = [(k, _WORD_SYNONYMS.get(w, w) if k == "a" else w) for k, w in _tokens(s)]
    for i, (kind, w) in enumerate(toks):
        if kind == "a":
            words.append(w)
            continue
        nums.append(w)
        before = [x for k, x in toks[:i] if k == "a"]
        after = [x for k, x in toks[i + 1:] if k == "a"]
        pairs.append((before[-1] if before else after[0] if after else "", w))
    return words, nums, soft, pairs


def _brackets(text: str) -> list[str]:
    return [m.group(0)[1:-1] for m in _BRACKET_RE.finditer(text or "")]


# R3b: known version and stem words that DIRECTLY follow the tag title's text in
# the filename stem ("A - Song Instrumental", "Song-vocals", "Song_drums"). Only
# this vocabulary is read; any other trailing word ("A - Song - Amapiano") stays
# unmined, as on the real library those are mostly the same recording.
STEM_WORDS = ("vocals", "vocal", "drums", "bass", "piano", "guitar", "other",
              "instrumental", "acapella", "melody", "keys", "synth", "fx")
_AFTER_TITLE_RE = re.compile(
    r"[\s\-_–—]+("
    + "|".join(re.escape(t) for t in sorted(set(_VERSION_TOKENS) | set(STEM_WORDS),
                                             key=len, reverse=True))
    + r")(?![^\W_])")


def _words_after_title(title_text: str, stem: str) -> str:
    """The run of known version / stem words right after the last occurrence
    of the title's text in the bracket-free stem ("" when there is none)."""
    toks = [w for _, w in _tokens(title_text)]
    if not toks or not stem:
        return ""
    s = _fold(_BRACKET_RE.sub(" ", clean_stem(stem)))
    anchor = re.compile(r"(?<![^\W_])" + r"[\W_]+".join(re.escape(t) for t in toks)
                        + r"(?![^\W_])")
    found = list(anchor.finditer(s))
    if not found:
        return ""
    pos, out = found[-1].end(), []
    while (m := _AFTER_TITLE_RE.match(s, pos)):
        out.append(m.group(1))
        pos = m.end()
    return " ".join(out)


def signature(title: str, stem: str = "", *, core_part: str | None = None) -> Signature:
    """Version signature of a title (the file's own tag title, or its
    filename-parsed title) plus the bracketed segments of its filename stem and
    a version-hinted " - X" tail of the stem's title part. Other unbracketed
    stem words are never mined (an artist such as Clean Bandit would leak
    "clean")."""
    title, stem = _nfkc(title), _nfkc(stem)
    body, tail = _split_tail(title)
    part = _part_sig(body) if core_part is None else core_part
    words: list[str] = []
    nums: list[str] = []
    soft: list[str] = []
    pairs: list[tuple[str, str]] = []

    def add(parts):
        words.extend(parts[0])
        nums.extend(parts[1])
        soft.extend(parts[2])
        pairs.extend(parts[3])

    for seg in _brackets(body):
        add(_segment(seg, part))
    if tail is not None:
        add(_segment(tail, part))
    rest = _BRACKET_RE.sub(" ", body)
    fm = _FEAT_RE.search(rest)
    if fm:
        soft.extend(f"credit:{w}" for _, w in _tokens(fm.group(0)[len(fm.group(1)):]))
        rest = rest[:fm.start()]
    for vm in _VERSION_LONG_RE.finditer(_fold(rest)):
        add(_segment(vm.group(1), part))
    # Filename brackets, and a version-hinted " - X" tail of the filename, add
    # only what the title did not already say. The tail is read from the
    # stem's title part ("Artist - Song - Radio Edit"), or from the whole stem
    # when what comes before it IS the title ("Song - Instrumental" beside tag
    # title "Song"; only when the title has no tail of its own, since a title
    # such as "Artist - Song (Remix)" already splits there). An unhinted tail
    # ("- A COLORS SHOW", "- From Despicable Me 2") is not mined: on the real
    # library those are the same recording under another naming habit.
    fsegs = _brackets(clean_stem(stem))
    tkey = norm_text(_BRACKET_RE.sub(" ", body))
    for whole, fpart in ((False, title_from_stem(stem)), (True, clean_stem(stem))):
        fpart = _DASH_SEP_RE.sub(" - ", _BRACKET_RE.sub(" ", fpart)).strip()
        _fbody, ftail = _split_tail(fpart)
        if whole and ftail is not None and (tail is not None or not tkey
                                            or norm_text(_fbody) != tkey):
            ftail = None
        if ftail is not None and ftail not in fsegs:
            fsegs.append(ftail)
    after = _words_after_title(rest, stem)
    if after and after not in fsegs:
        fsegs.append(after)
    for seg in fsegs:
        w, n, s, pr = _segment(seg, part)
        if (collections.Counter(w) <= collections.Counter(words)
                and collections.Counter(n) <= collections.Counter(nums)
                and set(s) <= set(soft)
                and collections.Counter(pr) <= collections.Counter(pairs)):
            continue
        add((w, n, s, pr))
    return Signature(tuple(sorted(words)), tuple(nums), tuple(sorted(set(soft))),
                     tuple(sorted(pairs)))


def describe(title: str, stem: str = "") -> TitleFacts:
    """Core title, version signature and generic flag of a file's own title."""
    title, stem = _nfkc(title), _nfkc(stem)
    body, _tail = _split_tail(title)
    part = _part_sig(body)
    core = base_title(body, trailing_source_only=True)
    bare = core[:-len(part)] if part and core.endswith(part) else core
    if not bare:
        # "Intro", "Remix (Pt 2)": the version word IS the title.
        t = _FEAT_RE.sub("", _BRACKET_RE.sub(" ", _fold(body)))
        bare = norm_text(_PART_RE.sub(" ", t))
    skey = stem_key(clean_stem(stem))
    if bare:
        core, fallback = bare + part, False
    else:
        # Emoji- or punctuation-only title: key on the filename, else unique.
        core, fallback = (f"~{skey}" if skey else None), True
    letters = "".join(c for c in bare if unicodedata.category(c)[0] != "N")
    generic = fallback or not letters or letters in GENERIC_TITLES
    return TitleFacts(core, signature(title, stem, core_part=part), generic, skey)


def split_artist(artist: str) -> tuple[str | None, tuple[str, ...]]:
    """(primary artist key or None when missing, featuring credits as soft
    markers). Splits only on feat/ft/featuring, never on "&", "," or "x"."""
    a = _nfkc(artist)
    credits: tuple[str, ...] = ()
    m = _ARTIST_FEAT_RE.search(a)
    if m and m.start() > 0:
        credits = tuple(sorted({f"credit:{w}" for _, w in _tokens(m.group(1))}))
        a = a[:m.start()]
    key = norm_text(a)
    if (not key or key in MISSING_ARTISTS
            or all(unicodedata.category(c)[0] == "N" for c in key)):
        return None, credits
    return key, credits
