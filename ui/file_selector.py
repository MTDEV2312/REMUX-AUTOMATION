"""Input source and destination MKV selector widgets."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

MEDIA_FILE_FILTER = (
    "Archivos multimedia (*.mkv *.mp4 *.avi *.mov *.m4v *.mka *.ts *.webm);;"
    "Todos los archivos (*.*)"
)


class FileSelectorWidget(QGroupBox):
    """Selectors for primary 1080p video file and secondary audio source file."""

    primary_selected = Signal(str)
    secondary_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("1. Selección de archivos fuente", parent)
        self._last_dir = ""

        layout = QGridLayout(self)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)

        layout.addWidget(QLabel("Archivo principal (1080p / Video):"), 0, 0)
        self._primary_edit = QLineEdit()
        self._primary_edit.setReadOnly(True)
        self._primary_edit.setPlaceholderText("Seleccione el archivo de video de alta resolución...")
        layout.addWidget(self._primary_edit, 0, 1)

        self._primary_btn = QPushButton("Seleccionar...")
        self._primary_btn.clicked.connect(self._browse_primary)
        layout.addWidget(self._primary_btn, 0, 2)

        layout.addWidget(QLabel("Archivo secundario (Audio Latino):"), 1, 0)
        self._secondary_edit = QLineEdit()
        self._secondary_edit.setReadOnly(True)
        self._secondary_edit.setPlaceholderText("Seleccione el archivo que contiene el audio a incorporar...")
        layout.addWidget(self._secondary_edit, 1, 1)

        self._secondary_btn = QPushButton("Seleccionar...")
        self._secondary_btn.clicked.connect(self._browse_secondary)
        layout.addWidget(self._secondary_btn, 1, 2)

        layout.setColumnStretch(1, 1)

    def set_last_dir(self, directory: str) -> None:
        """Set default directory used by file open dialogs."""
        self._last_dir = directory

    def set_primary_path(self, path: str) -> None:
        """Update displayed primary file path."""
        self._primary_edit.setText(path)

    def set_secondary_path(self, path: str) -> None:
        """Update displayed secondary file path."""
        self._secondary_edit.setText(path)

    def set_controls_enabled(self, enabled: bool) -> None:
        """Enable or disable browse buttons during active processing."""
        self._primary_btn.setEnabled(enabled)
        self._secondary_btn.setEnabled(enabled)

    def _browse_primary(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleccionar archivo principal (1080p)",
            self._last_dir,
            MEDIA_FILE_FILTER,
        )
        if path:
            self._last_dir = str(Path(path).parent)
            self._primary_edit.setText(path)
            self.primary_selected.emit(path)

    def _browse_secondary(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleccionar archivo secundario (audio)",
            self._last_dir,
            MEDIA_FILE_FILTER,
        )
        if path:
            self._last_dir = str(Path(path).parent)
            self._secondary_edit.setText(path)
            self.secondary_selected.emit(path)


class OutputSelectorWidget(QGroupBox):
    """Controls for output directory and target MKV file name."""

    output_changed = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("5. Destino de salida (MKV)", parent)

        layout = QGridLayout(self)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)

        layout.addWidget(QLabel("Carpeta de destino:"), 0, 0)
        self._dir_edit = QLineEdit()
        self._dir_edit.setPlaceholderText("Seleccione la carpeta donde se guardará el archivo final...")
        self._dir_edit.editingFinished.connect(self._emit_change)
        layout.addWidget(self._dir_edit, 0, 1)

        self._dir_btn = QPushButton("Elegir carpeta...")
        self._dir_btn.clicked.connect(self._browse_dir)
        layout.addWidget(self._dir_btn, 0, 2)

        layout.addWidget(QLabel("Nombre del archivo (.mkv):"), 1, 0)
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("Pelicula.1080p.Dual.mkv")
        self._name_edit.editingFinished.connect(self._emit_change)
        self._name_edit.textEdited.connect(self._emit_change)
        layout.addWidget(self._name_edit, 1, 1, 1, 2)

        layout.setColumnStretch(1, 1)

    def set_output(self, output_dir: str, filename: str) -> None:
        """Update fields programmatically without triggering feedback loops."""
        self._dir_edit.blockSignals(True)
        self._name_edit.blockSignals(True)
        self._dir_edit.setText(output_dir)
        self._name_edit.setText(filename)
        self._dir_edit.blockSignals(False)
        self._name_edit.blockSignals(False)

    def set_controls_enabled(self, enabled: bool) -> None:
        """Enable or disable destination editing during processing."""
        self._dir_edit.setEnabled(enabled)
        self._dir_btn.setEnabled(enabled)
        self._name_edit.setEnabled(enabled)

    def _browse_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Seleccionar carpeta de destino",
            self._dir_edit.text().strip(),
        )
        if selected:
            self._dir_edit.setText(selected)
            self._emit_change()

    def _emit_change(self) -> None:
        self.output_changed.emit(self._dir_edit.text().strip(), self._name_edit.text().strip())
