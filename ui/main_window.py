"""Main desktop window composing all Remux Automation widgets."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.controller import AppController
from app.state import APP_NAME, APP_VERSION, UI_STATE_LABELS
from models.media_file import MediaFile
from models.remux_job import (
    AudioCandidate,
    JobStatus,
    RemuxProgress,
    RemuxResult,
    SyncAssessment,
)
from models.update_info import UpdateInfo
from ui.file_selector import FileSelectorWidget, OutputSelectorWidget
from ui.media_info import MediaInfoWidget
from ui.progress_dialog import BinarySettingsDialog, ProgressPanel
from ui.styles import build_badge_style, get_stylesheet
from ui.sync_settings import SyncSettingsWidget
from ui.track_selector import TrackSelectorWidget
from ui.update_dialog import UpdateDialog
from utils.file_utils import get_resource_path


class MainWindow(QMainWindow):
    """Primary window delegating all business logic and subprocess work to ``AppController``."""

    def __init__(
        self,
        controller: AppController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._theme = controller.config.theme
        self._update_dialog: UpdateDialog | None = None
        self._pending_update: UpdateInfo | None = None

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setMinimumSize(1024, 700)
        self.resize(1180, 820)

        icon_path = get_resource_path("resources", "icons", "app_icon.ico")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._build_ui()
        self._connect_signals()
        self._apply_theme(self._theme)
        self._sync_initial_state()
        self._controller.check_binaries()

    def _build_ui(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        content = QWidget()
        content.setObjectName("rootContent")
        root_layout = QVBoxLayout(content)
        root_layout.setContentsMargins(18, 14, 18, 16)
        root_layout.setSpacing(10)

        # Header bar
        header = QHBoxLayout()
        header.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_label = QLabel(f"{APP_NAME}  v{APP_VERSION}")
        title_label.setObjectName("headerTitle")
        subtitle_label = QLabel(
            "Combinación de video 1080p con pista de audio secundaria en MKV sin recodificar"
        )
        subtitle_label.setObjectName("subtitleLabel")
        title_col.addWidget(title_label)
        title_col.addWidget(subtitle_label)
        header.addLayout(title_col, 1)

        self._status_badge = QLabel(UI_STATE_LABELS[JobStatus.IDLE])
        self._status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self._status_badge)

        self._updates_btn = QPushButton("Buscar actualizaciones")
        self._updates_btn.clicked.connect(
            lambda: self._controller.check_for_updates(manual=True)
        )
        header.addWidget(self._updates_btn)

        self._ffmpeg_btn = QPushButton("Configurar FFmpeg")
        self._ffmpeg_btn.clicked.connect(self._open_binary_settings)
        header.addWidget(self._ffmpeg_btn)

        self._theme_btn = QPushButton()
        self._theme_btn.clicked.connect(self.toggle_theme)
        header.addWidget(self._theme_btn)

        root_layout.addLayout(header)

        self._binary_banner = QLabel("")
        self._binary_banner.setWordWrap(True)
        self._binary_banner.setStyleSheet(
            "background-color: #7c2d12; color: #ffedd5; border-radius: 6px; padding: 6px 10px;"
        )
        self._binary_banner.setVisible(False)
        root_layout.addWidget(self._binary_banner)

        # Main sections
        self._file_selector = FileSelectorWidget()
        self._media_info = MediaInfoWidget()
        self._track_selector = TrackSelectorWidget()
        self._sync_settings = SyncSettingsWidget()
        self._output_selector = OutputSelectorWidget()
        self._progress_panel = ProgressPanel()

        root_layout.addWidget(self._file_selector)
        root_layout.addWidget(self._media_info)
        root_layout.addWidget(self._track_selector)
        root_layout.addWidget(self._sync_settings)
        root_layout.addWidget(self._output_selector)
        root_layout.addWidget(self._progress_panel)
        root_layout.addStretch(1)

        scroll.setWidget(content)
        self._scroll_area = scroll
        self.setCentralWidget(scroll)

    def _connect_signals(self) -> None:
        # UI -> Controller
        self._file_selector.primary_selected.connect(self._on_primary_selected)
        self._file_selector.secondary_selected.connect(self._on_secondary_selected)
        self._track_selector.track_selected.connect(self._controller.set_selected_audio_stream)
        self._track_selector.metadata_changed.connect(self._controller.set_track_metadata)
        self._sync_settings.offset_changed.connect(self._controller.set_sync_offset)
        self._output_selector.output_changed.connect(self._controller.set_output_destination)
        self._progress_panel.start_requested.connect(self._on_start_clicked)
        self._progress_panel.cancel_requested.connect(self._controller.cancel_remux)

        # Controller -> UI
        self._controller.status_changed.connect(self._on_status_changed)
        self._controller.media_analyzed.connect(self._on_media_analyzed)
        self._controller.candidates_updated.connect(self._on_candidates_updated)
        self._controller.sync_updated.connect(self._on_sync_updated)
        self._controller.progress_updated.connect(self._on_progress_updated)
        self._controller.remux_finished.connect(self._on_remux_finished)
        self._controller.error_occurred.connect(self._on_error_occurred)
        self._controller.log_message.connect(self._progress_panel.append_log)
        self._controller.binary_status_changed.connect(self._on_binary_status_changed)
        self._controller.update_available.connect(self._on_update_available)
        self._controller.update_not_available.connect(self._on_update_not_available)
        self._controller.update_check_failed.connect(self._on_update_check_failed)
        self._controller.update_download_progress.connect(self._on_update_download_progress)
        self._controller.update_download_finished.connect(self._on_update_download_finished)
        self._controller.update_download_failed.connect(self._on_update_download_failed)
        self._controller.update_download_cancelled.connect(self._on_update_download_cancelled)

    def _sync_initial_state(self) -> None:
        cfg = self._controller.config
        self._file_selector.set_last_dir(cfg.last_input_dir)
        self._track_selector.set_metadata_defaults(
            cfg.default_track_title,
            cfg.default_track_language,
            cfg.default_track_is_default,
        )
        out_dir = str(self._controller.state.output_dir or "")
        self._output_selector.set_output(out_dir, self._controller.state.output_filename)
        self._on_status_changed(self._controller.state.status, self._controller.state.status_label)

    def _apply_theme(self, theme: str) -> None:
        self._theme = "light" if theme == "light" else "dark"
        self.setStyleSheet(get_stylesheet(self._theme))
        self._theme_btn.setText("Tema oscuro" if self._theme == "light" else "Tema claro")

    def toggle_theme(self) -> None:
        """Switch between dark and light themes and persist preference."""
        next_theme = "light" if self._theme == "dark" else "dark"
        self._apply_theme(next_theme)
        self._controller.set_theme(next_theme)

    def _open_binary_settings(self) -> None:
        dialog = BinarySettingsDialog(
            self._controller.config.ffmpeg_path,
            self._controller.config.ffprobe_path,
            parent=self,
        )
        if dialog.exec():
            self._controller.update_binary_paths(dialog.ffmpeg_path, dialog.ffprobe_path)

    def _on_primary_selected(self, path: str) -> None:
        self._media_info.set_analyzing("primary")
        self._controller.set_primary_file(path)

    def _on_secondary_selected(self, path: str) -> None:
        self._media_info.set_analyzing("secondary")
        self._controller.set_secondary_file(path)

    def _on_status_changed(self, status: JobStatus, label: str) -> None:
        self._status_badge.setText(label)
        self._status_badge.setStyleSheet(build_badge_style(status))

        busy = status in {JobStatus.ANALYZING, JobStatus.PROCESSING, JobStatus.CANCELLING}
        editing_enabled = status not in {JobStatus.PROCESSING, JobStatus.CANCELLING}
        self._file_selector.set_controls_enabled(editing_enabled)
        self._track_selector.set_controls_enabled(editing_enabled)
        self._sync_settings.set_controls_enabled(editing_enabled)
        self._output_selector.set_controls_enabled(editing_enabled)
        self._ffmpeg_btn.setEnabled(not busy)

        if status == JobStatus.ANALYZING:
            self._progress_panel.set_busy("Analizando archivo multimedia...")
        elif status == JobStatus.PROCESSING:
            if not self._progress_panel.is_busy and self._progress_panel._progress_bar.value() == 0:
                self._progress_panel.set_busy("Preparando remux e iniciando FFmpeg...")
        elif status == JobStatus.CANCELLING:
            self._progress_panel.set_busy("Cancelando operación y limpiando temporales...")
        elif status in {JobStatus.IDLE, JobStatus.REVIEW_PENDING, JobStatus.READY}:
            if self._progress_panel.is_busy:
                self._progress_panel.clear_busy("En espera.")
        elif status == JobStatus.ERROR:
            if self._progress_panel.is_busy:
                self._progress_panel.clear_busy("Finalizado con errores.")

        can_start = (
            status in {JobStatus.READY, JobStatus.COMPLETED, JobStatus.CANCELLED}
            and self._controller.state.selected_stream_index is not None
            and self._controller.state.primary_media is not None
            and self._controller.state.secondary_media is not None
            and self._controller.state.output_path is not None
            and not busy
        )
        can_cancel = status == JobStatus.PROCESSING
        self._progress_panel.set_action_states(can_start=can_start, can_cancel=can_cancel)

    def _on_media_analyzed(self, role: str, media: MediaFile) -> None:
        self._media_info.update_media(role, media)
        if role == "primary":
            out_dir = str(self._controller.state.output_dir or "")
            self._output_selector.set_output(out_dir, self._controller.state.output_filename)

    def _on_candidates_updated(self, candidates: list[AudioCandidate]) -> None:
        self._track_selector.set_candidates(candidates)

    def _on_sync_updated(self, assessment: SyncAssessment | None) -> None:
        self._sync_settings.update_assessment(assessment)

    def _on_progress_updated(self, progress: RemuxProgress) -> None:
        self._progress_panel.update_progress(progress)

    def _on_remux_finished(self, result: RemuxResult) -> None:
        self._progress_panel.show_result(result)
        if self._pending_update is not None:
            pending = self._pending_update
            self._pending_update = None
            self._show_update_dialog(pending)

    def _on_update_available(self, info: UpdateInfo, _manual: bool) -> None:
        if self._controller.state.status in {JobStatus.PROCESSING, JobStatus.CANCELLING}:
            self._pending_update = info
            self._progress_panel.append_log(
                "INFO",
                f"Actualización v{info.latest_version} disponible; se mostrará al finalizar el remux.",
            )
            return
        self._show_update_dialog(info)

    def _show_update_dialog(self, info: UpdateInfo) -> None:
        if self._update_dialog is not None:
            self._update_dialog.raise_()
            self._update_dialog.activateWindow()
            return

        dialog = UpdateDialog(info, parent=self)
        self._update_dialog = dialog
        dialog.download_requested.connect(self._controller.start_update_download)
        dialog.cancel_download_requested.connect(self._controller.cancel_update_download)
        dialog.skip_version_requested.connect(self._controller.skip_update_version)
        dialog.finished.connect(lambda _code: setattr(self, "_update_dialog", None))
        dialog.open()

    def _on_update_not_available(self, info: UpdateInfo, manual: bool) -> None:
        if manual:
            QMessageBox.information(
                self,
                "Actualizaciones",
                f"Ya tiene la última versión disponible (v{info.current_version}).",
            )

    def _on_update_check_failed(self, message: str, manual: bool) -> None:
        if manual:
            QMessageBox.warning(
                self,
                "Error al buscar actualizaciones",
                message,
            )

    def _on_update_download_progress(self, downloaded: int, total: int) -> None:
        if self._update_dialog is not None:
            self._update_dialog.set_download_progress(downloaded, total)

    def _on_update_download_finished(self, info: UpdateInfo, downloaded_path: Path) -> None:
        if info.install_mode in {"onefile", "onedir"}:
            if self._update_dialog is not None:
                self._update_dialog.set_installing()
            applied = self._controller.apply_downloaded_update(info, downloaded_path)
            if applied:
                self._progress_panel.append_log(
                    "INFO",
                    f"Aplicando actualización v{info.latest_version} y reiniciando...",
                )
                if self._update_dialog is not None:
                    self._update_dialog.accept()
                QApplication.quit()
        else:
            if self._update_dialog is not None:
                self._update_dialog.accept()
            QMessageBox.information(
                self,
                "Actualización descargada",
                f"La nueva versión v{info.latest_version} se descargó en:\n{downloaded_path}",
            )
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(downloaded_path.parent)))

    def _on_update_download_failed(self, message: str) -> None:
        self._progress_panel.append_log("ERROR", f"Error al descargar actualización: {message}")
        if self._update_dialog is not None:
            self._update_dialog.set_download_error(message)

    def _on_update_download_cancelled(self) -> None:
        self._progress_panel.append_log("WARNING", "Descarga de actualización cancelada.")
        if self._update_dialog is not None:
            self._update_dialog.set_download_cancelled()

    def _on_error_occurred(self, message: str) -> None:
        self._progress_panel.append_log("ERROR", message)

    def _on_binary_status_changed(self, ffmpeg_ok: bool, ffprobe_ok: bool, detail: str) -> None:
        if ffmpeg_ok and ffprobe_ok:
            self._binary_banner.setVisible(False)
            self._progress_panel.append_log("INFO", detail)
        else:
            self._binary_banner.setText(
                f"Binarios multimedia incompletos. Use 'Configurar FFmpeg' o agregue "
                f"ffmpeg.exe/ffprobe.exe en ./bin/ o PATH. ({detail})"
            )
            self._binary_banner.setVisible(True)
            self._progress_panel.append_log("WARNING", detail)

    def _on_start_clicked(self) -> None:
        can_start, messages, output_exists = self._controller.check_pre_remux_requirements()
        if not can_start:
            QMessageBox.warning(
                self,
                "No es posible iniciar el remux",
                "\n".join(messages),
            )
            return

        warnings_confirmed = False
        if messages:
            reply = QMessageBox.warning(
                self,
                "Confirmar advertencias de sincronización",
                "Se detectaron advertencias importantes antes de procesar:\n\n"
                + "\n".join(f"• {msg}" for msg in messages)
                + "\n\n¿Desea continuar bajo su responsabilidad?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            warnings_confirmed = True

        overwrite = False
        if output_exists:
            policy = self._controller.config.overwrite_policy
            if policy == "never":
                QMessageBox.warning(
                    self,
                    "El archivo ya existe",
                    "La configuración actual no permite sobrescribir archivos existentes.",
                )
                return
            if policy == "overwrite":
                overwrite = True
            else:
                reply = QMessageBox.question(
                    self,
                    "Confirmar sobrescritura",
                    f"El archivo de destino ya existe:\n{self._controller.state.output_path}\n\n"
                    "¿Desea sobrescribirlo?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True

        self._progress_panel.reset_progress()
        self._scroll_area.ensureWidgetVisible(self._progress_panel)
        QApplication.processEvents()
        started = self._controller.start_remux(
            overwrite=overwrite,
            warnings_confirmed=warnings_confirmed,
        )
        if not started:
            self._progress_panel.clear_busy("No se pudo iniciar el remux.")

    def closeEvent(self, event: QCloseEvent) -> None:
        """Protect against accidental closure while a remux process is running."""
        if self._controller.state.status in {JobStatus.PROCESSING, JobStatus.CANCELLING}:
            reply = QMessageBox.question(
                self,
                "Operación en curso",
                "Hay un proceso de remux activo. ¿Desea cancelarlo y cerrar la aplicación?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._controller.shutdown()
        super().closeEvent(event)
