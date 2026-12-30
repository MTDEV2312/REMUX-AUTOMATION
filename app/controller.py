"""Application controller coordinating UI signals, state, workers, and persistence."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from app.state import (
    APP_REPO_NAME,
    APP_REPO_OWNER,
    APP_VERSION,
    UI_STATE_LABELS,
    AppState,
)
from app.workers import (
    AnalyzeWorker,
    RemuxWorker,
    UpdateCheckWorker,
    UpdateDownloadWorker,
)
from core.ffmpeg_manager import FFmpegManager
from core.ffprobe_manager import FFprobeManager
from core.media_analyzer import MediaAnalyzer
from core.remux_engine import RemuxEngine
from core.sync_checker import SyncChecker
from core.track_manager import TrackManager
from core.updater import UpdateManager
from models.media_file import MediaFile
from models.remux_job import JobStatus, NewTrackConfig, RemuxProgress, RemuxResult
from models.update_info import UpdateInfo
from utils.config import AppConfig, ConfigManager
from utils.file_utils import (
    BinaryNotFoundError,
    RemuxBaseError,
    resolve_binary,
    validate_distinct_inputs,
    validate_input_file,
    validate_output_path,
)
from utils.history import HistoryEntry, HistoryManager
from utils.logger import get_logger

logger = get_logger("controller")


class AppController(QObject):
    """Mediate all interactions between the PySide6 UI and Qt-free core services."""

    state_changed = Signal(object)
    status_changed = Signal(object, str)
    media_analyzed = Signal(str, object)
    candidates_updated = Signal(list)
    sync_updated = Signal(object)
    progress_updated = Signal(object)
    remux_finished = Signal(object)
    error_occurred = Signal(str)
    log_message = Signal(str, str)
    binary_status_changed = Signal(bool, bool, str)
    update_available = Signal(object, bool)
    update_not_available = Signal(object, bool)
    update_check_failed = Signal(str, bool)
    update_download_progress = Signal(int, int)
    update_download_finished = Signal(object, object)
    update_download_failed = Signal(str)
    update_download_cancelled = Signal()

    def __init__(
        self,
        *,
        config_manager: ConfigManager | None = None,
        history_manager: HistoryManager | None = None,
        update_manager: UpdateManager | None = None,
        executable_dir: str | Path | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config_manager = config_manager or ConfigManager()
        self._history_manager = history_manager or HistoryManager()
        self._executable_dir = Path(executable_dir) if executable_dir is not None else None
        self._config: AppConfig = self._config_manager.load()

        self._state = AppState(
            track_title=self._config.default_track_title,
            track_language=self._config.default_track_language,
            track_is_default=self._config.default_track_is_default,
            output_dir=(
                Path(self._config.last_output_dir)
                if self._config.last_output_dir
                and Path(self._config.last_output_dir).is_dir()
                else None
            ),
        )
        self._custom_output_name = False
        self._cancel_event = threading.Event()
        self._update_cancel_event = threading.Event()
        self._active_tasks: dict[int, tuple[QThread, QObject]] = {}
        self._active_job_thread_id: int | None = None
        self._active_update_check_id: int | None = None
        self._active_update_download_id: int | None = None
        self._latest_analysis_request: dict[str, int] = {"primary": 0, "secondary": 0}

        self._update_manager = update_manager or UpdateManager(
            repo_owner=APP_REPO_OWNER,
            repo_name=APP_REPO_NAME,
        )
        self._track_manager = TrackManager()
        self._sync_checker = SyncChecker()
        self._ffprobe_manager = FFprobeManager(
            configured_path=self._config.ffprobe_path or None,
            executable_dir=self._executable_dir,
        )
        self._ffmpeg_manager = FFmpegManager(
            configured_path=self._config.ffmpeg_path or None,
            executable_dir=self._executable_dir,
        )
        self._media_analyzer = MediaAnalyzer(self._ffprobe_manager)
        self._remux_engine = RemuxEngine(
            ffmpeg_manager=self._ffmpeg_manager,
            track_manager=self._track_manager,
            sync_checker=self._sync_checker,
            media_analyzer=self._media_analyzer,
        )

    @property
    def state(self) -> AppState:
        """Return the current application state snapshot."""
        return self._state

    @property
    def config(self) -> AppConfig:
        """Return the currently loaded configuration."""
        return self._config

    def _rebuild_core_managers(self) -> None:
        self._ffprobe_manager = FFprobeManager(
            configured_path=self._config.ffprobe_path or None,
            executable_dir=self._executable_dir,
        )
        self._ffmpeg_manager = FFmpegManager(
            configured_path=self._config.ffmpeg_path or None,
            executable_dir=self._executable_dir,
        )
        self._media_analyzer = MediaAnalyzer(self._ffprobe_manager)
        self._remux_engine = RemuxEngine(
            ffmpeg_manager=self._ffmpeg_manager,
            track_manager=self._track_manager,
            sync_checker=self._sync_checker,
            media_analyzer=self._media_analyzer,
        )

    def _emit_status(self, status: JobStatus) -> None:
        self._state.status = status
        label = UI_STATE_LABELS.get(status, status.value)
        self.status_changed.emit(status, label)
        self.state_changed.emit(self._state)

    def check_binaries(self) -> tuple[bool, bool, str]:
        """Verify availability of FFmpeg and FFprobe under Option A resolution."""
        ffmpeg_ok = False
        ffprobe_ok = False
        details: list[str] = []

        try:
            ffmpeg_path = resolve_binary(
                "ffmpeg",
                configured_path=self._config.ffmpeg_path or None,
                executable_dir=self._executable_dir,
            )
            ffmpeg_ok = True
            details.append(f"FFmpeg: {ffmpeg_path}")
        except BinaryNotFoundError as exc:
            details.append(f"FFmpeg no disponible: {exc}")

        try:
            ffprobe_path = resolve_binary(
                "ffprobe",
                configured_path=self._config.ffprobe_path or None,
                executable_dir=self._executable_dir,
            )
            ffprobe_ok = True
            details.append(f"FFprobe: {ffprobe_path}")
        except BinaryNotFoundError as exc:
            details.append(f"FFprobe no disponible: {exc}")

        self._state.ffmpeg_available = ffmpeg_ok
        self._state.ffprobe_available = ffprobe_ok
        summary = " | ".join(details)
        self.binary_status_changed.emit(ffmpeg_ok, ffprobe_ok, summary)
        self.state_changed.emit(self._state)
        return ffmpeg_ok, ffprobe_ok, summary

    def update_binary_paths(self, ffmpeg_path: str, ffprobe_path: str) -> None:
        """Persist custom binary paths and re-check availability."""
        self._config.ffmpeg_path = ffmpeg_path.strip()
        self._config.ffprobe_path = ffprobe_path.strip()
        self._config_manager.save(self._config)
        self._rebuild_core_managers()
        ffmpeg_ok, ffprobe_ok, detail = self.check_binaries()
        level = "INFO" if (ffmpeg_ok and ffprobe_ok) else "WARNING"
        self.log_message.emit(level, detail)

    def set_theme(self, theme: str) -> None:
        """Persist visual theme preference (``dark`` or ``light``)."""
        normalized = theme.strip().lower()
        if normalized not in {"dark", "light"}:
            return
        self._config.theme = normalized
        self._config_manager.save(self._config)

    def _start_thread_worker(self, worker: QObject) -> QThread:
        thread = QThread()
        worker.moveToThread(thread)
        key = id(thread)
        self._active_tasks[key] = (thread, worker)

        def _cleanup() -> None:
            self._active_tasks.pop(key, None)
            if self._active_job_thread_id == key:
                self._active_job_thread_id = None
            if self._active_update_check_id == key:
                self._active_update_check_id = None
            if self._active_update_download_id == key:
                self._active_update_download_id = None
            worker.deleteLater()
            thread.deleteLater()

        thread.started.connect(worker.run)  # type: ignore[attr-defined]
        thread.finished.connect(_cleanup)
        thread.start()
        return thread

    def _recompute_sync_and_status(self) -> None:
        if self._state.active_analyses > 0:
            self._emit_status(JobStatus.ANALYZING)
            return

        if self._active_job_thread_id is not None:
            return

        primary = self._state.primary_media
        secondary = self._state.secondary_media
        selected_idx = self._state.selected_stream_index

        if primary is None and secondary is None:
            self._state.sync_assessment = None
            self.sync_updated.emit(None)
            self._emit_status(JobStatus.IDLE)
            return

        selected_track = None
        if secondary is not None and selected_idx is not None:
            for track in secondary.audio_tracks:
                if track.stream_index == selected_idx:
                    selected_track = track
                    break

        if primary is not None and secondary is not None and selected_track is not None:
            try:
                assessment = self._sync_checker.evaluate(
                    primary,
                    secondary,
                    selected_track,
                    sync_offset_ms=self._state.sync_offset_ms,
                )
            except RemuxBaseError as exc:
                self._state.sync_assessment = None
                self.sync_updated.emit(None)
                self._state.last_error = str(exc)
                self._emit_status(JobStatus.ERROR)
                return
            self._state.sync_assessment = assessment
            self.sync_updated.emit(assessment)
        else:
            self._state.sync_assessment = None
            self.sync_updated.emit(None)

        ready = (
            primary is not None
            and secondary is not None
            and selected_track is not None
            and self._state.output_path is not None
            and self._state.track_title.strip() != ""
            and len(self._state.track_language.strip()) == 3
            and self._state.sync_assessment is not None
            and self._state.sync_assessment.can_proceed
        )
        self._emit_status(JobStatus.READY if ready else JobStatus.REVIEW_PENDING)

    def set_primary_file(self, path: str | Path) -> None:
        """Validate and asynchronously inspect the primary 1080p video file."""
        if self._active_job_thread_id is not None:
            self.error_occurred.emit(
                "No se pueden cambiar los archivos mientras hay un remux en ejecución."
            )
            return

        try:
            validated = validate_input_file(path)
            if self._state.secondary_path is not None:
                validate_distinct_inputs(validated, self._state.secondary_path)
        except RemuxBaseError as exc:
            self._state.last_error = str(exc)
            self._emit_status(JobStatus.ERROR)
            self.error_occurred.emit(str(exc))
            return

        self._state.primary_path = validated
        self._state.primary_media = None
        self._state.last_error = None
        self._config.last_input_dir = str(validated.parent)
        if self._state.output_dir is None:
            self._state.output_dir = validated.parent
        if not self._custom_output_name:
            self._state.output_filename = f"{validated.stem}.Dual.mkv"
        self._config_manager.save(self._config)

        self._launch_analysis("primary", validated, require_video=True, require_audio=False)

    def set_secondary_file(self, path: str | Path) -> None:
        """Validate and asynchronously inspect the secondary audio source file."""
        if self._active_job_thread_id is not None:
            self.error_occurred.emit(
                "No se pueden cambiar los archivos mientras hay un remux en ejecución."
            )
            return

        try:
            validated = validate_input_file(path)
            if self._state.primary_path is not None:
                validate_distinct_inputs(self._state.primary_path, validated)
        except RemuxBaseError as exc:
            self._state.last_error = str(exc)
            self._emit_status(JobStatus.ERROR)
            self.error_occurred.emit(str(exc))
            return

        self._state.secondary_path = validated
        self._state.secondary_media = None
        self._state.audio_candidates = []
        self._state.selected_stream_index = None
        self._state.last_error = None
        self.candidates_updated.emit([])
        self._config.last_input_dir = str(validated.parent)
        self._config_manager.save(self._config)

        self._launch_analysis("secondary", validated, require_video=False, require_audio=True)

    def _launch_analysis(
        self,
        role: str,
        media_path: Path,
        *,
        require_video: bool,
        require_audio: bool,
    ) -> None:
        self._latest_analysis_request[role] += 1
        request_id = self._latest_analysis_request[role]

        self._state.active_analyses += 1
        self._emit_status(JobStatus.ANALYZING)
        role_label = "principal" if role == "primary" else "secundario"
        self.log_message.emit("INFO", f"Analizando archivo ({role_label}): {media_path.name}")

        worker = AnalyzeWorker(
            role=role,
            media_path=media_path,
            analyzer=self._media_analyzer,
            require_video=require_video,
            require_audio=require_audio,
        )
        thread = self._start_thread_worker(worker)
        worker.finished.connect(
            lambda r, m, rid=request_id: self._on_analysis_finished(r, m, rid)
        )
        worker.failed.connect(
            lambda r, msg, rid=request_id: self._on_analysis_failed(r, msg, rid)
        )
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)

    def _on_analysis_finished(self, role: str, media_file: MediaFile, request_id: int) -> None:
        self._state.active_analyses = max(0, self._state.active_analyses - 1)
        if request_id != self._latest_analysis_request.get(role):
            return

        if role == "primary":
            self._state.primary_media = media_file
            self.log_message.emit(
                "INFO",
                f"Archivo principal analizado: {media_file.path.name} "
                f"({media_file.resolution_tier}, {len(media_file.audio_tracks)} audio(s), "
                f"{len(media_file.subtitle_tracks)} subtítulo(s)).",
            )
        else:
            self._state.secondary_media = media_file
            candidates = self._track_manager.list_secondary_audio_candidates(media_file)
            self._state.audio_candidates = candidates
            self._state.selected_stream_index = None
            self.candidates_updated.emit(candidates)
            self.log_message.emit(
                "INFO",
                f"Archivo secundario analizado: {media_file.path.name} "
                f"({len(candidates)} pista(s) de audio disponible(s); "
                "selección manual requerida).",
            )

        self.media_analyzed.emit(role, media_file)
        self._recompute_sync_and_status()

    def _on_analysis_failed(self, role: str, error_message: str, request_id: int) -> None:
        self._state.active_analyses = max(0, self._state.active_analyses - 1)
        if request_id != self._latest_analysis_request.get(role):
            return

        self._state.last_error = error_message
        role_label = "principal" if role == "primary" else "secundario"
        self.log_message.emit("ERROR", f"Error al analizar archivo ({role_label}): {error_message}")
        self._emit_status(JobStatus.ERROR)
        self.error_occurred.emit(error_message)

    def set_selected_audio_stream(self, stream_index: int | None) -> None:
        """Record the user's explicit manual selection of secondary audio."""
        self._state.selected_stream_index = stream_index
        self._recompute_sync_and_status()

    def set_track_metadata(self, title: str, language: str, is_default: bool) -> None:
        """Update target metadata assigned to the imported secondary audio track."""
        self._state.track_title = title
        self._state.track_language = language
        self._state.track_is_default = is_default
        self._config.default_track_title = title.strip() or "Español Latino"
        self._config.default_track_language = language.strip().lower() or "spa"
        self._config.default_track_is_default = is_default
        self._config_manager.save(self._config)
        self._recompute_sync_and_status()

    def set_sync_offset(self, offset_ms: int) -> None:
        """Update manual synchronization offset in milliseconds and re-evaluate sync."""
        self._state.sync_offset_ms = int(offset_ms)
        self._recompute_sync_and_status()

    def set_output_destination(self, output_dir: str | Path, filename: str) -> None:
        """Update destination folder and MKV output filename."""
        raw_dir = str(output_dir).strip()
        self._state.output_dir = Path(raw_dir) if raw_dir else None
        self._state.output_filename = filename.strip()
        self._custom_output_name = bool(self._state.output_filename)
        if self._state.output_dir is not None and self._state.output_dir.is_dir():
            self._config.last_output_dir = str(self._state.output_dir)
            self._config_manager.save(self._config)
        self._recompute_sync_and_status()

    def check_pre_remux_requirements(self) -> tuple[bool, list[str], bool]:
        """Validate readiness and report confirmation messages and existing-file status."""
        confirmations: list[str] = []
        if self._state.is_busy:
            return False, ["Ya hay una operación en curso."], False

        if self._state.primary_media is None or self._state.secondary_media is None:
            return False, ["Seleccione y espere el análisis de ambos archivos."], False

        if self._state.selected_stream_index is None:
            return False, ["Seleccione manualmente una pista de audio secundaria."], False

        out_path = self._state.output_path
        if out_path is None:
            return False, ["Defina una carpeta y nombre de archivo de salida (.mkv)."], False

        if self._state.sync_assessment is not None:
            if not self._state.sync_assessment.can_proceed:
                return False, [self._state.sync_assessment.summary], False
            if self._state.sync_assessment.requires_confirmation:
                confirmations.append(self._state.sync_assessment.summary)
                confirmations.extend(self._state.sync_assessment.warnings)

        output_exists = out_path.exists()
        return True, confirmations, output_exists

    def start_remux(
        self,
        *,
        overwrite: bool = False,
        warnings_confirmed: bool = False,
    ) -> bool:
        """Prepare and launch an asynchronous remux job inside a ``QThread``."""
        if self._state.is_busy or self._active_job_thread_id is not None:
            self.error_occurred.emit("Ya existe una operación en ejecución.")
            return False

        if self._state.primary_media is None or self._state.secondary_media is None:
            self.error_occurred.emit("Ambos archivos deben estar analizados antes de iniciar.")
            return False

        out_path = self._state.output_path
        if out_path is None:
            self.error_occurred.emit("La ruta de salida no es válida.")
            return False

        track_config = NewTrackConfig(
            source_stream_index=self._state.selected_stream_index,
            title=self._state.track_title,
            language=self._state.track_language,
            is_default=self._state.track_is_default,
            sync_offset_ms=self._state.sync_offset_ms,
        )

        try:
            validate_output_path(
                out_path,
                source_paths=(self._state.primary_media.path, self._state.secondary_media.path),
                allow_overwrite=overwrite,
            )
            job = self._remux_engine.prepare_job(
                primary_file=self._state.primary_media,
                secondary_file=self._state.secondary_media,
                track_config=track_config,
                output_path=out_path,
                overwrite=overwrite,
                warnings_confirmed=warnings_confirmed,
            )
        except RemuxBaseError as exc:
            self._state.last_error = str(exc)
            self.log_message.emit("ERROR", f"No se pudo iniciar el remux: {exc}")
            self._emit_status(JobStatus.ERROR)
            self.error_occurred.emit(str(exc))
            return False

        self._cancel_event = threading.Event()
        self._state.last_error = None
        self._state.last_result = None
        self.log_message.emit("INFO", f"Iniciando remux hacia: {job.output_path}")
        self.log_message.emit("INFO", f"Comando: {' '.join(job.command_executed)}")

        worker = RemuxWorker(
            engine=self._remux_engine,
            job=job,
            cancel_event=self._cancel_event,
        )
        thread = self._start_thread_worker(worker)
        self._active_job_thread_id = id(thread)

        worker.progress_updated.connect(self._on_remux_progress)
        worker.finished.connect(self._on_remux_finished)
        worker.failed.connect(self._on_remux_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)

        self._emit_status(JobStatus.PROCESSING)
        return True

    def cancel_remux(self) -> None:
        """Request cooperative cancellation of the currently running remux job."""
        if self._active_job_thread_id is None:
            return
        if self._state.status == JobStatus.CANCELLING:
            return
        self._cancel_event.set()
        self.log_message.emit("WARNING", "Cancelando operación en curso...")
        self._emit_status(JobStatus.CANCELLING)

    def _on_remux_progress(self, progress: RemuxProgress) -> None:
        self.progress_updated.emit(progress)

    def _record_history(self, result: RemuxResult) -> None:
        job = result.job
        selected_track = {
            "stream_index": job.track_config.source_stream_index,
            "assigned_title": job.track_config.title,
            "assigned_language": job.track_config.language,
            "is_default": job.track_config.is_default,
            "sync_offset_ms": job.track_config.sync_offset_ms,
        }
        if job.track_plan is not None:
            track = job.track_plan.selected_secondary_track
            selected_track.update(
                {
                    "codec": track.codec_name,
                    "channels": track.channels,
                    "source_language": track.language,
                }
            )
        entry = HistoryEntry.create(
            job_id=job.job_id,
            primary_file=str(job.primary_file.path),
            secondary_file=str(job.secondary_file.path),
            selected_track=selected_track,
            output_file=str(job.output_path),
            status=result.status.value,
            processing_duration_sec=round(result.processing_duration_sec, 3),
            errors=list(result.errors),
        )
        try:
            self._history_manager.append(entry)
        except Exception as exc:
            logger.warning("Failed to persist history entry: %s", exc)

    def _on_remux_finished(self, result: RemuxResult) -> None:
        self._state.last_result = result
        self._record_history(result)

        if result.status == JobStatus.COMPLETED:
            self.log_message.emit(
                "INFO",
                f"Remux finalizado y validado en {result.processing_duration_sec:.2f} s: "
                f"{result.output_path}",
            )
            self._emit_status(JobStatus.COMPLETED)
        elif result.status == JobStatus.CANCELLED:
            self.log_message.emit("WARNING", "Operación cancelada. Archivos temporales eliminados.")
            self._emit_status(JobStatus.CANCELLED)
        else:
            self._state.last_error = "; ".join(result.errors) or "Error desconocido."
            self.log_message.emit("ERROR", f"Error en remux: {self._state.last_error}")
            if result.temp_path_preserved is not None:
                self.log_message.emit(
                    "WARNING",
                    f"Archivo temporal conservado para diagnóstico: "
                    f"{result.temp_path_preserved}",
                )
            self._emit_status(JobStatus.ERROR)

        self.remux_finished.emit(result)

    def _on_remux_failed(self, error_message: str) -> None:
        self._state.last_error = error_message
        self.log_message.emit("ERROR", f"Fallo inesperado en trabajador de remux: {error_message}")
        self._emit_status(JobStatus.ERROR)
        self.error_occurred.emit(error_message)

    def check_for_updates(self, *, manual: bool = False) -> None:
        """Check GitHub Releases asynchronously for a newer application version."""
        if not manual and not self._config.auto_check_updates:
            return
        if self._active_update_check_id is not None:
            return

        worker = UpdateCheckWorker(
            manager=self._update_manager,
            current_version=APP_VERSION,
            manual=manual,
        )
        thread = self._start_thread_worker(worker)
        self._active_update_check_id = id(thread)

        worker.finished.connect(self._on_update_check_finished)
        worker.failed.connect(self._on_update_check_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)

    def _on_update_check_finished(self, info: UpdateInfo, manual: bool) -> None:
        if info.is_update_available:
            if not manual and self._config.skipped_update_version == info.latest_version:
                self.log_message.emit(
                    "INFO",
                    f"Actualización v{info.latest_version} omitida por el usuario.",
                )
                return
            self.log_message.emit(
                "INFO",
                f"Nueva versión disponible: v{info.latest_version} (actual: v{info.current_version}).",
            )
            self.update_available.emit(info, manual)
        else:
            self.update_not_available.emit(info, manual)

    def _on_update_check_failed(self, error_message: str, manual: bool) -> None:
        self.log_message.emit(
            "WARNING",
            f"No se pudo verificar actualizaciones: {error_message}",
        )
        self.update_check_failed.emit(error_message, manual)

    def skip_update_version(self, version: str) -> None:
        """Persist a version string so automatic startup checks stay silent for it."""
        self._config.skipped_update_version = version.strip()
        self._config_manager.save(self._config)

    def start_update_download(self, update_info: UpdateInfo) -> None:
        """Download and verify a release asset asynchronously."""
        if self._active_update_download_id is not None:
            return
        self._update_cancel_event = threading.Event()
        worker = UpdateDownloadWorker(
            manager=self._update_manager,
            update_info=update_info,
            cancel_event=self._update_cancel_event,
        )
        thread = self._start_thread_worker(worker)
        self._active_update_download_id = id(thread)

        worker.progress.connect(self.update_download_progress.emit)
        worker.finished.connect(self.update_download_finished.emit)
        worker.failed.connect(self.update_download_failed.emit)
        worker.cancelled.connect(self.update_download_cancelled.emit)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.cancelled.connect(thread.quit)

    def cancel_update_download(self) -> None:
        """Signal cooperative cancellation to the active update download."""
        self._update_cancel_event.set()

    def apply_downloaded_update(self, update_info: UpdateInfo, downloaded_path: Path) -> bool:
        """Spawn the detached Windows self-updater script when running as a frozen EXE."""
        if update_info.install_mode not in {"onefile", "onedir"}:
            return False
        try:
            self._update_manager.launch_windows_self_update(
                downloaded_path=downloaded_path,
                install_mode=update_info.install_mode,
            )
            return True
        except Exception as exc:
            self.update_download_failed.emit(str(exc))
            return False

    def shutdown(self, timeout_ms: int = 5000) -> None:
        """Cancel active work and wait for all background threads before closing."""
        self._cancel_event.set()
        self._update_cancel_event.set()
        for thread, _ in list(self._active_tasks.values()):
            thread.quit()
            thread.wait(timeout_ms)
