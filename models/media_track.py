"""Domain models representing individual media streams and container attachments."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

_UNSPECIFIED_LANGUAGES = frozenset({"", "und", "unk", "unknown"})


class TrackType(str, Enum):
    """Stream type classification matching FFprobe ``codec_type`` values."""

    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLE = "subtitle"
    ATTACHMENT = "attachment"
    DATA = "data"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class MediaTrack:
    """Normalized metadata for a single video, audio, subtitle, or data stream."""

    stream_index: int
    relative_index: int
    track_type: TrackType
    codec_name: str
    codec_long_name: str = ""
    language: str | None = None
    title: str | None = None
    is_default: bool = False
    is_forced: bool = False
    is_attached_pic: bool = False
    duration_seconds: float | None = None
    bit_rate: int | None = None
    width: int | None = None
    height: int | None = None
    fps_rational: str | None = None
    fps_float: float | None = None
    channels: int | None = None
    channel_layout: str | None = None
    sample_rate: int | None = None
    dispositions: dict[str, bool] = field(default_factory=dict)
    extra_tags: dict[str, str] = field(default_factory=dict)

    @property
    def resolution_label(self) -> str | None:
        """Return ``WIDTHxHEIGHT`` for streams with positive dimensions."""
        if self.width and self.height and self.width > 0 and self.height > 0:
            return f"{self.width}x{self.height}"
        return None

    @property
    def is_language_unspecified(self) -> bool:
        """Return True when the stream language tag is missing or indeterminate."""
        if self.language is None:
            return True
        return self.language.strip().lower() in _UNSPECIFIED_LANGUAGES

    @property
    def active_dispositions(self) -> list[str]:
        """Return sorted disposition flag names currently enabled on this stream."""
        return sorted(name for name, enabled in self.dispositions.items() if enabled)


@dataclass(frozen=True)
class AttachmentInfo:
    """Normalized metadata for an embedded container attachment (for example, fonts)."""

    stream_index: int
    filename: str | None = None
    mimetype: str | None = None
    codec_name: str = ""
    tags: dict[str, str] = field(default_factory=dict)
