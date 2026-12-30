"""High-level remux orchestration with temp files, atomic promotion, and cancellation."""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from core.ffmpeg_manager import FFmpegCancelledError, FFmpegExecutionError, FFmpegManager
from core.media_analyzer import MediaAnalyzer
from core.output_validator import OutputValidator
from core.sync_checker import SyncChecker
from core.track_manager import TrackManager
from models.media_file import MediaFile
from models.remux_job import (
    JobStatus,
    NewTrackConfig,
    RemuxJob,
    RemuxProgress,
    RemuxResult,
    ValidationReport,
)
from utils.file_utils import (
    OutputFileExistsError,
    RemuxBaseError,
    build_temp_output_path,
    check_disk_space,
    safe_delete_file,
    validate_distinct_inputs,
    validate_input_file,
    validate_output_path,
)
from utils.logger import get_logger

logger = get_logger("remux_engine")


class RemuxEngineError(RemuxBaseError):
    """Raised when a remux job cannot be started or fails engine invariants."""


class RemuxEngine:
    """Prepare and execute lossless MKV remux jobs using sibling temporary files."""

    def __init__(
        self,
        *,
        ffmpeg_manager: FFmpegManager | None = None,
        track_manager: TrackManager | None = None,
        sync_checker: SyncChecker | None = None,
        media_analyzer: MediaAnalyzer | None = None,
        output_validator: Callable[[RemuxJob, Path], ValidationReport] | None = None,
    ) -> None:
        self._ffmpeg = ffmpeg_manager or FFmpegManager()
        self._track_manager = track_manager or TrackManager()
        self._sync_checker = sync_checker or SyncChecker()
        self._output_validator = (
            output_validator
            if output_validator is not None
            else OutputValidator(media_analyzer)
        )
        self._execution_lock = threading.Lock()

    def prepare_job(
        self,
        *,
        primary_file: MediaFile,
        secondary_file: MediaFile,
        track_config: NewTrackConfig,
        output_path: str | Path,
        overwrite: bool = False,
        warnings_confirmed: bool = False,
        job_id: str | None = None,
    ) -> RemuxJob:
        """Validate inputs, build FFmpeg mapping/offset args, and return a ready ``RemuxJob``."""
        validated_primary = validate_input_file(primary_file.path)
        validated_secondary = validate_input_file(secondary_file.path)
        validate_distinct_inputs(validated_primary, validated_secondary)

        validated_output = validate_output_path(
            output_path,
            source_paths=(validated_primary, validated_secondary),
            allow_overwrite=overwrite,
        )

        track_plan = self._track_manager.build_track_plan(
            primary_file, secondary_file, track_config
        )
        sync_assessment = self._sync_checker.evaluate(
            primary_file,
            secondary_file,
            track_plan.selected_secondary_track,
            sync_offset_ms=track_config.sync_offset_ms,
        )
        SyncChecker.ensure_can_proceed(
            sync_assessment, warnings_confirmed=warnings_confirmed
        )

        secondary_estimated = (
            int(secondary_file.size_bytes * 0.25)
            if secondary_file.has_video
            else secondary_file.size_bytes
        )
        estimated_required_bytes = primary_file.size_bytes + max(secondary_estimated, 1024)
        check_disk_space(validated_output.parent, estimated_required_bytes)

        ffmpeg_path = self._ffmpeg.resolve_ffmpeg_path()
        resolved_job_id = job_id or uuid.uuid4().hex[:8]
        temp_path = build_temp_output_path(validated_output, job_id=resolved_job_id)

        offset_args = SyncChecker.build_secondary_input_offset_args(
            track_config.sync_offset_ms
        )

        # '-y' targets only the unique sibling temp path; overwrite protection for
        # output_path is enforced strictly in Python before running and before promotion.
        command = [
            str(ffmpeg_path),
            "-hide_banner",
            "-y",
            "-progress",
            "pipe:1",
            "-nostats",
            "-loglevel",
            "error",
            "-i",
            str(validated_primary),
            *offset_args,
            "-i",
            str(validated_secondary),
            *track_plan.ffmpeg_mapping_args,
            "-default_mode",
            "passthrough",
            "-f",
            "matroska",
            str(temp_path),
        ]

        return RemuxJob(
            job_id=resolved_job_id,
            primary_file=primary_file,
            secondary_file=secondary_file,
            track_config=track_config,
            output_path=validated_output,
            temp_path=temp_path,
            overwrite=overwrite,
            warnings_confirmed=warnings_confirmed,
            track_plan=track_plan,
            sync_assessment=sync_assessment,
            command_executed=command,
            status=JobStatus.READY,
        )

    def execute(
        self,
        job: RemuxJob,
        *,
        progress_callback: Callable[[RemuxProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RemuxResult:
        """Execute a prepared remux job with cancellation safety and atomic promotion."""
        if not self._execution_lock.acquire(blocking=False):
            raise RemuxEngineError("Ya hay una operación de remux en ejecución.")

        start_time = time.perf_counter()
        warnings: list[str] = []
        if job.track_plan is not None:
            warnings.extend(job.track_plan.warnings)
        if job.sync_assessment is not None:
            warnings.extend(job.sync_assessment.warnings)

        command_tuple = tuple(job.command_executed)
        try:
            job.status = JobStatus.PROCESSING
            job.error_message = None

            self._ffmpeg.run(
                job.command_executed,
                total_duration_sec=job.primary_file.duration_seconds,
                progress_callback=progress_callback,
                cancel_event=cancel_event,
            )

            if not job.temp_path.is_file() or job.temp_path.stat().st_size <= 0:
                safe_delete_file(job.temp_path)
                msg = (
                    "FFmpeg finalizó sin error, pero el archivo temporal de salida "
                    f"no existe o está vacío: {job.temp_path}"
                )
                job.status = JobStatus.ERROR
                job.error_message = msg
                return RemuxResult(
                    job=job,
                    status=JobStatus.ERROR,
                    output_path=None,
                    temp_path_preserved=None,
                    processing_duration_sec=time.perf_counter() - start_time,
                    command=command_tuple,
                    warnings=tuple(warnings),
                    errors=(msg,),
                )

            if progress_callback is not None:
                try:
                    progress_callback(
                        RemuxProgress(
                            percent=100.0,
                            out_time_seconds=job.primary_file.duration_seconds or 0.0,
                            total_duration_seconds=job.primary_file.duration_seconds,
                            speed=None,
                            total_size_bytes=job.temp_path.stat().st_size,
                            status_text="validating",
                        )
                    )
                except Exception as cb_exc:
                    logger.warning("Progress callback failed before validation: %s", cb_exc)

            validation_report = self._output_validator(job, job.temp_path)
            if not validation_report.is_valid:
                msg = (
                    validation_report.summary_message
                    or "Falló la validación posterior al remux."
                )
                failed_details = [
                    f"{check.name}: {check.message or f'se esperaba {check.expected}, se obtuvo {check.actual}'}"
                    for check in validation_report.critical_failures
                ]
                error_tuple = tuple(failed_details) if failed_details else (msg,)

                preserve_temp = (
                    job.temp_path.is_file() and job.temp_path.stat().st_size > 0
                )
                preserved_path: Path | None = None
                if preserve_temp:
                    preserved_path = job.temp_path
                    logger.error(
                        "Validation failed for job %s; preserving temp file for diagnosis: %s",
                        job.job_id,
                        job.temp_path,
                    )
                else:
                    safe_delete_file(job.temp_path)

                job.status = JobStatus.ERROR
                job.error_message = msg
                return RemuxResult(
                    job=job,
                    status=JobStatus.ERROR,
                    output_path=None,
                    temp_path_preserved=preserved_path,
                    processing_duration_sec=time.perf_counter() - start_time,
                    command=command_tuple,
                    warnings=tuple(warnings),
                    errors=error_tuple,
                    validation_report=validation_report,
                )

            if not job.overwrite and job.output_path.exists():
                safe_delete_file(job.temp_path)
                msg = (
                    "El archivo de salida ya existe y la sobrescritura está desactivada: "
                    f"{job.output_path}"
                )
                job.status = JobStatus.ERROR
                job.error_message = msg
                raise OutputFileExistsError(msg)

            os.replace(job.temp_path, job.output_path)
            job.status = JobStatus.COMPLETED
            elapsed = time.perf_counter() - start_time
            logger.info(
                "Completed remux job %s -> '%s' in %.2fs",
                job.job_id,
                job.output_path,
                elapsed,
            )
            return RemuxResult(
                job=job,
                status=JobStatus.COMPLETED,
                output_path=job.output_path,
                temp_path_preserved=None,
                processing_duration_sec=elapsed,
                command=command_tuple,
                warnings=tuple(warnings),
                validation_report=validation_report,
            )

        except FFmpegCancelledError as exc:
            safe_delete_file(job.temp_path)
            job.status = JobStatus.CANCELLED
            job.error_message = str(exc)
            elapsed = time.perf_counter() - start_time
            logger.info("Remux job %s cancelled after %.2fs.", job.job_id, elapsed)
            return RemuxResult(
                job=job,
                status=JobStatus.CANCELLED,
                output_path=None,
                temp_path_preserved=None,
                processing_duration_sec=elapsed,
                command=command_tuple,
                warnings=tuple(warnings),
                errors=(str(exc),),
            )
        except OutputFileExistsError:
            raise
        except (FFmpegExecutionError, Exception) as exc:
            safe_delete_file(job.temp_path)
            job.status = JobStatus.ERROR
            job.error_message = str(exc)
            elapsed = time.perf_counter() - start_time
            logger.error("Remux job %s failed after %.2fs: %s", job.job_id, elapsed, exc)
            return RemuxResult(
                job=job,
                status=JobStatus.ERROR,
                output_path=None,
                temp_path_preserved=None,
                processing_duration_sec=elapsed,
                command=command_tuple,
                warnings=tuple(warnings),
                errors=(str(exc),),
            )
        finally:
            self._execution_lock.release()
