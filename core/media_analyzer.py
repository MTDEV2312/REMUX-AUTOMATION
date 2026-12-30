"""Transform raw FFprobe JSON payloads into typed domain models."""

from __future__ import annotations

import re
from fractions import Fraction
from pathlib import Path
from typing import Any

from core.ffprobe_manager import FFprobeManager, InvalidMediaFileError
from models.media_file import MediaFile
from models.media_track import AttachmentInfo, MediaTrack, TrackType
from utils.logger import get_logger

logger = get_logger("media_analyzer")

_HMS_PATTERN = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)\s*$")
_MISSING_SENTINELS = frozenset({"", "n/a", "none", "unknown"})


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lower() in _MISSING_SENTINELS:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            as_float = float(text)
            return int(as_float) if as_float.is_integer() else None
        except ValueError:
            return None


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text.lower() in _MISSING_SENTINELS:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_hms_duration(value: Any) -> float | None:
    """Parse ``HH:MM:SS.nnnnnnnnn`` Matroska duration tags or plain float seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 else None

    text = str(value).strip()
    if text.lower() in _MISSING_SENTINELS:
        return None

    match = _HMS_PATTERN.match(text)
    if match:
        hours = int(match.group(1))
        minutes = int(match.group(2))
        seconds = float(match.group(3))
        return hours * 3600.0 + minutes * 60.0 + seconds

    parsed = _parse_float(text)
    if parsed is not None and parsed >= 0:
        return parsed
    return None


def _parse_fps(avg_frame_rate: Any, r_frame_rate: Any) -> tuple[str | None, float | None]:
    """Parse rational and decimal FPS, preferring ``avg_frame_rate`` when valid."""
    for candidate in (avg_frame_rate, r_frame_rate):
        if candidate is None:
            continue
        text = str(candidate).strip()
        if not text or text.lower() in _MISSING_SENTINELS or text in {"0/0", "0"}:
            continue
        try:
            fraction = Fraction(text)
        except (ValueError, ZeroDivisionError):
            continue
        if fraction > 0:
            return f"{fraction.numerator}/{fraction.denominator}", float(fraction)
    return None, None


def _normalize_tags(raw_tags: Any) -> dict[str, str]:
    if not isinstance(raw_tags, dict):
        return {}
    return {str(key): str(val) for key, val in raw_tags.items() if val is not None}


def _get_tag_case_insensitive(tags: dict[str, str], target_key: str) -> str | None:
    target_lower = target_key.lower()
    for key, value in tags.items():
        if key.lower() == target_lower:
            return value
    return None


def _extract_stream_duration(stream: dict[str, Any], tags: dict[str, str]) -> float | None:
    direct = _parse_hms_duration(stream.get("duration"))
    if direct is not None and direct > 0:
        return direct

    for key, value in tags.items():
        key_lower = key.lower()
        if key_lower == "duration" or key_lower.startswith("duration-"):
            parsed = _parse_hms_duration(value)
            if parsed is not None and parsed > 0:
                return parsed
    return None


def _extract_stream_bitrate(stream: dict[str, Any], tags: dict[str, str]) -> int | None:
    direct = _parse_int(stream.get("bit_rate"))
    if direct is not None and direct > 0:
        return direct

    for key, value in tags.items():
        key_lower = key.lower()
        if key_lower == "bps" or key_lower.startswith("bps-"):
            parsed = _parse_int(value)
            if parsed is not None and parsed > 0:
                return parsed
    return None


def _parse_dispositions(raw_disposition: Any) -> dict[str, bool]:
    if not isinstance(raw_disposition, dict):
        return {}
    return {str(key): bool(val) for key, val in raw_disposition.items()}


def _map_track_type(codec_type: str) -> TrackType:
    try:
        return TrackType(codec_type)
    except ValueError:
        return TrackType.UNKNOWN


class MediaAnalyzer:
    """High-level multimedia inspector returning immutable ``MediaFile`` snapshots."""

    def __init__(self, ffprobe_manager: FFprobeManager | None = None) -> None:
        self._ffprobe = ffprobe_manager or FFprobeManager()

    def analyze(
        self,
        media_path: str | Path,
        *,
        require_video: bool = False,
        require_audio: bool = False,
    ) -> MediaFile:
        """Analyze a media file on disk and optionally enforce required stream types."""
        probe_data = self._ffprobe.probe(media_path)
        resolved_path = Path(media_path).resolve()
        media_file = self.parse_probe_data(resolved_path, probe_data)

        if require_video and not media_file.has_video:
            raise InvalidMediaFileError(
                f"El archivo multimedia no contiene una pista de video: {resolved_path}"
            )
        if require_audio and not media_file.has_audio:
            raise InvalidMediaFileError(
                f"El archivo multimedia no contiene una pista de audio: {resolved_path}"
            )

        logger.debug(
            "Analyzed '%s': format=%s, video=%d, audio=%d, subs=%d, attachments=%d",
            resolved_path.name,
            media_file.format_name,
            len(media_file.video_tracks),
            len(media_file.audio_tracks),
            len(media_file.subtitle_tracks),
            len(media_file.attachments),
        )
        return media_file

    @staticmethod
    def parse_probe_data(media_path: Path, probe_data: dict[str, Any]) -> MediaFile:
        """Convert raw FFprobe JSON payload into a normalized ``MediaFile``."""
        raw_format = probe_data.get("format")
        fmt = raw_format if isinstance(raw_format, dict) else {}
        global_tags = _normalize_tags(fmt.get("tags"))

        size_bytes = _parse_int(fmt.get("size"))
        if size_bytes is None:
            try:
                size_bytes = media_path.stat().st_size if media_path.exists() else 0
            except OSError:
                size_bytes = 0

        format_name = str(fmt.get("format_name") or "").strip()
        format_long_name = str(fmt.get("format_long_name") or "").strip()
        duration_seconds = _parse_hms_duration(fmt.get("duration"))
        bit_rate = _parse_int(fmt.get("bit_rate"))

        raw_chapters = probe_data.get("chapters")
        chapters_count = len(raw_chapters) if isinstance(raw_chapters, list) else 0

        video_tracks: list[MediaTrack] = []
        attached_pics: list[MediaTrack] = []
        audio_tracks: list[MediaTrack] = []
        subtitle_tracks: list[MediaTrack] = []
        attachments: list[AttachmentInfo] = []
        other_tracks: list[MediaTrack] = []

        # Track 0-based index per FFprobe codec_type to match FFmpeg stream specifiers.
        type_counters: dict[str, int] = {}
        raw_streams = probe_data.get("streams")
        streams = raw_streams if isinstance(raw_streams, list) else []

        for fallback_idx, stream in enumerate(streams):
            if not isinstance(stream, dict):
                continue

            codec_type = str(stream.get("codec_type") or "unknown").strip().lower()
            relative_index = type_counters.get(codec_type, 0)
            type_counters[codec_type] = relative_index + 1

            stream_index = _parse_int(stream.get("index"))
            if stream_index is None:
                stream_index = fallback_idx

            codec_name = str(stream.get("codec_name") or "unknown").strip().lower()
            codec_long_name = str(stream.get("codec_long_name") or "").strip()
            tags = _normalize_tags(stream.get("tags"))

            if codec_type == TrackType.ATTACHMENT.value:
                attachments.append(
                    AttachmentInfo(
                        stream_index=stream_index,
                        filename=_get_tag_case_insensitive(tags, "filename"),
                        mimetype=_get_tag_case_insensitive(tags, "mimetype"),
                        codec_name=codec_name,
                        tags=tags,
                    )
                )
                continue

            dispositions = _parse_dispositions(stream.get("disposition"))
            is_attached_pic = bool(dispositions.get("attached_pic", False))
            language = _get_tag_case_insensitive(tags, "language")
            title = _get_tag_case_insensitive(tags, "title")

            fps_rational: str | None = None
            fps_float: float | None = None
            width: int | None = None
            height: int | None = None
            channels: int | None = None
            channel_layout: str | None = None
            sample_rate: int | None = None

            if codec_type == TrackType.VIDEO.value:
                width = _parse_int(stream.get("width"))
                height = _parse_int(stream.get("height"))
                fps_rational, fps_float = _parse_fps(
                    stream.get("avg_frame_rate"), stream.get("r_frame_rate")
                )
            elif codec_type == TrackType.AUDIO.value:
                channels = _parse_int(stream.get("channels"))
                raw_layout = stream.get("channel_layout")
                channel_layout = (
                    str(raw_layout).strip()
                    if raw_layout and str(raw_layout).strip().lower() not in _MISSING_SENTINELS
                    else None
                )
                sample_rate = _parse_int(stream.get("sample_rate"))

            track = MediaTrack(
                stream_index=stream_index,
                relative_index=relative_index,
                track_type=_map_track_type(codec_type),
                codec_name=codec_name,
                codec_long_name=codec_long_name,
                language=language,
                title=title,
                is_default=bool(dispositions.get("default", False)),
                is_forced=bool(dispositions.get("forced", False)),
                is_attached_pic=is_attached_pic,
                duration_seconds=_extract_stream_duration(stream, tags),
                bit_rate=_extract_stream_bitrate(stream, tags),
                width=width,
                height=height,
                fps_rational=fps_rational,
                fps_float=fps_float,
                channels=channels,
                channel_layout=channel_layout,
                sample_rate=sample_rate,
                dispositions=dispositions,
                extra_tags=tags,
            )

            if codec_type == TrackType.VIDEO.value:
                if is_attached_pic:
                    attached_pics.append(track)
                else:
                    video_tracks.append(track)
            elif codec_type == TrackType.AUDIO.value:
                audio_tracks.append(track)
            elif codec_type == TrackType.SUBTITLE.value:
                subtitle_tracks.append(track)
            else:
                other_tracks.append(track)

        return MediaFile(
            path=media_path,
            size_bytes=size_bytes,
            format_name=format_name,
            format_long_name=format_long_name,
            duration_seconds=duration_seconds,
            bit_rate=bit_rate,
            video_tracks=tuple(video_tracks),
            attached_pics=tuple(attached_pics),
            audio_tracks=tuple(audio_tracks),
            subtitle_tracks=tuple(subtitle_tracks),
            attachments=tuple(attachments),
            other_tracks=tuple(other_tracks),
            chapters_count=chapters_count,
            global_tags=global_tags,
        )
