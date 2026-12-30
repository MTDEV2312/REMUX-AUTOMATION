"""Domain model representing an analyzed multimedia container file."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from models.media_track import AttachmentInfo, MediaTrack


@dataclass(frozen=True)
class MediaFile:
    """Structured analysis result produced by ``MediaAnalyzer``."""

    path: Path
    size_bytes: int
    format_name: str
    format_long_name: str = ""
    duration_seconds: float | None = None
    bit_rate: int | None = None
    video_tracks: tuple[MediaTrack, ...] = ()
    attached_pics: tuple[MediaTrack, ...] = ()
    audio_tracks: tuple[MediaTrack, ...] = ()
    subtitle_tracks: tuple[MediaTrack, ...] = ()
    attachments: tuple[AttachmentInfo, ...] = ()
    other_tracks: tuple[MediaTrack, ...] = ()
    chapters_count: int = 0
    global_tags: dict[str, str] = field(default_factory=dict)

    @property
    def primary_video(self) -> MediaTrack | None:
        """Return the default real video track, or the first video track if none is default."""
        if not self.video_tracks:
            return None
        for track in self.video_tracks:
            if track.is_default:
                return track
        return self.video_tracks[0]

    @property
    def has_video(self) -> bool:
        """Return True if at least one non-cover-art video stream exists."""
        return bool(self.video_tracks)

    @property
    def has_audio(self) -> bool:
        """Return True if at least one audio stream exists."""
        return bool(self.audio_tracks)

    @property
    def resolution_tier(self) -> str:
        """Classify the primary video into a standard resolution tier.

        Uses width thresholds in addition to height so widescreen cropped releases
        such as ``1920x800`` are accurately classified as ``1080p``.
        """
        video = self.primary_video
        if video is None or not video.width or not video.height:
            return "unknown"

        width, height = video.width, video.height
        if width >= 3800 or height >= 2100:
            return "2160p (4K)"
        if width >= 2500 or height >= 1400:
            return "1440p"
        if width >= 1800 or height >= 1000:
            return "1080p"
        if width >= 1200 or height >= 700:
            return "720p"
        if width >= 800 or height >= 480:
            return "480p"
        return "SD"
