"""Temporal alignment diagnostics and manual offset translation for FFmpeg."""

from __future__ import annotations

from models.media_file import MediaFile
from models.media_track import MediaTrack
from models.remux_job import SyncAssessment, SyncIssueType, SyncSeverity
from utils.file_utils import RemuxBaseError
from utils.logger import get_logger

logger = get_logger("sync_checker")

ALIGNED_TOLERANCE_SEC = 0.5
CONSTANT_OFFSET_CONFIRM_SEC = 2.0
CONSTANT_OFFSET_MAX_SEC = 15.0
DURATION_MISMATCH_MAX_SEC = 90.0
EDITION_RELATIVE_THRESHOLD = 0.02
FPS_MISMATCH_MIN_DIFF = 0.015
PAL_RATIO_MIN_DURATION_SEC = 30.0
PAL_RATIO_TOLERANCE = 0.0025
PAL_SPEEDUP_RATIOS = (
    (24000.0 / 1001.0) / 25.0,
    24.0 / 25.0,
    25.0 / (24000.0 / 1001.0),
    25.0 / 24.0,
)
MAX_ABS_OFFSET_MS = 3_600_000


class SyncValidationError(RemuxBaseError):
    """Raised when sync offset parameters are invalid or execution is blocked."""


def _validate_offset_ms(sync_offset_ms: int) -> int:
    if isinstance(sync_offset_ms, bool) or not isinstance(sync_offset_ms, int):
        raise SyncValidationError(
            f"Sync offset must be an integer in milliseconds, got: {sync_offset_ms!r}."
        )
    if abs(sync_offset_ms) > MAX_ABS_OFFSET_MS:
        raise SyncValidationError(
            f"Sync offset magnitude exceeds allowed limit (±{MAX_ABS_OFFSET_MS} ms): "
            f"{sync_offset_ms} ms."
        )
    return sync_offset_ms


def _is_telecine_pulldown_pair(fps_a: float, fps_b: float) -> bool:
    low, high = (fps_a, fps_b) if fps_a <= fps_b else (fps_b, fps_a)
    return 23.9 <= low <= 24.01 and 29.9 <= high <= 30.05


def _is_pal_speedup_ratio(ratio: float) -> bool:
    return any(abs(ratio - target) <= PAL_RATIO_TOLERANCE for target in PAL_SPEEDUP_RATIOS)


def _format_signed_seconds(seconds: float) -> str:
    sign = "+" if seconds >= 0 else "-"
    return f"{sign}{abs(seconds):.2f} s"


