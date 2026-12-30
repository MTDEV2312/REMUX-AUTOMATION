"""Manual audio selection rules and explicit FFmpeg stream-mapping planner."""

from __future__ import annotations

import re

from models.media_file import MediaFile
from models.media_track import MediaTrack
from models.remux_job import (
    AudioCandidate,
    NewTrackConfig,
    SubtitleAction,
    SubtitlePlanItem,
    TrackPlan,
)
from utils.file_utils import RemuxBaseError
from utils.logger import get_logger

logger = get_logger("track_manager")

MKV_COPY_SUBTITLE_CODECS = frozenset(
    {
        "subrip",
        "srt",
        "ass",
        "ssa",
        "hdmv_pgs_subtitle",
        "dvd_subtitle",
        "webvtt",
        "dvb_subtitle",
    }
)
MKV_CONVERT_TO_SRT_SUBTITLE_CODECS = frozenset({"mov_text"})
MKV_COVER_ART_CODECS = frozenset({"mjpeg", "png", "webp"})
UNSUPPORTED_MKV_AUDIO_CODECS = frozenset({"", "unknown", "none", "bin_data"})
_ISO_639_2_PATTERN = re.compile(r"^[a-z]{3}$")


class TrackManagerError(RemuxBaseError):
    """Base exception for track selection and mapping errors."""


class TrackSelectionError(TrackManagerError):
    """Raised when manual track selection or track metadata configuration is invalid."""


class IncompatibleTrackError(TrackManagerError):
    """Raised when source files lack required compatible streams for MKV remuxing."""


