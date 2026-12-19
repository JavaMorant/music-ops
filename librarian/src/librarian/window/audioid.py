"""The window's name for the core's audio identity (window ruling L7, writer ruling
W14.10a): ``librarian.audioid`` is the one implementation, used by the engine and by the
window alike."""

from ..audioid import FINDERS, Identity, audio_identity, mpeg_frame_length, same_audio

__all__ = ["Identity", "audio_identity", "same_audio", "mpeg_frame_length", "FINDERS"]
