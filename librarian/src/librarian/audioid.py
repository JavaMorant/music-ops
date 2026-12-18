"""The same audio at the same place (window ruling L7; in the core since W14.10a).

``audio_identity(path)`` finds where a file's audio data starts, how long it is and its
SHA-256, with the tags left out:

* mp3: the bytes after an ID3v2 tag and before an ID3v1 tag, starting on an MPEG frame;
* m4a: the payload of the one top-level ``mdat`` atom;
* flac: the frames after the metadata blocks;
* wav: the ``data`` chunk; aiff: the ``SSND`` chunk.

It answers None, "cannot tell" (never a guess), for any other format, a file it cannot
parse, an audio part shorter than half the file, a file that changed while it was read,
and a cloud-only file, which is never opened (ruling G13). Two files hold the same audio
at the same place when their sizes, starts, lengths and hashes are all equal
(``same_audio``). The window keeps the answers in the metadata cache by (path, size,
modified time); the identity carries the fields of the writer's proof
(``model.PROOF_FIELDS``). The engine works the identity out itself, from the files' bytes,
before a run with an edit 10 changes anything (writer ruling W14.10a), so this module is
part of the core and imports nothing from the window.
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .model import PROOF_FIELDS

CHUNK = 1 << 20
SF_DATALESS = 0x40000000  # macOS: the file's bytes are not on this Mac (an iCloud placeholder, ruling G13)


def is_cloud_only(st: os.stat_result) -> bool:
    """True for an iCloud placeholder, from the folder entry only (lstat)."""
    return bool(getattr(st, "st_flags", 0) & SF_DATALESS)


@dataclass(frozen=True)
class Identity:
    size: int
    mtime_ns: int
    audio_start: int
    audio_length: int
    sha256: str

    def proof(self) -> dict:
        """This file's part of the writer's proof (W14.10)."""
        return {k: getattr(self, k) for k in PROOF_FIELDS}


def same_audio(a: Identity | None, b: Identity | None) -> bool:
    """Two files hold the same audio at the same place: sizes, starts, lengths and hashes
    all equal. "Cannot tell" on either side is never the same."""
    return a is not None and b is not None and (a.size, a.audio_start, a.audio_length, a.sha256) == (
        b.size, b.audio_start, b.audio_length, b.sha256)


# --- mp3 ------------------------------------------------------------------------------------------
_BITRATES = {  # (MPEG-1?, layer) -> kbps by index
    (True, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def mpeg_frame_length(h: bytes) -> int | None:
    """The length of the MPEG audio frame whose 4-byte header is ``h``, or None when it
    is not a valid header."""
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return None
    version, layer_bits = (h[1] >> 3) & 3, (h[1] >> 1) & 3
    bi, si, pad = h[2] >> 4, (h[2] >> 2) & 3, (h[2] >> 1) & 1
    if version == 1 or layer_bits == 0 or bi in (0, 15) or si == 3:
        return None
    layer = 4 - layer_bits
    mpeg1 = version == 3
    br, sr = _BITRATES[(mpeg1, layer)][bi] * 1000, _RATES[version][si]
    if layer == 1:
        return (12 * br // sr + pad) * 4
    if layer == 3 and not mpeg1:
        return 72 * br // sr + pad
    return 144 * br // sr + pad


def _mp3(f, size: int):
    f.seek(0)
    head = f.read(10)
    start = 0
    if head[:3] == b"ID3":
        if len(head) < 10 or any(b & 0x80 for b in head[6:10]):
            return None
        tag = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
        start = 10 + tag + (10 if head[5] & 0x10 else 0)
    end = size
    if size >= 128:
        f.seek(size - 128)
        if f.read(3) == b"TAG":
            end = size - 128
    if start + 4 > end:
        return None
    f.seek(start)
    n = mpeg_frame_length(f.read(4))
    if n is None or start + n > end:
        return None
    if start + n + 4 <= end:  # the next frame starts where this one ends
        f.seek(start + n)
        if mpeg_frame_length(f.read(4)) is None:
            return None
    return start, end - start


# --- m4a ------------------------------------------------------------------------------------------
def _m4a(f, size: int):
    pos, mdat, first = 0, [], None
    while pos < size:
        f.seek(pos)
        h = f.read(8)
        if len(h) < 8:
            return None
        n, kind, hl = int.from_bytes(h[:4], "big"), h[4:8], 8
        if n == 1:
            big = f.read(8)
            if len(big) < 8:
                return None
            n, hl = int.from_bytes(big, "big"), 16
        elif n == 0:
            n = size - pos
        if n < hl or pos + n > size:
            return None
        first = first or kind
        if kind == b"mdat":
            mdat.append((pos + hl, n - hl))
        pos += n
    if first != b"ftyp" or len(mdat) != 1:
        return None
    return mdat[0]


# --- flac -----------------------------------------------------------------------------------------
def _flac(f, size: int):
    f.seek(0)
    if f.read(4) != b"fLaC":
        return None
    pos, first = 4, True
    while True:
        f.seek(pos)
        h = f.read(4)
        if len(h) < 4:
            return None
        kind = h[0] & 0x7F
        if kind == 127 or (first and kind != 0):  # STREAMINFO comes first
            return None
        first = False
        pos += 4 + int.from_bytes(h[1:4], "big")
        if pos > size:
            return None
        if h[0] & 0x80:
            break
    f.seek(pos)
    sync = f.read(2)
    if len(sync) < 2 or sync[0] != 0xFF or (sync[1] & 0xFE) != 0xF8:
        return None
    return pos, size - pos


# --- wav and aiff ---------------------------------------------------------------------------------
def _chunks(f, size: int, *, magic: bytes, forms: tuple, order: str, audio: bytes, needs: bytes):
    f.seek(0)
    h = f.read(12)
    if len(h) < 12 or h[:4] != magic or h[8:12] not in forms:
        return None
    end = 8 + int.from_bytes(h[4:8], order)
    if end > size:
        return None
    pos, found, seen = 12, [], set()
    while pos + 8 <= end:
        f.seek(pos)
        c = f.read(8)
        n = int.from_bytes(c[4:8], order)
        if pos + 8 + n > end:
            return None
        seen.add(c[:4])
        if c[:4] == audio:
            found.append((pos + 8, n))
        pos += 8 + n + (n & 1)
    if needs not in seen or len(found) != 1:
        return None
    return found[0]


def _wav(f, size: int):
    return _chunks(f, size, magic=b"RIFF", forms=(b"WAVE",), order="little", audio=b"data", needs=b"fmt ")


def _aiff(f, size: int):
    return _chunks(f, size, magic=b"FORM", forms=(b"AIFF", b"AIFC"), order="big", audio=b"SSND", needs=b"COMM")


FINDERS = {".mp3": _mp3, ".m4a": _m4a, ".flac": _flac, ".wav": _wav, ".aif": _aiff, ".aiff": _aiff}


def audio_identity(path) -> Identity | None:
    """Where the audio data of ``path`` starts, its length and its SHA-256, or None:
    "cannot tell" (see the module's notes). A cloud-only file is never opened."""
    path = Path(path)
    find = FINDERS.get(path.suffix.lower())
    if find is None:
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or is_cloud_only(st):
        return None
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            size = st.st_size
            span = find(f, size)
            if span is None:
                return None
            start, length = span
            if length <= 0 or start + length > size or 2 * length < size:
                return None
            f.seek(start)
            h, left = hashlib.sha256(), length
            while left:
                block = f.read(min(CHUNK, left))
                if not block:
                    return None
                h.update(block)
                left -= len(block)
            after = os.fstat(f.fileno())
    except (OSError, ValueError):
        return None
    if (after.st_size, after.st_mtime_ns) != (size, st.st_mtime_ns):
        return None  # it changed while it was read
    return Identity(size, st.st_mtime_ns, start, length, h.hexdigest())


__all__ = ["Identity", "audio_identity", "same_audio", "mpeg_frame_length", "FINDERS"]