class TrackManager:
    """Enforce manual secondary audio selection and generate explicit FFmpeg mappings."""

    def list_secondary_audio_candidates(
        self, secondary_file: MediaFile
    ) -> list[AudioCandidate]:
        """Return display-ready audio track candidates from the secondary file.

        This method intentionally performs no automatic language matching or selection.
        """
        candidates: list[AudioCandidate] = []
        for audio_index, track in enumerate(secondary_file.audio_tracks):
            language_display = (
                "Unspecified"
                if track.is_language_unspecified
                else str(track.language).strip()
            )
            candidates.append(
                AudioCandidate(
                    stream_index=track.stream_index,
                    audio_index=audio_index,
                    language=track.language,
                    language_display=language_display,
                    title=track.title,
                    codec_name=track.codec_name,
                    channels=track.channels,
                    channel_layout=track.channel_layout,
                    sample_rate=track.sample_rate,
                    duration_seconds=track.duration_seconds,
                    dispositions=tuple(track.active_dispositions),
                    is_default=track.is_default,
                )
            )
        return candidates

    def validate_manual_selection(
        self, secondary_file: MediaFile, config: NewTrackConfig
    ) -> MediaTrack:
        """Validate explicit user track selection and target metadata settings."""
        if not secondary_file.has_audio:
            raise IncompatibleTrackError(
                f"Secondary file contains no audio tracks: {secondary_file.path}"
            )

        if config.source_stream_index is None:
            raise TrackSelectionError(
                "An explicit secondary audio track must be selected manually before remuxing."
            )

        selected_track: MediaTrack | None = None
        for track in secondary_file.audio_tracks:
            if track.stream_index == config.source_stream_index:
                selected_track = track
                break

        if selected_track is None:
            raise TrackSelectionError(
                f"Stream index {config.source_stream_index} is not a valid audio track in "
                f"secondary file: {secondary_file.path}"
            )

        codec_lower = selected_track.codec_name.strip().lower()
        if codec_lower in UNSUPPORTED_MKV_AUDIO_CODECS:
            raise IncompatibleTrackError(
                f"Selected audio track (stream {selected_track.stream_index}) uses an "
                f"unsupported or unknown codec for MKV: '{selected_track.codec_name}'."
            )

        normalized_lang = config.language.strip().lower() if isinstance(config.language, str) else ""
        if not _ISO_639_2_PATTERN.match(normalized_lang):
            raise TrackSelectionError(
                f"Language code must be a 3-letter ISO 639-2 code (for example, 'spa'), "
                f"got: '{config.language}'."
            )

        normalized_title = config.title.strip() if isinstance(config.title, str) else ""
        if not normalized_title:
            raise TrackSelectionError("Target track title cannot be empty.")

        return selected_track

    def classify_subtitle(self, track: MediaTrack) -> tuple[SubtitleAction, str]:
        """Determine how a subtitle stream should be handled for Matroska output."""
        codec_lower = track.codec_name.strip().lower()
        if codec_lower in MKV_COPY_SUBTITLE_CODECS:
            return SubtitleAction.COPY, ""
        if codec_lower in MKV_CONVERT_TO_SRT_SUBTITLE_CODECS:
            return (
                SubtitleAction.CONVERT_SRT,
                f"Subtitle stream {track.stream_index} ({codec_lower}) cannot be stream-copied "
                "into MKV and will be converted to SRT text without re-encoding video or audio.",
            )
        return (
            SubtitleAction.SKIP,
            f"Subtitle stream {track.stream_index} ({codec_lower}) is incompatible with MKV "
            "and will be excluded.",
        )

    def build_track_plan(
        self,
        primary_file: MediaFile,
        secondary_file: MediaFile,
        config: NewTrackConfig,
    ) -> TrackPlan:
        """Build a deterministic, explicit FFmpeg mapping plan for MKV remuxing."""
        primary_video = primary_file.primary_video
        if primary_video is None:
            raise IncompatibleTrackError(
                f"Primary file does not contain a video track: {primary_file.path}"
            )

        selected_track = self.validate_manual_selection(secondary_file, config)
        normalized_lang = config.language.strip().lower()
        normalized_title = config.title.strip()

        warnings: list[str] = []
        args: list[str] = []

        if len(primary_file.video_tracks) > 1:
            warnings.append(
                f"Primary file contains {len(primary_file.video_tracks)} video tracks; "
                f"only primary video stream {primary_video.stream_index} will be mapped."
            )

        secondary_video = secondary_file.primary_video
        if (
            secondary_video is not None
            and primary_video.width
            and primary_video.height
            and secondary_video.width
            and secondary_video.height
        ):
            primary_pixels = primary_video.width * primary_video.height
            secondary_pixels = secondary_video.width * secondary_video.height
            if secondary_pixels > primary_pixels:
                warnings.append(
                    f"Secondary file resolution ({secondary_video.resolution_label}) is higher "
                    f"than primary file resolution ({primary_video.resolution_label}). "
                    "Verify the files were not swapped."
                )

        # 1. Primary video stream.
        args.extend(["-map", f"0:{primary_video.stream_index}"])

        # 2. Compatible cover art streams from primary file.
        included_attached_pics: list[int] = []
        for pic in primary_file.attached_pics:
            if pic.codec_name.strip().lower() in MKV_COVER_ART_CODECS:
                args.extend(["-map", f"0:{pic.stream_index}"])
                included_attached_pics.append(pic.stream_index)

        # 3. All original audio tracks from primary file, preserving order.
        original_audio_indices: list[int] = []
        for audio in primary_file.audio_tracks:
            args.extend(["-map", f"0:{audio.stream_index}"])
            original_audio_indices.append(audio.stream_index)

        # 4. Selected secondary audio track appended after primary audio tracks.
        args.extend(["-map", f"1:{selected_track.stream_index}"])
        new_audio_output_index = len(original_audio_indices)

        # 5. Subtitles from primary file.
        subtitle_plan: list[SubtitlePlanItem] = []
        next_sub_output_idx = 0
        for sub in primary_file.subtitle_tracks:
            action, reason = self.classify_subtitle(sub)
            if action in (SubtitleAction.COPY, SubtitleAction.CONVERT_SRT):
                args.extend(["-map", f"0:{sub.stream_index}"])
                subtitle_plan.append(
                    SubtitlePlanItem(
                        source_stream_index=sub.stream_index,
                        output_subtitle_index=next_sub_output_idx,
                        source_codec=sub.codec_name,
                        action=action,
                        reason=reason,
                    )
                )
                next_sub_output_idx += 1
                if reason:
                    warnings.append(reason)
            else:
                subtitle_plan.append(
                    SubtitlePlanItem(
                        source_stream_index=sub.stream_index,
                        output_subtitle_index=None,
                        source_codec=sub.codec_name,
                        action=action,
                        reason=reason,
                    )
                )
                if reason:
                    warnings.append(reason)

        # 6. Attachments from primary file.
        included_attachments: list[int] = []
        for attachment in primary_file.attachments:
            args.extend(["-map", f"0:{attachment.stream_index}"])
            included_attachments.append(attachment.stream_index)

        # 7. Excluded data/unknown streams from primary file.
        excluded_others = tuple(track.stream_index for track in primary_file.other_tracks)
        if excluded_others:
            indices_text = ", ".join(str(idx) for idx in excluded_others)
            warnings.append(
                f"Excluded non-AV/data stream(s) from primary file: {indices_text}."
            )

        # 8. Container metadata and chapters copied only from primary file.
        args.extend(["-map_metadata", "0", "-map_chapters", "0"])

        # 9. Stream copy for video and audio; per-track codec rule for subtitles.
        args.extend(["-c:v", "copy", "-c:a", "copy"])
        for item in subtitle_plan:
            if item.output_subtitle_index is None:
                continue
            if item.action == SubtitleAction.COPY:
                args.extend([f"-c:s:{item.output_subtitle_index}", "copy"])
            elif item.action == SubtitleAction.CONVERT_SRT:
                args.extend([f"-c:s:{item.output_subtitle_index}", "srt"])

        # 10. Clean disposition handling (avoid duplicate default audio flags in MKV).
        if config.is_default:
            for idx, orig_audio in enumerate(primary_file.audio_tracks):
                if orig_audio.is_default:
                    args.extend([f"-disposition:a:{idx}", "-default"])
            args.extend([f"-disposition:a:{new_audio_output_index}", "default"])
        else:
            args.extend([f"-disposition:a:{new_audio_output_index}", "0"])

        # 11. Explicit metadata for the newly appended secondary audio track.
        args.extend(
            [
                f"-metadata:s:a:{new_audio_output_index}",
                f"language={normalized_lang}",
                f"-metadata:s:a:{new_audio_output_index}",
                f"title={normalized_title}",
            ]
        )

        logger.debug(
            "Built track plan: primary_v=%d, orig_a=%d, new_a=1:%d->a:%d, subs_mapped=%d, att=%d",
            primary_video.stream_index,
            len(original_audio_indices),
            selected_track.stream_index,
            new_audio_output_index,
            next_sub_output_idx,
            len(included_attachments),
        )

        return TrackPlan(
            primary_video_stream_index=primary_video.stream_index,
            included_attached_pic_indices=tuple(included_attached_pics),
            original_audio_stream_indices=tuple(original_audio_indices),
            selected_secondary_track=selected_track,
            new_audio_output_index=new_audio_output_index,
            subtitle_plan=tuple(subtitle_plan),
            included_attachment_indices=tuple(included_attachments),
            excluded_other_stream_indices=excluded_others,
            warnings=tuple(warnings),
            ffmpeg_mapping_args=tuple(args),
        )
