"""The same audio at the same place (window ruling L7): where the audio data starts, its
length and its SHA-256 with the tags left out, for mp3, m4a, flac, wav and aiff; "cannot
tell" for anything else, a file that does not parse, an audio part shorter than half the
file and a cloud-only file (never opened); kept in the metadata cache by (path, size,
modified time). Every file is made up here."""

from __future__ import annotations

import builtins
import hashlib
import os
import shutil
import struct
from pathlib import Path

import pytest
from mutagen.easyid3 import EasyID3
from mutagen.id3 import COMM, ID3

from librarian.model import PROOF_FIELDS
from librarian import audioid  # the core (W14.10a); the window imports it by name
from librarian.audioid import audio_identity, mpeg_frame_length, same_audio
from librarian.window.metacache import SF_DATALESS, MetaCache

FRAME = bytes([0xFF, 0xE3, 0x18, 0xC4]) + bytes(68)  # MPEG-2.5 Layer III, 8 kbps, 8 kHz: 72 bytes


def frames(n: int, fill: int = 0) -> bytes:
    return (bytes([0xFF, 0xE3, 0x18, 0xC4]) + bytes([fill]) * 68) * n


def mp3(path: Path, n: int = 400, *, fill: int = 0, v1: bool = False, **tags) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frames(n, fill) + (b"TAG" + bytes(125) if v1 else b""))
    if tags:
        t = EasyID3()
        for k, v in tags.items():
            t[k] = v
        t.save(path)
    return path


