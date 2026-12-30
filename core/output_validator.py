"""Post-remux FFprobe verification ensuring structural and metadata integrity."""

from __future__ import annotations

from pathlib import Path

from core.media_analyzer import MediaAnalyzer
from models.media_file import MediaFile
from models.remux_job import (
    RemuxJob,
    SubtitleAction,
    ValidationCheck,
    ValidationReport,
    ValidationSeverity,
)
from utils.file_utils import RemuxBaseError
from utils.logger import get_logger

logger = get_logger("output_validator")


def _normalize_subtitle_codec(codec_name: str) -> str:
    lower = codec_name.strip().lower()
    if lower == "srt":
        return "subrip"
    return lower


def _compute_expected_duration(job: RemuxJob) -> float | None:
    primary_dur = job.primary_file.duration_seconds
    secondary_dur: float | None = None
    if job.track_plan is not None:
        secondary_dur = (
            job.track_plan.selected_secondary_track.duration_seconds
            or job.secondary_file.duration_seconds
        )
    else:
        secondary_dur = job.secondary_file.duration_seconds

    adjusted_secondary: float | None = None
    if secondary_dur is not None:
        offset_sec = job.track_config.sync_offset_ms / 1000.0
        adjusted_secondary = max(0.0, secondary_dur + offset_sec)

    if primary_dur is not None and adjusted_secondary is not None:
        return max(primary_dur, adjusted_secondary)
    return primary_dur if primary_dur is not None else adjusted_secondary


