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


def _resolve_new_audio_output_index(job: RemuxJob) -> int:
    if job.track_plan is not None:
        return job.track_plan.new_audio_output_index
    return 0 if job.track_config.is_default else len(job.primary_file.audio_tracks)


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
                    expected="archivo existente y no vacío",
                    actual="inexistente",
                    message=f"El archivo de salida no existe: {path}",
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=None,
                summary_message="Validación fallida: el archivo de salida no existe.",
            )

        try:
            size_bytes = path.stat().st_size
        except OSError as exc:
            checks.append(
                ValidationCheck(
                    name="file_exists",
                    passed=False,
                    expected="archivo legible y no vacío",
                    actual="ilegible",
                    message=f"No se pudo leer la información del archivo de salida '{path}': {exc}",
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=None,
                summary_message="Validación fallida: no se pudo acceder al archivo de salida.",
            )

        if size_bytes <= 0:
            checks.append(
                ValidationCheck(
                    name="file_exists",
                    passed=False,
                    expected="tamaño > 0 bytes",
                    actual="0 bytes",
                    message=f"El archivo de salida está vacío (0 bytes): {path}",
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=None,
                summary_message="Validación fallida: el archivo de salida está vacío (0 bytes).",
            )

        checks.append(
            ValidationCheck(
                name="file_exists",
                passed=True,
                expected="tamaño > 0 bytes",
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
                    expected="contenedor multimedia válido",
                    actual="ilegible/inválido",
                    message=str(exc),
                )
            )
            return ValidationReport(
                is_valid=False,
                checks=tuple(checks),
                inspected_path=path,
                analyzed_output=None,
                preserved_temp_path=path,
                summary_message=f"Validación fallida: FFprobe no pudo leer la salida ({exc}).",
            )

        # 2. Container is Matroska (MKV).
        is_mkv = "matroska" in output_media.format_name.lower()
        checks.append(
            ValidationCheck(
                name="container_mkv",
                passed=is_mkv,
                expected="matroska",
                actual=output_media.format_name or "desconocido",
                message="" if is_mkv else f"Se esperaba un contenedor Matroska y se obtuvo '{output_media.format_name}'.",
            )
        )

        # 3. Primary video resolution, codec, and FPS integrity.
        checks.append(self._check_video_integrity(job.primary_file, output_media))

        # 4. Original audio tracks preserved in order.
        checks.append(self._check_original_audio_tracks(job, output_media))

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
            summary = f"Validación correcta ({len(checks)}/{len(checks)} comprobaciones OK)."
            preserved = None
            logger.info("Output validation PASSED for '%s'.", path)
        else:
            failed_names = ", ".join(check.name for check in critical_failures)
            summary = (
                f"Validación fallida ({len(critical_failures)} problema(s) crítico(s)): "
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
                expected="pista de video principal de origen",
                actual="faltante en el origen",
                message="El archivo de origen no contiene una pista de video principal.",
            )
        if out_video is None:
            return ValidationCheck(
                name="video_integrity",
                passed=False,
                expected=f"{src_video.codec_name} {src_video.resolution_label}",
                actual="faltante",
                message="El archivo de salida no contiene una pista de video.",
            )

        mismatches: list[str] = []
        if len(output_media.video_tracks) != 1:
            mismatches.append(
                f"cantidad de pistas de video {len(output_media.video_tracks)} != 1"
            )
        if out_video.codec_name.lower() != src_video.codec_name.lower():
            mismatches.append(
                f"códec {out_video.codec_name} != {src_video.codec_name}"
            )
        if out_video.width != src_video.width or out_video.height != src_video.height:
            mismatches.append(
                f"resolución {out_video.resolution_label} != {src_video.resolution_label}"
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
            f"{src_video.codec_name} {src_video.resolution_label or 'desconocido'}"
            + (f" @ {src_video.fps_float:.3f} fps" if src_video.fps_float else "")
        )
        actual = (
            f"{out_video.codec_name} {out_video.resolution_label or 'desconocido'}"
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
        self, job: RemuxJob, output_media: MediaFile
    ) -> ValidationCheck:
        primary_file = job.primary_file
        expected_orig_count = len(primary_file.audio_tracks)
        expected_total_count = expected_orig_count + 1
        actual_total_count = len(output_media.audio_tracks)

        if actual_total_count != expected_total_count:
            return ValidationCheck(
                name="original_audio_tracks",
                passed=False,
                expected=f"{expected_total_count} pistas de audio en total",
                actual=f"{actual_total_count} pistas de audio en total",
                message=(
                    f"Se esperaban {expected_total_count} pistas de audio "
                    f"({expected_orig_count} originales + 1 agregada) y se obtuvieron {actual_total_count}."
                ),
            )

        new_idx = _resolve_new_audio_output_index(job)
        actual_original_tracks = [
            track for i, track in enumerate(output_media.audio_tracks) if i != new_idx
        ]

        mismatches: list[str] = []
        for idx, src_audio in enumerate(primary_file.audio_tracks):
            out_audio = actual_original_tracks[idx]
            if out_audio.codec_name.lower() != src_audio.codec_name.lower():
                mismatches.append(
                    f"a:{idx} códec {out_audio.codec_name} != {src_audio.codec_name}"
                )
            if src_audio.channels is not None and out_audio.channels != src_audio.channels:
                mismatches.append(
                    f"a:{idx} canales {out_audio.channels} != {src_audio.channels}"
                )
            if (
                src_audio.sample_rate is not None
                and out_audio.sample_rate != src_audio.sample_rate
            ):
                mismatches.append(
                    f"a:{idx} frecuencia {out_audio.sample_rate} != {src_audio.sample_rate}"
                )
            if (
                not src_audio.is_language_unspecified
                and (out_audio.language or "").strip().lower()
                != str(src_audio.language).strip().lower()
            ):
                mismatches.append(
                    f"a:{idx} idioma {out_audio.language} != {src_audio.language}"
                )

        return ValidationCheck(
            name="original_audio_tracks",
            passed=len(mismatches) == 0,
            expected=f"{expected_orig_count} pista(s) de audio original(es) conservada(s)",
            actual=(
                f"{expected_orig_count} conservada(s)"
                if not mismatches
                else f"{len(mismatches)} discrepancia(s)"
            ),
            message="; ".join(mismatches),
        )

    def _check_new_audio_track(
        self, job: RemuxJob, output_media: MediaFile
    ) -> ValidationCheck:
        new_idx = _resolve_new_audio_output_index(job)
        if len(output_media.audio_tracks) <= new_idx:
            return ValidationCheck(
                name="new_audio_track",
                passed=False,
                expected=f"pista de audio agregada en el índice a:{new_idx}",
                actual="faltante",
                message=f"Falta la pista de audio agregada en el índice a:{new_idx}.",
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
                expected="referencia a la pista secundaria seleccionada",
                actual="faltante",
                message="No se pudo localizar la pista secundaria de referencia para comparar.",
            )

        mismatches: list[str] = []
        if out_new.codec_name.lower() != src_new.codec_name.lower():
            mismatches.append(f"códec {out_new.codec_name} != {src_new.codec_name}")
        if src_new.channels is not None and out_new.channels != src_new.channels:
            mismatches.append(f"canales {out_new.channels} != {src_new.channels}")
        if (
            src_new.sample_rate is not None
            and out_new.sample_rate != src_new.sample_rate
        ):
            mismatches.append(
                f"frecuencia {out_new.sample_rate} != {src_new.sample_rate}"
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
        new_idx = _resolve_new_audio_output_index(job)
        if len(output_media.audio_tracks) <= new_idx:
            return ValidationCheck(
                name="new_audio_metadata",
                passed=False,
                expected="metadatos de idioma/título/predeterminada en la pista agregada",
                actual="pista faltante",
                message=f"Falta la pista de audio agregada en el índice a:{new_idx}.",
            )

        out_new = output_media.audio_tracks[new_idx]
        expected_lang = job.track_config.language.strip().lower()
        expected_title = job.track_config.title.strip()
        expected_default = job.track_config.is_default

        mismatches: list[str] = []
        actual_lang = (out_new.language or "").strip().lower()
        if actual_lang != expected_lang:
            mismatches.append(f"idioma '{actual_lang}' != '{expected_lang}'")

        actual_title = (out_new.title or "").strip()
        if actual_title != expected_title:
            mismatches.append(f"título '{actual_title}' != '{expected_title}'")

        if out_new.is_default != expected_default:
            mismatches.append(
                f"predeterminada={out_new.is_default} != {expected_default}"
            )

        if expected_default:
            other_defaults = [
                idx
                for idx, track in enumerate(output_media.audio_tracks)
                if idx != new_idx and track.is_default
            ]
            if other_defaults:
                mismatches.append(
                    f"marca de pista predeterminada duplicada en índice(s) original(es) {other_defaults}"
                )

        return ValidationCheck(
            name="new_audio_metadata",
            passed=len(mismatches) == 0,
            expected=f"idioma={expected_lang}, título='{expected_title}', predeterminada={expected_default}",
            actual=f"idioma={actual_lang}, título='{actual_title}', predeterminada={out_new.is_default}",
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
            expected=f"{len(expected_codecs)} pista(s): {expected_codecs}",
            actual=f"{len(actual_codecs)} pista(s): {actual_codecs}",
            message="" if passed else "Las pistas de subtítulos de salida no coinciden con las esperadas.",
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
                expected="duración de origen desconocida",
                actual=f"{actual_dur:.2f} s" if actual_dur is not None else "desconocida",
                severity=ValidationSeverity.WARNING,
                message="No hay metadatos de duración de origen; se omitió la comparación estricta.",
            )

        if actual_dur is None:
            return ValidationCheck(
                name="duration_coherence",
                passed=False,
                expected=f"{expected_dur:.2f} s (±{self._duration_tolerance_sec:.1f} s)",
                actual="faltante",
                message="Al contenedor de salida le faltan metadatos de duración.",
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
                else f"La duración de salida difiere de la esperada en {delta:.2f} s."
            ),
        )
