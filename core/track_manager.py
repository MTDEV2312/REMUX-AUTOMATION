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
                f"El archivo secundario no contiene pistas de audio: {secondary_file.path}"
            )

        if config.source_stream_index is None:
            raise TrackSelectionError(
                "Debe seleccionar manualmente una pista de audio secundaria antes de remuxear."
            )

        selected_track: MediaTrack | None = None
        for track in secondary_file.audio_tracks:
            if track.stream_index == config.source_stream_index:
                selected_track = track
                break

        if selected_track is None:
            raise TrackSelectionError(
                f"El índice de stream {config.source_stream_index} no corresponde a una pista "
                f"de audio válida en el archivo secundario: {secondary_file.path}"
            )

        codec_lower = selected_track.codec_name.strip().lower()
        if codec_lower in UNSUPPORTED_MKV_AUDIO_CODECS:
            raise IncompatibleTrackError(
                f"La pista de audio seleccionada (stream {selected_track.stream_index}) usa "
                f"un códec desconocido o no compatible con MKV: '{selected_track.codec_name}'."
            )

        normalized_lang = config.language.strip().lower() if isinstance(config.language, str) else ""
        if not _ISO_639_2_PATTERN.match(normalized_lang):
            raise TrackSelectionError(
                "El código de idioma debe ser ISO 639-2 de 3 letras (por ejemplo, 'spa'); "
                f"se recibió: '{config.language}'."
            )

        normalized_title = config.title.strip() if isinstance(config.title, str) else ""
        if not normalized_title:
            raise TrackSelectionError("El título de la pista de destino no puede estar vacío.")

        return selected_track

    def classify_subtitle(self, track: MediaTrack) -> tuple[SubtitleAction, str]:
        """Determine how a subtitle stream should be handled for Matroska output."""
        codec_lower = track.codec_name.strip().lower()
        if codec_lower in MKV_COPY_SUBTITLE_CODECS:
            return SubtitleAction.COPY, ""
        if codec_lower in MKV_CONVERT_TO_SRT_SUBTITLE_CODECS:
            return (
                SubtitleAction.CONVERT_SRT,
                f"La pista de subtítulos {track.stream_index} ({codec_lower}) no puede copiarse "
                "directamente a MKV y se convertirá a texto SRT sin recodificar video ni audio.",
            )
        return (
            SubtitleAction.SKIP,
            f"La pista de subtítulos {track.stream_index} ({codec_lower}) no es compatible "
            "con MKV y será excluida.",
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
                f"El archivo principal no contiene una pista de video: {primary_file.path}"
            )

        selected_track = self.validate_manual_selection(secondary_file, config)
        normalized_lang = config.language.strip().lower()
        normalized_title = config.title.strip()

        warnings: list[str] = []
        args: list[str] = []

        if len(primary_file.video_tracks) > 1:
            warnings.append(
                f"El archivo principal contiene {len(primary_file.video_tracks)} pistas de video; "
                f"solo se mapeará el stream principal {primary_video.stream_index}."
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
                    f"La resolución del archivo secundario ({secondary_video.resolution_label}) es "
                    f"superior a la del archivo principal ({primary_video.resolution_label}). "
                    "Verifique que los archivos no estén invertidos."
                )

        # 1. Primary video stream.
        args.extend(["-map", f"0:{primary_video.stream_index}"])

        # 2. Omit attached_pic cover art streams in MKV: FFmpeg's matroska muxer
        # writes mapped cover art as a second video track (V_MJPEG), which breaks
        # playback in Windows Media Player / Movies & TV. Real file attachments
        # (fonts, etc.) are still preserved in step 6 below.
        included_attached_pics: list[int] = []
        if primary_file.attached_pics:
            warnings.append(
                "Se omitió la portada incrustada (cover art) del archivo principal para evitar "
                "que FFmpeg la convierta en una pista de video adicional incompatible en MKV."
            )

        # 3 & 4. Map audio tracks so the default track is always a:0 (some players
        # ignore MKV FlagDefault and always play the first audio stream).
        original_audio_indices = [audio.stream_index for audio in primary_file.audio_tracks]
        if config.is_default:
            args.extend(["-map", f"1:{selected_track.stream_index}"])
            new_audio_output_index = 0
            for audio in primary_file.audio_tracks:
                args.extend(["-map", f"0:{audio.stream_index}"])
        else:
            for audio in primary_file.audio_tracks:
                args.extend(["-map", f"0:{audio.stream_index}"])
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
                f"Se excluyeron streams de datos o no audiovisuales del archivo principal: {indices_text}."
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

        # 10. Clean disposition handling (primary video default; single default audio).
        args.extend(["-disposition:v:0", "default"])
        if config.is_default:
            args.extend(["-disposition:a:0", "default"])
            for idx, orig_audio in enumerate(primary_file.audio_tracks):
                if orig_audio.is_default:
                    args.extend([f"-disposition:a:{idx + 1}", "-default"])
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