class OutputValidator:
    """Validate a temporary remuxed MKV against its source files using FFprobe."""

    def __init__(
        self,
        media_analyzer: MediaAnalyzer | None = None,
        duration_tolerance_sec: float = 2.0,
    ) -> None:
        if duration_tolerance_sec <= 0:
            raise ValueError("duration_tolerance_sec must be positive.")
        self._analyzer = media_analyzer or MediaAnalyzer()
        self._duration_tolerance_sec = duration_tolerance_sec

    def __call__(self, job: RemuxJob, candidate_path: Path) -> ValidationReport:
        """Allow using ``OutputValidator`` directly as a ``RemuxEngine`` callback."""
        return self.validate(job, candidate_path)

    def validate(self, job: RemuxJob, candidate_path: str | Path) -> ValidationReport:
        """Run all 8 post-remux integrity checks on ``candidate_path``."""
        path = Path(candidate_path)
        checks: list[ValidationCheck] = []

        # 1. File exists and is non-empty.
        if not path.exists() or not path.is_file():
            checks.append(
                ValidationCheck(
                    name="file_exists",
                    passed=False,
                    expected="existing non-empty file",
                    actual="missing",
                    message=f"Output file does not exist: {path}",
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=None,
                summary_message="Validation failed: output file is missing.",
            )

        try:
            size_bytes = path.stat().st_size
        except OSError as exc:
            checks.append(
                ValidationCheck(
                    name="file_exists",
                    passed=False,
                    expected="readable non-empty file",
                    actual="unreadable",
                    message=f"Could not stat output file '{path}': {exc}",
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=None,
                summary_message="Validation failed: output file could not be accessed.",
            )

        if size_bytes <= 0:
            checks.append(
                ValidationCheck(
                    name="file_exists",
                    passed=False,
                    expected="size > 0 bytes",
                    actual="0 bytes",
                    message=f"Output file is empty (0 bytes): {path}",
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=None,
                summary_message="Validation failed: output file is empty (0 bytes).",
            )

        checks.append(
            ValidationCheck(
                name="file_exists",
                passed=True,
                expected="size > 0 bytes",
                actual=f"{size_bytes} bytes",
            )
        )

        # Re-analyze output via FFprobe.
        try:
            output_media = self._analyzer.analyze(path)
        except RemuxBaseError as exc:
            checks.append(
                ValidationCheck(
                    name="ffprobe_readable",
                    passed=False,
                    expected="valid multimedia container",
                    actual="unreadable/invalid",
                    message=str(exc),
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=path,
                summary_message=f"Validation failed: FFprobe could not read output ({exc}).",
            )

        # 2. Container is Matroska (MKV).
        is_mkv = "matroska" in output_media.format_name.lower()
        checks.append(
            ValidationCheck(
                name="container_mkv",
                passed=is_mkv,
                expected="matroska",
                actual=output_media.format_name or "unknown",
                message="" if is_mkv else f"Expected Matroska container, got '{output_media.format_name}'.",
            )
        )

        # 3. Primary video resolution, codec, and FPS integrity.
        checks.append(self._check_video_integrity(job.primary_file, output_media))

        # 4. Original audio tracks preserved in order.
        checks.append(self._check_original_audio_tracks(job.primary_file, output_media))

        # 5. New secondary audio track present with expected technical properties.
        checks.append(self._check_new_audio_track(job, output_media))

        # 6. New audio metadata (language, title, default disposition uniqueness).
        checks.append(self._check_new_audio_metadata(job, output_media))

        # 7. Compatible subtitles preserved.
        checks.append(self._check_subtitles(job, output_media))

        # 8. Container duration coherence.
        checks.append(self._check_duration_coherence(job, output_media))

        critical_failures = [
            check
            for check in checks
            if not check.passed and check.severity == ValidationSeverity.CRITICAL
        ]
        is_valid = len(critical_failures) == 0

        if is_valid:
            summary = f"Validation passed ({len(checks)}/{len(checks)} checks OK)."
            preserved = None
            logger.info("Output validation PASSED for '%s'.", path)
        else:
            failed_names = ", ".join(check.name for check in critical_failures)
            summary = (
                f"Validation failed ({len(critical_failures)} critical issue(s)): "
                f"{failed_names}."
            )
            preserved = path
            logger.error("Output validation FAILED for '%s': %s", path, summary)

        return ValidationReport(
            is_valid=is_valid,
            checks=tuple(checks),
            inspected_path=path,
            analyzed_output=output_media,
            preserved_temp_path=preserved,
            summary_message=summary,
        )

    def _check_video_integrity(
        self, primary_file: MediaFile, output_media: MediaFile
    ) -> ValidationCheck:
        src_video = primary_file.primary_video
        out_video = output_media.primary_video
        if src_video is None:
            return ValidationCheck(
                name="video_integrity",
                passed=False,
                expected="primary source video track",
                actual="missing in source",
                message="Source media lacked a primary video track.",
            )
        if out_video is None:
            return ValidationCheck(
                name="video_integrity",
                passed=False,
                expected=f"{src_video.codec_name} {src_video.resolution_label}",
                actual="missing",
                message="Output file does not contain a video track.",
            )

        mismatches: list[str] = []
        if out_video.codec_name.lower() != src_video.codec_name.lower():
            mismatches.append(
                f"codec {out_video.codec_name} != {src_video.codec_name}"
            )
        if out_video.width != src_video.width or out_video.height != src_video.height:
            mismatches.append(
                f"resolution {out_video.resolution_label} != {src_video.resolution_label}"
            )
        if (
            src_video.fps_float is not None
            and out_video.fps_float is not None
            and abs(out_video.fps_float - src_video.fps_float) > 0.1
        ):
            mismatches.append(
                f"fps {out_video.fps_float:.3f} != {src_video.fps_float:.3f}"
            )

        expected = (
            f"{src_video.codec_name} {src_video.resolution_label or 'unknown'}"
            + (f" @ {src_video.fps_float:.3f} fps" if src_video.fps_float else "")
        )
        actual = (
            f"{out_video.codec_name} {out_video.resolution_label or 'unknown'}"
            + (f" @ {out_video.fps_float:.3f} fps" if out_video.fps_float else "")
        )
        return ValidationCheck(
            name="video_integrity",
            passed=len(mismatches) == 0,
            expected=expected,
            actual=actual,
            message="; ".join(mismatches),
        )

    def _check_original_audio_tracks(
        self, primary_file: MediaFile, output_media: MediaFile
    ) -> ValidationCheck:
        expected_orig_count = len(primary_file.audio_tracks)
        expected_total_count = expected_orig_count + 1
        actual_total_count = len(output_media.audio_tracks)

        if actual_total_count != expected_total_count:
            return ValidationCheck(
                name="original_audio_tracks",
                passed=False,
                expected=f"{expected_total_count} total audio tracks",
                actual=f"{actual_total_count} total audio tracks",
                message=(
                    f"Expected {expected_total_count} audio tracks "
                    f"({expected_orig_count} original + 1 added), got {actual_total_count}."
                ),
            )

        mismatches: list[str] = []
        for idx, src_audio in enumerate(primary_file.audio_tracks):
            out_audio = output_media.audio_tracks[idx]
            if out_audio.codec_name.lower() != src_audio.codec_name.lower():
                mismatches.append(
                    f"a:{idx} codec {out_audio.codec_name} != {src_audio.codec_name}"
                )
            if src_audio.channels is not None and out_audio.channels != src_audio.channels:
                mismatches.append(
                    f"a:{idx} channels {out_audio.channels} != {src_audio.channels}"
                )
            if (
                src_audio.sample_rate is not None
                and out_audio.sample_rate != src_audio.sample_rate
            ):
                mismatches.append(
                    f"a:{idx} sample_rate {out_audio.sample_rate} != {src_audio.sample_rate}"
                )
            if (
                not src_audio.is_language_unspecified
                and (out_audio.language or "").strip().lower()
                != str(src_audio.language).strip().lower()
            ):
                mismatches.append(
                    f"a:{idx} language {out_audio.language} != {src_audio.language}"
                )

        return ValidationCheck(
            name="original_audio_tracks",
            passed=len(mismatches) == 0,
            expected=f"{expected_orig_count} original audio track(s) preserved",
            actual=(
                f"{expected_orig_count} preserved"
                if not mismatches
                else f"{len(mismatches)} mismatch(es)"
            ),
            message="; ".join(mismatches),
        )

    def _check_new_audio_track(
        self, job: RemuxJob, output_media: MediaFile
    ) -> ValidationCheck:
        new_idx = len(job.primary_file.audio_tracks)
        if len(output_media.audio_tracks) <= new_idx:
            return ValidationCheck(
                name="new_audio_track",
                passed=False,
                expected=f"added audio track at index a:{new_idx}",
                actual="missing",
                message=f"Added audio track at index a:{new_idx} is missing.",
            )

        out_new = output_media.audio_tracks[new_idx]
        src_new = (
            job.track_plan.selected_secondary_track
            if job.track_plan is not None
            else None
        )
        if src_new is None:
            for candidate in job.secondary_file.audio_tracks:
                if candidate.stream_index == job.track_config.source_stream_index:
                    src_new = candidate
                    break

        if src_new is None:
            return ValidationCheck(
                name="new_audio_track",
                passed=False,
                expected="selected secondary audio track reference",
                actual="missing",
                message="Could not locate reference secondary track for comparison.",
            )

        mismatches: list[str] = []
        if out_new.codec_name.lower() != src_new.codec_name.lower():
            mismatches.append(f"codec {out_new.codec_name} != {src_new.codec_name}")
        if src_new.channels is not None and out_new.channels != src_new.channels:
            mismatches.append(f"channels {out_new.channels} != {src_new.channels}")
        if (
            src_new.sample_rate is not None
            and out_new.sample_rate != src_new.sample_rate
        ):
            mismatches.append(
                f"sample_rate {out_new.sample_rate} != {src_new.sample_rate}"
            )

        expected = (
            f"{src_new.codec_name} {src_new.channels or '?'}ch {src_new.sample_rate or '?'}Hz"
        )
        actual = (
            f"{out_new.codec_name} {out_new.channels or '?'}ch {out_new.sample_rate or '?'}Hz"
        )
        return ValidationCheck(
            name="new_audio_track",
            passed=len(mismatches) == 0,
            expected=expected,
            actual=actual,
            message="; ".join(mismatches),
        )

    def _check_new_audio_metadata(
        self, job: RemuxJob, output_media: MediaFile
    ) -> ValidationCheck:
        new_idx = len(job.primary_file.audio_tracks)
        if len(output_media.audio_tracks) <= new_idx:
            return ValidationCheck(
                name="new_audio_metadata",
                passed=False,
                expected="language/title/default metadata on added track",
                actual="missing track",
                message=f"Added audio track at index a:{new_idx} is missing.",
            )

        out_new = output_media.audio_tracks[new_idx]
        expected_lang = job.track_config.language.strip().lower()
        expected_title = job.track_config.title.strip()
        expected_default = job.track_config.is_default

        mismatches: list[str] = []
        actual_lang = (out_new.language or "").strip().lower()
        if actual_lang != expected_lang:
            mismatches.append(f"language '{actual_lang}' != '{expected_lang}'")

        actual_title = (out_new.title or "").strip()
        if actual_title != expected_title:
            mismatches.append(f"title '{actual_title}' != '{expected_title}'")

        if out_new.is_default != expected_default:
            mismatches.append(
                f"default={out_new.is_default} != {expected_default}"
            )

        if expected_default:
            other_defaults = [
                idx
                for idx, track in enumerate(output_media.audio_tracks)
                if idx != new_idx and track.is_default
            ]
            if other_defaults:
                mismatches.append(
                    f"duplicate default flag on original audio index(es) {other_defaults}"
                )

        return ValidationCheck(
            name="new_audio_metadata",
            passed=len(mismatches) == 0,
            expected=f"lang={expected_lang}, title='{expected_title}', default={expected_default}",
            actual=f"lang={actual_lang}, title='{actual_title}', default={out_new.is_default}",
            message="; ".join(mismatches),
        )

    def _check_subtitles(
        self, job: RemuxJob, output_media: MediaFile
    ) -> ValidationCheck:
        if job.track_plan is None:
            expected_codecs = [
                _normalize_subtitle_codec(sub.codec_name)
                for sub in job.primary_file.subtitle_tracks
            ]
        else:
            expected_codecs = []
            for item in job.track_plan.subtitle_plan:
                if item.action == SubtitleAction.COPY:
                    expected_codecs.append(_normalize_subtitle_codec(item.source_codec))
                elif item.action == SubtitleAction.CONVERT_SRT:
                    expected_codecs.append("subrip")

        actual_codecs = [
            _normalize_subtitle_codec(sub.codec_name)
            for sub in output_media.subtitle_tracks
        ]

        passed = actual_codecs == expected_codecs
        return ValidationCheck(
            name="subtitles",
            passed=passed,
            expected=f"{len(expected_codecs)} track(s): {expected_codecs}",
            actual=f"{len(actual_codecs)} track(s): {actual_codecs}",
            message="" if passed else "Output subtitle tracks do not match expected mapped subtitles.",
        )

    def _check_duration_coherence(
        self, job: RemuxJob, output_media: MediaFile
    ) -> ValidationCheck:
        expected_dur = _compute_expected_duration(job)
        actual_dur = output_media.duration_seconds

        if expected_dur is None:
            return ValidationCheck(
                name="duration_coherence",
                passed=True,
                expected="unknown source duration",
                actual=f"{actual_dur:.2f} s" if actual_dur is not None else "unknown",
                severity=ValidationSeverity.WARNING,
                message="Source duration metadata unavailable; skipped strict duration diff.",
            )

        if actual_dur is None:
            return ValidationCheck(
                name="duration_coherence",
                passed=False,
                expected=f"{expected_dur:.2f} s (±{self._duration_tolerance_sec:.1f} s)",
                actual="missing",
                message="Output container is missing duration metadata.",
            )

        delta = abs(actual_dur - expected_dur)
        passed = delta <= self._duration_tolerance_sec
        return ValidationCheck(
            name="duration_coherence",
            passed=passed,
            expected=f"{expected_dur:.2f} s (±{self._duration_tolerance_sec:.1f} s)",
            actual=f"{actual_dur:.2f} s (Δ{delta:.2f} s)",
            message=(
                ""
                if passed
                else f"Output duration differs from expected by {delta:.2f} s."
            ),
        )
