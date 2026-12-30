"""Dialog displaying available application updates, release notes, and download progress."""

from __future__ import annotations

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from models.update_info import UpdateInfo


def _format_bytes(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


class UpdateDialog(QDialog):
    """Modal dialog for reviewing, downloading, skipping, or opening a GitHub Release."""

    download_requested = Signal(object)
    cancel_download_requested = Signal()
    skip_version_requested = Signal(str)

    def __init__(self, update_info: UpdateInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._info = update_info
        self._downloading = False

        self.setWindowTitle(f"Actualización disponible — v{update_info.latest_version}")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel(
            f"Nueva versión disponible: v{update_info.current_version} → v{update_info.latest_version}"
        )
        title.setStyleSheet("font-size: 15px; font-weight: 700;")
        layout.addWidget(title)

        if update_info.asset_name:
            size_text = (
                f" ({_format_bytes(update_info.asset_size_bytes)})"
                if update_info.asset_size_bytes
                else ""
            )
            asset_label = QLabel(f"Archivo: {update_info.asset_name}{size_text}")
            asset_label.setObjectName("mutedLabel")
            asset_label.setWordWrap(True)
            layout.addWidget(asset_label)

        notes_label = QLabel("Notas de la versión:")
        notes_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(notes_label)

        self._notes_view = QPlainTextEdit()
        self._notes_view.setReadOnly(True)
        self._notes_view.setMinimumHeight(160)
        self._notes_view.setPlainText(
            update_info.release_notes or "Sin notas de versión adicionales."
        )
        layout.addWidget(self._notes_view)

        self._status_label = QLabel("")
        self._status_label.setObjectName("mutedLabel")
        self._status_label.setWordWrap(True)
        self._status_label.setVisible(False)
        layout.addWidget(self._status_label)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(False)
        layout.addWidget(self._progress_bar)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self._github_btn = QPushButton("Abrir en GitHub")
        self._github_btn.clicked.connect(self._open_github)
        btn_row.addWidget(self._github_btn)

        self._skip_btn = QPushButton("Omitir esta versión")
        self._skip_btn.clicked.connect(self._on_skip_clicked)
        btn_row.addWidget(self._skip_btn)

        btn_row.addStretch(1)

        self._later_btn = QPushButton("Más tarde")
        self._later_btn.clicked.connect(self._on_later_or_cancel)
        btn_row.addWidget(self._later_btn)

        primary_text = (
            "Actualizar ahora"
            if update_info.install_mode in {"onefile", "onedir"}
            else "Descargar ejecutable"
        )
        self._update_btn = QPushButton(primary_text)
        self._update_btn.setObjectName("primaryButton")
        self._update_btn.setEnabled(bool(update_info.download_url))
        self._update_btn.clicked.connect(self._on_download_clicked)
        btn_row.addWidget(self._update_btn)

        layout.addLayout(btn_row)

    @property
    def is_downloading(self) -> bool:
        """Return True while a release asset download is active."""
        return self._downloading

    def set_download_progress(self, downloaded: int, total: int) -> None:
        """Update progress bar and downloaded size label."""
        self._progress_bar.setVisible(True)
        self._status_label.setVisible(True)
        if total > 0:
            percent = int(round(max(0.0, min(100.0, (downloaded / total) * 100.0))))
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(percent)
            self._status_label.setText(
                f"Descargando: {_format_bytes(downloaded)} / {_format_bytes(total)} ({percent} %)"
            )
            if downloaded >= total:
                self._progress_bar.setRange(0, 0)
                self._status_label.setText("Verificando integridad SHA-256...")
        else:
            self._progress_bar.setRange(0, 0)
            self._status_label.setText(f"Descargando: {_format_bytes(downloaded)}...")

    def set_download_error(self, message: str) -> None:
        """Restore controls and show a download error message."""
        self._downloading = False
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(False)
        self._status_label.setVisible(True)
        self._status_label.setStyleSheet("color: #dc2626; font-weight: 600;")
        self._status_label.setText(f"Error: {message}")
        self._update_btn.setEnabled(bool(self._info.download_url))
        self._skip_btn.setEnabled(True)
        self._later_btn.setText("Cerrar")

    def set_download_cancelled(self) -> None:
        """Restore controls after user-initiated download cancellation."""
        self._downloading = False
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(False)
        self._status_label.setVisible(True)
        self._status_label.setStyleSheet("")
        self._status_label.setObjectName("mutedLabel")
        self._status_label.setText("Descarga cancelada.")
        self._update_btn.setEnabled(bool(self._info.download_url))
        self._skip_btn.setEnabled(True)
        self._later_btn.setText("Más tarde")

    def set_installing(self) -> None:
        """Show final indeterminate indicator before closing to apply the update."""
        self._downloading = False
        self._progress_bar.setVisible(True)
        self._progress_bar.setRange(0, 0)
        self._status_label.setVisible(True)
        self._status_label.setStyleSheet("")
        self._status_label.setText("Aplicando actualización y reiniciando...")
        self._update_btn.setEnabled(False)
        self._skip_btn.setEnabled(False)
        self._later_btn.setEnabled(False)

    def _open_github(self) -> None:
        if self._info.html_url:
            QDesktopServices.openUrl(QUrl(self._info.html_url))

    def _on_skip_clicked(self) -> None:
        self.skip_version_requested.emit(self._info.latest_version)
        self.reject()

    def _on_download_clicked(self) -> None:
        self._downloading = True
        self._update_btn.setEnabled(False)
        self._skip_btn.setEnabled(False)
        self._later_btn.setText("Cancelar descarga")
        self._progress_bar.setVisible(True)
        self._progress_bar.setRange(0, 0)
        self._status_label.setVisible(True)
        self._status_label.setStyleSheet("")
        self._status_label.setText("Iniciando descarga...")
        self.download_requested.emit(self._info)

    def _on_later_or_cancel(self) -> None:
        if self._downloading:
            self.cancel_download_requested.emit()
        else:
            self.reject()