def atom(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", 8 + len(body)) + kind + body


def m4a(path: Path, audio: bytes, *, moov: bytes | None = None, rate: int = 44100, tag: bytes = b"Ana Sol") -> Path:
    """An m4a whose ``moov`` holds a movie header with the time scale (``rate``), a track and
    the tags (``udta``), unless ``moov`` is given as it is."""
    if moov is None:
        moov = (atom(b"mvhd", bytes(12) + rate.to_bytes(4, "big") + bytes(84)) + atom(b"trak", atom(b"mdia", bytes(32)))
                + atom(b"udta", atom(b"meta", bytes(4) + atom(b"ilst", tag))))
    path.write_bytes(atom(b"ftyp", b"M4A \0\0\0\0") + atom(b"moov", moov) + atom(b"mdat", audio))
    return path


def flac(path: Path, audio: bytes, *, padding: int = 100, rate: int = 44100, tag: bytes | None = None) -> Path:
    info = bytes([0x00]) + (34).to_bytes(3, "big") + bytes(10) + (rate << 4).to_bytes(3, "big") + bytes(21)
    comment = bytes([0x04]) + len(tag).to_bytes(3, "big") + tag if tag is not None else b""
    pad = bytes([0x81]) + padding.to_bytes(3, "big") + bytes(padding)
    path.write_bytes(b"fLaC" + info + comment + pad + b"\xff\xf8" + audio)
    return path


def chunk(cid: bytes, body: bytes, order: str) -> bytes:
    return cid + len(body).to_bytes(4, order) + body + (b"\0" if len(body) & 1 else b"")


def wav(path: Path, audio: bytes, *, extra: bytes = b"", rate: int = 44100, tag: bytes | None = None) -> Path:
    fmt = struct.pack("<HHIIHH", 1, 2, rate, rate * 4, 4, 16)
    info = chunk(b"LIST", b"INFO" + chunk(b"INAM", tag, "little"), "little") if tag is not None else b""
    body = b"WAVE" + chunk(b"fmt ", fmt, "little") + info + chunk(b"data", audio, "little") + extra
    path.write_bytes(b"RIFF" + len(body).to_bytes(4, "little") + body)
    return path


def _ext80(n: int) -> bytes:
    """An 80-bit extended number, as AIFF writes its sample rate."""
    e = n.bit_length() - 1
    return (16383 + e).to_bytes(2, "big") + (n << (63 - e)).to_bytes(8, "big")


def aiff(path: Path, audio: bytes, *, rate: int = 44100, tag: bytes | None = None) -> Path:
    comm = (2).to_bytes(2, "big") + (len(audio) // 4).to_bytes(4, "big") + (16).to_bytes(2, "big") + _ext80(rate)
    name = chunk(b"NAME", tag, "big") if tag is not None else b""
    body = b"AIFF" + chunk(b"COMM", comm, "big") + name + chunk(b"SSND", bytes(8) + audio, "big")
    path.write_bytes(b"FORM" + len(body).to_bytes(4, "big") + body)
    return path


def _span(path: Path, ident) -> bytes:
    data = path.read_bytes()
    return data[ident.audio_start:ident.audio_start + ident.audio_length]


def test_mp3_audio_is_after_the_id3v2_tag_and_before_the_id3v1_tag(tmp_path):
    p = mp3(tmp_path / "a.mp3", v1=True, artist="Ana Sol", title="Song", genre="House")
    i = audio_identity(p)
    data = p.read_bytes()
    assert data[:3] == b"ID3" and i.audio_start > 10 and data[i.audio_start:i.audio_start + 4] == FRAME[:4]
    assert i.audio_start + i.audio_length == len(data) - 128  # the ID3v1 tag is left out
    assert _span(p, i) == frames(400) and i.sha256 == hashlib.sha256(frames(400)).hexdigest()
    assert (i.size, i.mtime_ns) == (p.stat().st_size, p.stat().st_mtime_ns)
    assert set(i.proof()) == set(PROOF_FIELDS)
    bare = mp3(tmp_path / "bare.mp3")
    assert audio_identity(bare).audio_start == 0 and audio_identity(bare).audio_length == 400 * 72
    assert mpeg_frame_length(FRAME[:4]) == 72
    assert mpeg_frame_length(bytes([0xFF, 0xFB, 0x90, 0x64])) == 417  # MPEG-1 Layer III, 128 kbps, 44.1 kHz


def test_m4a_flac_wav_and_aiff_find_their_audio(tmp_path):
    audio = bytes(range(256)) * 40
    for name, make, offset in (("a.m4a", m4a, None), ("a.flac", flac, None), ("a.wav", wav, None),
                               ("a.aiff", aiff, None), ("a.aif", aiff, None)):
        p = make(tmp_path / name, audio)
        i = audio_identity(p)
        assert i is not None, name
        body = _span(p, i)
        assert audio in body and len(body) <= len(audio) + 10, name
    # m4a: the payload of the mdat atom exactly; a tag of the same length in moov's udta keeps
    # the identity, a longer one moves the audio
    a, b = m4a(tmp_path / "x.m4a", audio), m4a(tmp_path / "y.m4a", audio, tag=b"Kaya Mo")
    assert _span(a, audio_identity(a)) == audio and same_audio(audio_identity(a), audio_identity(b))
    c = m4a(tmp_path / "z.m4a", audio, tag=b"Ana Sol and friends")
    assert audio_identity(c).audio_start != audio_identity(a).audio_start
    assert not same_audio(audio_identity(a), audio_identity(c))
    # wav: a tag chunk after the data does not move it
    w1, w2 = wav(tmp_path / "w1.wav", audio), wav(tmp_path / "w2.wav", audio, extra=chunk(b"LIST", b"abcd", "little"))
    assert audio_identity(w1).audio_start == audio_identity(w2).audio_start
    assert audio_identity(w1).sha256 == audio_identity(w2).sha256  # sizes differ, so not the same file
    assert not same_audio(audio_identity(w1), audio_identity(w2))


FORMATS = (("wav", wav), ("aiff", aiff), ("flac", flac), ("m4a", m4a))


def test_the_same_data_at_another_sample_rate_is_not_the_same_audio(tmp_path):
    """L7a: the identity also covers what says how the audio bytes play (wav's "fmt ", aiff's
    COMM, flac's STREAMINFO, m4a's moov without its tags): the same data at 44.1 and at
    48 kHz, same size and same place, is not the same audio."""
    audio = bytes(range(256)) * 40
    for name, make in FORMATS:
        a, b = make(tmp_path / f"a.{name}", audio, rate=44100), make(tmp_path / f"b.{name}", audio, rate=48000)
        ia, ib = audio_identity(a), audio_identity(b)
        assert ia is not None and ib is not None, name
        assert (ia.size, ia.audio_start, ia.audio_length) == (ib.size, ib.audio_start, ib.audio_length), name
        assert _span(a, ia) == _span(b, ib), name  # the very same data bytes
        assert ia.sha256 != ib.sha256 and not same_audio(ia, ib), name


def test_a_tag_rewrite_of_the_same_length_leaves_the_identity_equal(tmp_path):
    """L7a: the tags stay out (wav LIST, aiff NAME, flac VORBIS_COMMENT, m4a udta)."""
    audio = bytes(range(256)) * 40
    for name, make in FORMATS:
        a = make(tmp_path / f"a.{name}", audio, tag=b"Ana Sol - Song")
        b = make(tmp_path / f"b.{name}", audio, tag=b"Kaya Mo - Glow")
        assert a.read_bytes() != b.read_bytes(), name
        assert same_audio(audio_identity(a), audio_identity(b)), name


def test_an_m4a_whose_moov_cannot_be_read_cleanly_is_cannot_tell(tmp_path):
    """L7a: when moov cannot be taken apart cleanly, an m4a answers "cannot tell"."""
    audio = bytes(range(256)) * 40
    ftyp, mdat = atom(b"ftyp", b"M4A \0\0\0\0"), atom(b"mdat", audio)
    good = atom(b"moov", atom(b"mvhd", bytes(100)))
    cases = {
        "no moov": ftyp + mdat,
        "two moov": ftyp + good + good + mdat,
        "a child past its end": ftyp + atom(b"moov", struct.pack(">I", 500) + b"mvhd" + bytes(40)) + mdat,
        "a child of size 0": ftyp + atom(b"moov", bytes(8) + bytes(32)) + mdat,
        "a child too small": ftyp + atom(b"moov", struct.pack(">I", 4) + b"mvhd" + bytes(32)) + mdat,
    }
    for why, data in cases.items():
        p = tmp_path / f"{why}.m4a"
        p.write_bytes(data)
        assert audio_identity(p) is None, why
    p = tmp_path / "fine.m4a"
    p.write_bytes(ftyp + good + mdat)
    assert audio_identity(p) is not None


def test_the_cache_never_answers_with_an_identity_worked_out_before_l7a(tmp_path):
    """A cache row from before L7a (its hash covered the audio data only) is never used."""
    import sqlite3

    from librarian.paths import norm_key

    p = wav(tmp_path / "a.wav", bytes(range(256)) * 40)
    cache = MetaCache(tmp_path / "support" / "c.sqlite")
    cache.close()
    st = p.stat()
    con = sqlite3.connect(tmp_path / "support" / "c.sqlite")
    con.execute("CREATE TABLE IF NOT EXISTS ident (key TEXT PRIMARY KEY, path TEXT, size INTEGER, "
                "mtime_ns INTEGER, start INTEGER, length INTEGER, sha256 TEXT)")  # as the app made it before L7a
    con.execute("INSERT OR REPLACE INTO ident VALUES (?,?,?,?,?,?,?)",
                (norm_key(p), str(p), st.st_size, st.st_mtime_ns, 0, st.st_size, "0" * 64))
    con.commit()
    con.close()
    cache = MetaCache(tmp_path / "support" / "c.sqlite")
    assert cache.identity(p) == audio_identity(p) and cache.identified == 1
    cache.close()


def test_a_tag_rewritten_with_mutagen_leaves_the_identity_equal(tmp_path):
    """A library copy made by copying the file and rewriting its genre tag: same size, same
    audio start, so the same audio at the same place."""
    a = mp3(tmp_path / "dl" / "Ana Sol - Song.mp3", artist="Ana Sol", title="Song", genre="Afro House")
    b = tmp_path / "lib" / "House" / "Ana Sol - Song.mp3"
    b.parent.mkdir(parents=True)
    shutil.copyfile(a, b)
    t = EasyID3(b)
    t["genre"] = "House"
    t.save()
    assert EasyID3(b)["genre"] == ["House"] and b.read_bytes() != a.read_bytes()
    ia, ib = audio_identity(a), audio_identity(b)
    assert a.stat().st_size == b.stat().st_size
    assert (ia.audio_start, ia.audio_length, ia.sha256) == (ib.audio_start, ib.audio_length, ib.sha256)
    assert same_audio(ia, ib)


def test_a_tag_rewrite_that_moves_the_audio_gives_a_different_start(tmp_path):
    a = mp3(tmp_path / "a.mp3", artist="Ana Sol", title="Song")
    b = tmp_path / "b.mp3"
    shutil.copyfile(a, b)
    tags = ID3(b)
    tags.add(COMM(encoding=3, lang="eng", desc="", text="x" * 20000))  # far more than the padding
    tags.save(b)
    ia, ib = audio_identity(a), audio_identity(b)
    assert ib.audio_start > ia.audio_start and ia.sha256 == ib.sha256
    assert not same_audio(ia, ib)


def test_different_audio_gives_a_different_hash(tmp_path):
    a = mp3(tmp_path / "a.mp3", fill=0, artist="Ana Sol", title="Song")
    b = mp3(tmp_path / "b.mp3", fill=7, artist="Ana Sol", title="Song")
    ia, ib = audio_identity(a), audio_identity(b)
    assert ia.size == ib.size and ia.audio_start == ib.audio_start and ia.sha256 != ib.sha256
    assert not same_audio(ia, ib)


def test_cannot_tell_for_odd_truncated_and_mostly_tag_files(tmp_path):
    audio = bytes(range(256)) * 40
    # another format, a file that does not parse, an mp3 that does not start on a frame
    (tmp_path / "a.ogg").write_bytes(b"OggS" + audio)
    (tmp_path / "noise.mp3").write_bytes(os.urandom(4) + b"\x00" * 5000)
    (tmp_path / "noise.m4a").write_bytes(audio)
    (tmp_path / "noise.flac").write_bytes(audio)
    (tmp_path / "noise.wav").write_bytes(audio)
    for name in ("a.ogg", "noise.mp3", "noise.m4a", "noise.flac", "noise.wav"):
        assert audio_identity(tmp_path / name) is None, name
    # truncated: inside the data chunk, inside the mdat atom, inside the ID3 tag
    w = wav(tmp_path / "t.wav", audio)
    w.write_bytes(w.read_bytes()[:-100])
    m = m4a(tmp_path / "t.m4a", audio)
    m.write_bytes(m.read_bytes()[:-100])
    t = mp3(tmp_path / "t.mp3", artist="Ana Sol", title="Song")
    t.write_bytes(t.read_bytes()[:200])
    assert audio_identity(w) is None and audio_identity(m) is None and audio_identity(t) is None
    # two mdat atoms, two data chunks: cannot tell which
    two = tmp_path / "two.m4a"
    two.write_bytes(atom(b"ftyp", b"M4A \0\0\0\0") + atom(b"mdat", audio) + atom(b"mdat", audio))
    assert audio_identity(two) is None
    # an audio part shorter than half the file (a big picture in the tag)
    small = mp3(tmp_path / "small.mp3", n=20, artist="Ana Sol", title="Song")
    tags = ID3(small)
    tags.add(COMM(encoding=3, lang="eng", desc="", text="x" * 4000))
    tags.save(small)
    assert audio_identity(small) is None
    assert audio_identity(tmp_path / "missing.mp3") is None


def _cloud(monkeypatch, *modules):
    real = os.lstat

    class Flagged:
        def __init__(self, s):
            self._s = s

        def __getattr__(self, n):
            return SF_DATALESS if n == "st_flags" else getattr(self._s, n)

    for m in modules:
        monkeypatch.setattr(m.os, "lstat", lambda p, *a, **k: Flagged(real(p)))
    real_open = builtins.open

    def no_open(p, *a, **k):
        if str(p).endswith(".mp3"):
            pytest.fail(f"a cloud-only file was opened: {p}")
        return real_open(p, *a, **k)

    monkeypatch.setattr(builtins, "open", no_open)


def test_a_cloud_only_file_is_never_opened(tmp_path, monkeypatch):
    from librarian.window import metacache

    p = mp3(tmp_path / "a.mp3", artist="Ana Sol", title="Song")
    cache = MetaCache(tmp_path / "support" / "c.sqlite")
    _cloud(monkeypatch, audioid, metacache)
    assert audio_identity(p) is None
    assert cache.identity(p, identify=lambda x: pytest.fail("worked out for a cloud-only file")) is None
    cache.close()


def test_the_cache_keeps_the_identity_by_path_size_and_time(tmp_path):
    p = mp3(tmp_path / "a.mp3", artist="Ana Sol", title="Song")
    odd = tmp_path / "a.ogg"
    odd.write_bytes(b"OggS" * 100)
    cache = MetaCache(tmp_path / "support" / "c.sqlite")
    first = cache.identity(p)
    assert first == audio_identity(p) and cache.identified == 1
    assert cache.identity(p) == first and cache.identified == 1  # from the cache
    assert cache.identity(odd) is None and cache.identity(odd) is None and cache.identified == 2  # "cannot tell" kept
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # the time moved: worked out again
    again = cache.identity(p)
    assert cache.identified == 3 and again.mtime_ns == st.st_mtime_ns + 1_000_000_000 and again.sha256 == first.sha256
    cache.close()
    reopened = MetaCache(tmp_path / "support" / "c.sqlite")
    assert reopened.identity(p) == again and reopened.identified == 0  # it survives a restart
    reopened.close()
