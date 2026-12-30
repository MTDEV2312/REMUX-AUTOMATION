"""Execution progress panel, activity log console, result summary, and binary dialog."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from models.remux_job import JobStatus, RemuxProgress, RemuxResult

_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


class ProgressPanel(QGroupBox):
    """Execution controls, progress bar, live activity console, and result summary."""

    start_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("6. Ejecución, progreso y resultado", parent)
        self._last_output_dir: Path | None = None
        self._spinner_index = 0
        self._busy_message = ""
        self._is_busy = False
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(120)
        self._spinner_timer.timeout.connect(self._on_spinner_tick)
        self.destroyed.connect(self._spinner_timer.stop)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)

        self._start_btn = QPushButton("Iniciar Remux")
        self._start_btn.setObjectName("primaryButton")
        self._start_btn.setEnabled(False)
        self._start_btn.clicked.connect(self.start_requested.emit)
        action_row.addWidget(self._start_btn)

        self._cancel_btn = QPushButton("Cancelar")
        self._cancel_btn.setObjectName("dangerButton")
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.clicked.connect(self.cancel_requested.emit)
        action_row.addWidget(self._cancel_btn)

        self._progress_meta = QLabel("En espera.")
        self._progress_meta.setObjectName("mutedLabel")
        action_row.addWidget(self._progress_meta, 1)

        self._open_folder_btn = QPushButton("Abrir carpeta de salida")
        self._open_folder_btn.setEnabled(False)
        self._open_folder_btn.clicked.connect(self._open_output_folder)
        action_row.addWidget(self._open_folder_btn)

        layout.addLayout(action_row)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        layout.addWidget(self._progress_bar)

        log_header = QHBoxLayout()
        log_header.addWidget(QLabel("Panel de actividad:"))
        log_header.addStretch(1)
        self._clear_log_btn = QPushButton("Limpiar consola")
        self._clear_log_btn.clicked.connect(self._clear_log)
        log_header.addWidget(self._clear_log_btn)
        layout.addLayout(log_header)

        self._log_console = QPlainTextEdit()
        self._log_console.setReadOnly(True)
        self._log_console.setMaximumBlockCount(1000)
        self._log_console.setMinimumHeight(130)
        layout.addWidget(self._log_console)

        self._summary_label = QLabel("Resumen del resultado: sin operaciones ejecutadas.")
        self._summary_label.setWordWrap(True)
        self._summary_label.setObjectName("mutedLabel")
        layout.addWidget(self._summary_label)

    @property
    def is_busy(self) -> bool:
        """Return True while the panel is displaying an indeterminate loading state."""
        return self._is_busy

    def _on_spinner_tick(self) -> None:
        self._spinner_index = (self._spinner_index + 1) % len(_SPINNER_FRAMES)
        frame = _SPINNER_FRAMES[self._spinner_index]
        self._progress_meta.setText(f"{frame} {self._busy_message}")

    def set_busy(self, message: str) -> None:
        """Switch the progress bar into an animated indeterminate loading state."""
        self._is_busy = True
        self._busy_message = message
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setTextVisible(False)
        self._progress_meta.setObjectName("")
        self._progress_meta.setStyleSheet("")
        frame = _SPINNER_FRAMES[self._spinner_index]
        self._progress_meta.setText(f"{frame} {message}")
        if not self._spinner_timer.isActive():
            self._spinner_timer.start()

    def clear_busy(self, message: str = "En espera.") -> None:
        """Exit indeterminate loading mode and restore a resting progress bar."""
        self._spinner_timer.stop()
        self._is_busy = False
        self._busy_message = ""
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setTextVisible(True)
        self._progress_meta.setObjectName("mutedLabel")
        self._progress_meta.setStyleSheet("")
        self._progress_meta.setText(message)

    def set_action_states(self, *, can_start: bool, can_cancel: bool) -> None:
        """Update start and cancel button availability."""
        self._start_btn.setEnabled(can_start)
        self._cancel_btn.setEnabled(can_cancel)

    def reset_progress(self) -> None:
        """Show immediate indeterminate loading before starting a new remux."""
        self.set_busy("Preparando remux e iniciando FFmpeg...")
        self._open_folder_btn.setEnabled(False)
        self._summary_label.setStyleSheet("color: #3b82f6; font-weight: 600;")
        self._summary_label.setText("Procesando remux en curso...")

    def update_progress(self, progress: RemuxProgress) -> None:
        """Render an incoming FFmpeg progress snapshot or validating indicator."""
        if progress.status_text == "validating":
            self.set_busy("Validando integridad del archivo MKV generado...")
            return

        if (
            progress.out_time_seconds <= 0
            and progress.percent <= 0
            and progress.status_text != "end"
        ):
            self.set_busy("Iniciando FFmpeg y leyendo archivos fuente...")
            return

        self._spinner_timer.stop()
        self._is_busy = False
        self._busy_message = ""
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setTextVisible(True)
        value = int(round(max(0.0, min(100.0, progress.percent))))
        self._progress_bar.setValue(value)
        speed = f" | Velocidad: {progress.speed}" if progress.speed else ""
        self._progress_meta.setObjectName("mutedLabel")
        self._progress_meta.setStyleSheet("")
        self._progress_meta.setText(
            f"Tiempo: {progress.out_time_seconds:.1f} s ({progress.percent:.1f} %){speed}"
        )

    def append_log(self, level: str, message: str) -> None:
        """Append one formatted line to the activity console."""
        self._log_console.appendPlainText(f"[{level}] {message}")

    def show_result(self, result: RemuxResult) -> None:
        """Display the final remux and validation summary."""
        self._spinner_timer.stop()
        self._is_busy = False
        self._busy_message = ""
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setTextVisible(True)
        self._progress_meta.setObjectName("mutedLabel")
        self._progress_meta.setStyleSheet("")
        if result.status == JobStatus.COMPLETED and result.output_path is not None:
            self._progress_bar.setValue(100)
            self._progress_meta.setText(
                f"Completado en {result.processing_duration_sec:.2f} s"
            )
            self._last_output_dir = result.output_path.parent
            self._open_folder_btn.setEnabled(True)

            val_info = ""
            if result.validation_report is not None:
                val_info = f" | Validación: {result.validation_report.summary_message}"
            self._summary_label.setStyleSheet("color: #16a34a; font-weight: 600;")
            self._summary_label.setText(
                f"Resultado exitoso: {result.output_path} "
                f"({result.processing_duration_sec:.2f} s){val_info}"
            )
        elif result.status == JobStatus.CANCELLED:
            self._progress_bar.setValue(0)
            self._progress_meta.setText("Cancelado por el usuario.")
            self._open_folder_btn.setEnabled(False)
            self._summary_label.setStyleSheet("color: #d97706; font-weight: 600;")
            self._summary_label.setText(
                "Operación cancelada de forma controlada. Temporales eliminados."
            )
        else:
            self._progress_meta.setText("Finalizado con errores.")
            self._open_folder_btn.setEnabled(result.temp_path_preserved is not None)
            if result.temp_path_preserved is not None:
                self._last_output_dir = result.temp_path_preserved.parent
            details = "; ".join(result.errors) or "Error desconocido."
            temp_note = (
                f"\nArchivo temporal conservado para diagnóstico: {result.temp_path_preserved}"
                if result.temp_path_preserved is not None
                else ""
            )
            self._summary_label.setStyleSheet("color: #dc2626; font-weight: 600;")
            self._summary_label.setText(f"Error: {details}{temp_note}")

    def _clear_log(self) -> None:
        self._log_console.clear()

    def _open_output_folder(self) -> None:
        if self._last_output_dir is not None and self._last_output_dir.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_output_dir)))


class BinarySettingsDialog(QDialog):
    """Modal dialog for configuring optional custom FFmpeg and FFprobe paths."""

    def __init__(
        self,
        ffmpeg_path: str,
        ffprobe_path: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Configurar FFmpeg y FFprobe")
        self.setMinimumWidth(540)

        layout = QVBoxLayout(self)
        info = QLabel(
            "Deje los campos vacíos para usar detección automática "
            "(carpeta ./bin/ junto al ejecutable o PATH del sistema)."
        )
        info.setWordWrap(True)
        info.setObjectName("mutedLabel")
        layout.addWidget(info)

        grid = QGridLayout()
        grid.addWidget(QLabel("Ruta de FFmpeg:"), 0, 0)
        self._ffmpeg_edit = QLineEdit(ffmpeg_path)
        grid.addWidget(self._ffmpeg_edit, 0, 1)
        ffmpeg_btn = QPushButton("Examinar...")
        ffmpeg_btn.clicked.connect(lambda: self._browse(self._ffmpeg_edit, "ffmpeg"))
        grid.addWidget(ffmpeg_btn, 0, 2)

        grid.addWidget(QLabel("Ruta de FFprobe:"), 1, 0)
        self._ffprobe_edit = QLineEdit(ffprobe_path)
        grid.addWidget(self._ffprobe_edit, 1, 1)
        ffprobe_btn = QPushButton("Examinar...")
        ffprobe_btn.clicked.connect(lambda: self._browse(self._ffprobe_edit, "ffprobe"))
        grid.addWidget(ffprobe_btn, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        auto_btn = QPushButton("Usar detección automática")
        auto_btn.clicked.connect(self._clear_paths)
        layout.addWidget(auto_btn)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def ffmpeg_path(self) -> str:
        """Return the edited FFmpeg path."""
        return self._ffmpeg_edit.text().strip()

    @property
    def ffprobe_path(self) -> str:
        """Return the edited FFprobe path."""
        return self._ffprobe_edit.text().strip()

    def _clear_paths(self) -> None:
        self._ffmpeg_edit.clear()
        self._ffprobe_edit.clear()

    def _browse(self, target: QLineEdit, name: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"Seleccionar ejecutable {name}",
            target.text().strip(),
            "Ejecutables (*.exe);;Todos los archivos (*.*)",
        )
        if path:
            target.setText(path)