class SyncChecker:
    """Compare primary and secondary timelines before remuxing."""

    def evaluate(
        self,
        primary_file: MediaFile,
        secondary_file: MediaFile,
        selected_track: MediaTrack,
        sync_offset_ms: int = 0,
    ) -> SyncAssessment:
        """Assess duration, FPS, speed drift, and manual offset safety."""
        offset_ms = _validate_offset_ms(sync_offset_ms)

        primary_video = primary_file.primary_video
        if primary_video is None:
            return SyncAssessment(
                issue_type=SyncIssueType.UNKNOWN,
                severity=SyncSeverity.BLOCKED,
                primary_duration_sec=primary_file.duration_seconds,
                secondary_duration_sec=secondary_file.duration_seconds,
                primary_track_duration_sec=None,
                secondary_track_duration_sec=selected_track.duration_seconds,
                container_delta_sec=None,
                stream_delta_sec=None,
                effective_delta_sec=None,
                duration_ratio=None,
                primary_fps=None,
                secondary_fps=(
                    secondary_file.primary_video.fps_float
                    if secondary_file.primary_video is not None
                    else None
                ),
                fps_mismatch=False,
                sync_offset_ms=offset_ms,
                requires_confirmation=False,
                can_proceed=False,
                summary="Primary file does not contain a video track.",
                warnings=("Cannot evaluate synchronization without a primary video stream.",),
                recommendations=("Select a primary file containing a valid video track.",),
            )

        primary_container_dur = primary_file.duration_seconds
        secondary_container_dur = secondary_file.duration_seconds
        primary_track_dur = primary_video.duration_seconds
        secondary_track_dur = selected_track.duration_seconds

        base_primary = (
            primary_track_dur if primary_track_dur is not None else primary_container_dur
        )
        base_secondary = (
            secondary_track_dur if secondary_track_dur is not None else secondary_container_dur
        )

        container_delta = (
            secondary_container_dur - primary_container_dur
            if primary_container_dur is not None and secondary_container_dur is not None
            else None
        )
        stream_delta = (
            secondary_track_dur - primary_track_dur
            if primary_track_dur is not None and secondary_track_dur is not None
            else None
        )
        effective_delta = (
            base_secondary - base_primary
            if base_primary is not None and base_secondary is not None
            else None
        )
        duration_ratio = (
            base_secondary / base_primary
            if base_primary is not None and base_secondary is not None and base_primary > 0
            else None
        )

        primary_fps = primary_video.fps_float
        secondary_fps = (
            secondary_file.primary_video.fps_float
            if secondary_file.primary_video is not None
            else None
        )
        fps_mismatch = (
            primary_fps is not None
            and secondary_fps is not None
            and abs(primary_fps - secondary_fps) >= FPS_MISMATCH_MIN_DIFF
        )

        warnings: list[str] = []
        recommendations: list[str] = []

        if offset_ms < 0:
            recommendations.append(
                "Negative offset trims the start of the secondary audio via '-ss' so primary "
                "video PTS stays at 0.000. Under stream copy (-c copy), trimming aligns to "
                "codec packet boundaries (typically ~21-32 ms)."
            )

        # Hard block when negative offset would trim away the entire secondary audio track.
        if offset_ms < 0 and base_secondary is not None:
            trim_seconds = abs(offset_ms) / 1000.0
            if trim_seconds >= base_secondary:
                return SyncAssessment(
                    issue_type=SyncIssueType.UNKNOWN,
                    severity=SyncSeverity.BLOCKED,
                    primary_duration_sec=primary_container_dur,
                    secondary_duration_sec=secondary_container_dur,
                    primary_track_duration_sec=primary_track_dur,
                    secondary_track_duration_sec=secondary_track_dur,
                    container_delta_sec=container_delta,
                    stream_delta_sec=stream_delta,
                    effective_delta_sec=effective_delta,
                    duration_ratio=duration_ratio,
                    primary_fps=primary_fps,
                    secondary_fps=secondary_fps,
                    fps_mismatch=fps_mismatch,
                    sync_offset_ms=offset_ms,
                    requires_confirmation=False,
                    can_proceed=False,
                    summary=(
                        f"Negative offset ({offset_ms} ms) exceeds secondary audio duration "
                        f"({base_secondary:.2f} s)."
                    ),
                    warnings=(
                        "Applying this negative offset would discard the entire secondary "
                        "audio track.",
                    ),
                    recommendations=("Reduce the negative offset magnitude or verify the value.",),
                )

        # 1. Missing duration metadata prevents reliable temporal comparison.
        if effective_delta is None or base_primary is None:
            warnings.append(
                "Duration metadata is missing for one or both sources; automatic temporal "
                "comparison is incomplete."
            )
            recommendations.append(
                "Play both files side by side and verify synchronization after remuxing."
            )
            if fps_mismatch:
                warnings.append(
                    f"Frame rate mismatch detected: primary={primary_fps:.3f} fps vs "
                    f"secondary={secondary_fps:.3f} fps."
                )
            return SyncAssessment(
                issue_type=SyncIssueType.UNKNOWN,
                severity=SyncSeverity.WARNING,
                primary_duration_sec=primary_container_dur,
                secondary_duration_sec=secondary_container_dur,
                primary_track_duration_sec=primary_track_dur,
                secondary_track_duration_sec=secondary_track_dur,
                container_delta_sec=container_delta,
                stream_delta_sec=stream_delta,
                effective_delta_sec=effective_delta,
                duration_ratio=duration_ratio,
                primary_fps=primary_fps,
                secondary_fps=secondary_fps,
                fps_mismatch=fps_mismatch,
                sync_offset_ms=offset_ms,
                requires_confirmation=True,
                can_proceed=True,
                summary="Incomplete duration metadata; manual confirmation required.",
                warnings=tuple(warnings),
                recommendations=tuple(recommendations),
            )

        abs_delta = abs(effective_delta)
        is_telecine_aligned = (
            fps_mismatch
            and primary_fps is not None
            and secondary_fps is not None
            and _is_telecine_pulldown_pair(primary_fps, secondary_fps)
            and abs_delta <= ALIGNED_TOLERANCE_SEC
        )
        is_pal_ratio = (
            base_primary >= PAL_RATIO_MIN_DURATION_SEC
            and duration_ratio is not None
            and _is_pal_speedup_ratio(duration_ratio)
        )

        # 2. Speed difference / progressive drift (FPS mismatch or PAL/NTSC ratio).
        if (fps_mismatch and not is_telecine_aligned) or is_pal_ratio:
            if fps_mismatch and primary_fps is not None and secondary_fps is not None:
                warnings.append(
                    f"Frame rate mismatch detected ({primary_fps:.3f} fps vs "
                    f"{secondary_fps:.3f} fps, delta {_format_signed_seconds(effective_delta)})."
                )
            if is_pal_ratio and duration_ratio is not None:
                warnings.append(
                    f"Duration ratio ({duration_ratio:.4f}) matches a PAL/NTSC speed "
                    "conversion (for example, 23.976 fps vs 25.000 fps)."
                )
            warnings.append(
                "A constant millisecond offset (-itsoffset/-ss) cannot fix progressive speed "
                "drift under stream copy (-c copy); audio will drift out of sync over time."
            )
            recommendations.append(
                "Use an audio source matching the primary frame rate, or conform audio tempo "
                "externally before remuxing."
            )
            severity = SyncSeverity.CONFIRM_REQUIRED
            requires_confirmation = True
            issue_type = SyncIssueType.SPEED_DIFFERENCE
            summary = (
                f"Possible speed/FPS difference detected "
                f"(delta {_format_signed_seconds(effective_delta)})."
            )

        # 3. Edition/cut difference (large delta or >2% on long content).
        elif abs_delta > DURATION_MISMATCH_MAX_SEC or (
            base_primary >= 60.0 and (abs_delta / base_primary) > EDITION_RELATIVE_THRESHOLD
        ):
            warnings.append(
                f"Large duration difference detected ({_format_signed_seconds(effective_delta)}). "
                "Sources likely correspond to different cuts or editions "
                "(for example, Theatrical vs Extended/Director's Cut)."
            )
            warnings.append(
                "A single constant offset cannot keep audio synchronized across added, "
                "removed, or reordered scenes."
            )
            recommendations.append(
                "Verify both releases are the exact same cut before proceeding."
            )
            issue_type = SyncIssueType.EDITION_DIFFERENCE
            severity = SyncSeverity.CONFIRM_REQUIRED
            requires_confirmation = True
            summary = (
                f"Likely different editions/cuts "
                f"(delta {_format_signed_seconds(effective_delta)})."
            )

        # 4. Moderate duration mismatch (15-90 s, credits/intros).
        elif abs_delta > CONSTANT_OFFSET_MAX_SEC:
            warnings.append(
                f"Moderate duration difference detected ({_format_signed_seconds(effective_delta)}). "
                "This may indicate trimmed credits, different studio logos, or broadcast edits."
            )
            recommendations.append(
                "Check alignment at the beginning, middle, and end of playback before keeping "
                "the final file."
            )
            issue_type = SyncIssueType.DURATION_MISMATCH
            severity = SyncSeverity.CONFIRM_REQUIRED
            requires_confirmation = True
            summary = (
                f"Duration mismatch detected "
                f"(delta {_format_signed_seconds(effective_delta)})."
            )

        # 5. Small/intro constant offset (>0.5 s up to 15 s).
        elif abs_delta > ALIGNED_TOLERANCE_SEC:
            issue_type = SyncIssueType.CONSTANT_OFFSET
            if abs_delta > CONSTANT_OFFSET_CONFIRM_SEC:
                severity = SyncSeverity.CONFIRM_REQUIRED
                requires_confirmation = True
                warnings.append(
                    f"Duration differs by {_format_signed_seconds(effective_delta)} "
                    "(possible studio logo or intro offset)."
                )
            else:
                severity = SyncSeverity.INFO
                requires_confirmation = False
            recommendations.append(
                "Compare dialogue timing at the start of both files and enter a manual "
                "offset in milliseconds if needed."
            )
            summary = (
                f"Possible constant offset ({_format_signed_seconds(effective_delta)})."
            )

        # 6. Aligned within tolerance.
        else:
            issue_type = SyncIssueType.NONE
            if is_telecine_aligned and primary_fps is not None and secondary_fps is not None:
                severity = SyncSeverity.WARNING
                warnings.append(
                    f"Frame rates differ ({primary_fps:.3f} fps vs {secondary_fps:.3f} fps) "
                    "but durations match closely (possible telecine/pulldown difference). "
                    "Verify sync during playback."
                )
                summary = (
                    f"Durations aligned ({_format_signed_seconds(effective_delta)}) "
                    "with telecine FPS note."
                )
            else:
                severity = SyncSeverity.OK
                summary = f"Sources aligned (delta {_format_signed_seconds(effective_delta)})."
            requires_confirmation = False

        logger.debug(
            "Sync assessment: type=%s, severity=%s, delta=%s, fps_mismatch=%s, offset_ms=%d",
            issue_type.value,
            severity.value,
            f"{effective_delta:.3f}s",
            fps_mismatch,
            offset_ms,
        )

        return SyncAssessment(
            issue_type=issue_type,
            severity=severity,
            primary_duration_sec=primary_container_dur,
            secondary_duration_sec=secondary_container_dur,
            primary_track_duration_sec=primary_track_dur,
            secondary_track_duration_sec=secondary_track_dur,
            container_delta_sec=container_delta,
            stream_delta_sec=stream_delta,
            effective_delta_sec=effective_delta,
            duration_ratio=duration_ratio,
            primary_fps=primary_fps,
            secondary_fps=secondary_fps,
            fps_mismatch=fps_mismatch,
            sync_offset_ms=offset_ms,
            requires_confirmation=requires_confirmation,
            can_proceed=True,
            summary=summary,
            warnings=tuple(warnings),
            recommendations=tuple(recommendations),
        )

    @staticmethod
    def build_secondary_input_offset_args(sync_offset_ms: int) -> tuple[str, ...]:
        """Translate a manual millisecond offset into pre-input FFmpeg flags for File B.

        Positive values delay secondary audio using ``-itsoffset``.
        Negative values trim the start of secondary audio using ``-ss`` so the primary
        1080p video keeps ``PTS = 0.000`` without initial freeze frames.
        """
        offset_ms = _validate_offset_ms(sync_offset_ms)
        if offset_ms == 0:
            return ()
        seconds_str = f"{abs(offset_ms) / 1000.0:.3f}"
        if offset_ms > 0:
            return ("-itsoffset", seconds_str)
        return ("-ss", seconds_str)

    @staticmethod
    def ensure_can_proceed(
        assessment: SyncAssessment, *, warnings_confirmed: bool
    ) -> None:
        """Enforce confirmation and hard-block rules before starting FFmpeg."""
        if not assessment.can_proceed:
            raise SyncValidationError(f"Remux blocked: {assessment.summary}")
        if assessment.requires_confirmation and not warnings_confirmed:
            raise SyncValidationError(
                f"User confirmation required before remuxing: {assessment.summary}"
            )
