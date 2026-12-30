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
            "El ajuste de sincronización debe ser un número entero en milisegundos; "
            f"se recibió: {sync_offset_ms!r}."
        )
    if abs(sync_offset_ms) > MAX_ABS_OFFSET_MS:
        raise SyncValidationError(
            f"La magnitud del ajuste de sincronización supera el límite permitido "
            f"(±{MAX_ABS_OFFSET_MS} ms): {sync_offset_ms} ms."
        )
    return sync_offset_ms


def _is_telecine_pulldown_pair(fps_a: float, fps_b: float) -> bool:
    low, high = (fps_a, fps_b) if fps_a <= fps_b else (fps_b, fps_a)
    return 23.9 <= low <= 24.01 and 29.9 <= high <= 30.05


def _is_pal_speedup_ratio(ratio: float) -> bool:
    return any(abs(ratio - target) <= PAL_RATIO_TOLERANCE for target in PAL_SPEEDUP_RATIOS)


def _is_edition_delta(abs_delta_sec: float, base_primary_sec: float) -> bool:
    return abs_delta_sec > DURATION_MISMATCH_MAX_SEC or (
        base_primary_sec >= 60.0
        and (abs_delta_sec / base_primary_sec) > EDITION_RELATIVE_THRESHOLD
    )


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
                summary="El archivo principal no contiene una pista de video.",
                warnings=("No se puede evaluar la sincronización sin una pista de video principal.",),
                recommendations=("Seleccione un archivo principal que contenga una pista de video válida.",),
            )

        primary_container_dur = primary_file.duration_seconds
        secondary_container_dur = secondary_file.duration_seconds
        primary_track_dur = primary_video.duration_seconds
        secondary_track_dur = selected_track.duration_seconds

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

        base_primary = (
            primary_track_dur if primary_track_dur is not None else primary_container_dur
        )
        base_secondary = (
            secondary_track_dur if secondary_track_dur is not None else secondary_container_dur
        )

        primary_container_reconciled_gap: float | None = None
        if (
            not fps_mismatch
            and primary_track_dur is not None
            and primary_container_dur is not None
            and base_secondary is not None
            and abs(primary_container_dur - primary_track_dur) > ALIGNED_TOLERANCE_SEC
        ):
            container_vs_secondary = abs(base_secondary - primary_container_dur)
            video_vs_secondary = abs(base_secondary - primary_track_dur)
            primary_audio_durations = [
                t.duration_seconds
                for t in primary_file.audio_tracks
                if t.duration_seconds is not None
            ]
            container_matches_primary_audio = (
                not primary_audio_durations
                or any(
                    abs(aud_dur - primary_container_dur) <= CONSTANT_OFFSET_CONFIRM_SEC
                    for aud_dur in primary_audio_durations
                )
            )
            if (
                container_vs_secondary <= CONSTANT_OFFSET_CONFIRM_SEC
                and container_vs_secondary < video_vs_secondary
                and container_matches_primary_audio
            ):
                base_primary = primary_container_dur
                primary_container_reconciled_gap = primary_container_dur - primary_track_dur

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

        warnings: list[str] = []
        recommendations: list[str] = []

        if primary_container_reconciled_gap is not None:
            if primary_container_reconciled_gap > 0:
                recommendations.append(
                    f"El stream de video principal termina {abs(primary_container_reconciled_gap):.2f} s "
                    "antes que su propio contenedor/audio (habitual cuando se recortan créditos o "
                    "silencio final), pero la duración de contenedor/audio coincide con el audio secundario."
                )
            else:
                recommendations.append(
                    f"El stream de video principal difiere en {abs(primary_container_reconciled_gap):.2f} s "
                    "respecto a su propio contenedor/audio, pero la duración de contenedor/audio coincide "
                    "con el audio secundario."
                )

        if offset_ms < 0:
            recommendations.append(
                "El desplazamiento negativo recorta el inicio del audio secundario mediante '-ss' para "
                "que el PTS del video principal permanezca en 0.000. Con copia directa (-c copy), el "
                "recorte se alinea a límites de paquete del códec (normalmente ~21-32 ms)."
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
                        f"El desplazamiento negativo ({offset_ms} ms) supera la duración del "
                        f"audio secundario ({base_secondary:.2f} s)."
                    ),
                    warnings=(
                        "Aplicar este desplazamiento negativo descartaría toda la pista de "
                        "audio secundaria.",
                    ),
                    recommendations=(
                        "Reduzca la magnitud del desplazamiento negativo o verifique el valor.",
                    ),
                )

        # 1. Missing duration metadata prevents reliable temporal comparison.
        if effective_delta is None or base_primary is None:
            warnings.append(
                "Faltan metadatos de duración en una o ambas fuentes; la comparación temporal "
                "automática está incompleta."
            )
            recommendations.append(
                "Reproduzca ambos archivos en paralelo y verifique la sincronización tras el remux."
            )
            if fps_mismatch:
                warnings.append(
                    f"Diferencia de FPS detectada: principal={primary_fps:.3f} fps vs "
                    f"secundario={secondary_fps:.3f} fps."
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
                summary="Metadatos de duración incompletos; se requiere confirmación manual.",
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
        is_edition_delta = _is_edition_delta(abs_delta, base_primary)
        is_edition_beyond_fps = False
        if (
            fps_mismatch
            and not is_pal_ratio
            and is_edition_delta
            and primary_fps is not None
            and secondary_fps is not None
            and base_secondary is not None
        ):
            fps_residual_delta = min(
                abs(base_secondary - base_primary * (primary_fps / secondary_fps)),
                abs(base_secondary - base_primary * (secondary_fps / primary_fps)),
            )
            is_edition_beyond_fps = _is_edition_delta(fps_residual_delta, base_primary)

        # 2. Speed difference / progressive drift (FPS mismatch or PAL/NTSC ratio).
        if (fps_mismatch and not is_telecine_aligned and not is_edition_beyond_fps) or is_pal_ratio:
            if fps_mismatch and primary_fps is not None and secondary_fps is not None:
                warnings.append(
                    f"Diferencia de FPS detectada ({primary_fps:.3f} fps vs "
                    f"{secondary_fps:.3f} fps, diferencia {_format_signed_seconds(effective_delta)})."
                )
            if is_pal_ratio and duration_ratio is not None:
                warnings.append(
                    f"La proporción de duración ({duration_ratio:.4f}) coincide con una conversión "
                    "de velocidad PAL/NTSC (por ejemplo, 23.976 fps vs 25.000 fps)."
                )
            warnings.append(
                "Un ajuste constante en milisegundos (-itsoffset/-ss) no corrige el desfase "
                "progresivo con copia directa (-c copy); el audio se desincronizará con el tiempo."
            )
            recommendations.append(
                "Use una fuente de audio con la misma tasa de fotogramas que el video principal, "
                "o ajuste el tempo del audio externamente antes de remuxear."
            )
            severity = SyncSeverity.CONFIRM_REQUIRED
            requires_confirmation = True
            issue_type = SyncIssueType.SPEED_DIFFERENCE
            summary = (
                f"Posible diferencia de velocidad/FPS detectada "
                f"(diferencia {_format_signed_seconds(effective_delta)})."
            )

        # 3. Edition/cut difference (large delta or >2% on long content).
        elif is_edition_delta:
            warnings.append(
                f"Se detectó una diferencia de duración grande ({_format_signed_seconds(effective_delta)}). "
                "Las fuentes probablemente corresponden a diferentes cortes o ediciones "
                "(por ejemplo, Theatrical vs Extended/Director's Cut)."
            )
            if fps_mismatch and primary_fps is not None and secondary_fps is not None:
                warnings.append(
                    f"Además se detectó una diferencia de FPS ({primary_fps:.3f} fps vs "
                    f"{secondary_fps:.3f} fps), pero no explica por sí sola la diferencia total "
                    f"de duración ({_format_signed_seconds(effective_delta)})."
                )
            warnings.append(
                "Un único desplazamiento constante no mantiene el audio sincronizado si hay "
                "escenas agregadas, eliminadas o reordenadas."
            )
            recommendations.append(
                "Verifique que ambas versiones sean exactamente el mismo corte antes de continuar."
            )
            issue_type = SyncIssueType.EDITION_DIFFERENCE
            severity = SyncSeverity.CONFIRM_REQUIRED
            requires_confirmation = True
            summary = (
                f"Probables ediciones o cortes distintos "
                f"(diferencia {_format_signed_seconds(effective_delta)})."
            )

        # 4. Moderate duration mismatch (15-90 s, credits/intros).
        elif abs_delta > CONSTANT_OFFSET_MAX_SEC:
            warnings.append(
                f"Se detectó una diferencia de duración moderada ({_format_signed_seconds(effective_delta)}). "
                "Puede indicar créditos recortados, logotipos distintos o ediciones de emisión."
            )
            recommendations.append(
                "Compruebe la sincronización al inicio, en la mitad y al final antes de "
                "conservar el archivo final."
            )
            issue_type = SyncIssueType.DURATION_MISMATCH
            severity = SyncSeverity.CONFIRM_REQUIRED
            requires_confirmation = True
            summary = (
                f"Diferencia de duración detectada "
                f"(diferencia {_format_signed_seconds(effective_delta)})."
            )

        # 5. Small/intro constant offset (>0.5 s up to 15 s).
        elif abs_delta > ALIGNED_TOLERANCE_SEC:
            issue_type = SyncIssueType.CONSTANT_OFFSET
            if abs_delta > CONSTANT_OFFSET_CONFIRM_SEC:
                severity = SyncSeverity.CONFIRM_REQUIRED
                requires_confirmation = True
                warnings.append(
                    f"La duración difiere en {_format_signed_seconds(effective_delta)} "
                    "(posible diferencia de logotipo o introducción)."
                )
            else:
                severity = SyncSeverity.INFO
                requires_confirmation = False
            recommendations.append(
                "Compare el tiempo de los diálogos al inicio de ambos archivos e ingrese un "
                "ajuste manual en milisegundos si es necesario."
            )
            summary = (
                f"Posible desplazamiento constante ({_format_signed_seconds(effective_delta)})."
            )

        # 6. Aligned within tolerance.
        else:
            issue_type = SyncIssueType.NONE
            if is_telecine_aligned and primary_fps is not None and secondary_fps is not None:
                severity = SyncSeverity.WARNING
                warnings.append(
                    f"Las tasas de fotogramas difieren ({primary_fps:.3f} fps vs {secondary_fps:.3f} fps), "
                    "pero las duraciones coinciden (posible diferencia de telecine/pulldown). "
                    "Verifique la sincronización durante la reproducción."
                )
                summary = (
                    f"Duraciones alineadas ({_format_signed_seconds(effective_delta)}) "
                    "con nota de FPS telecine."
                )
            else:
                severity = SyncSeverity.OK
                summary = f"Fuentes alineadas (diferencia {_format_signed_seconds(effective_delta)})."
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
            raise SyncValidationError(f"Remux bloqueado: {assessment.summary}")
        if assessment.requires_confirmation and not warnings_confirmed:
            raise SyncValidationError(
                f"Se requiere confirmación del usuario antes de remuxear: {assessment.summary}"
            )
