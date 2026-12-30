"""Secondary audio track table and new-track metadata configuration widget."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models.remux_job import AudioCandidate

_COLUMNS = (
    "Índice",
    "Idioma",
    "Nombre",
    "Códec",
    "Canales",
    "Frecuencia",
    "Duración",
    "Disposición",
)


def _format_duration_short(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "-"
    total_sec = int(round(seconds))
    hours, remainder = divmod(total_sec, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _format_language(candidate: AudioCandidate) -> str:
    if candidate.language_display == "Unspecified":
        return "Sin especificar"
    return candidate.language_display


class TrackSelectorWidget(QGroupBox):
    """Display secondary audio tracks and require explicit manual selection."""

    track_selected = Signal(object)
    metadata_changed = Signal(str, str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("3. Selección manual de pista de audio secundaria", parent)
        self._candidates: list[AudioCandidate] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        self._hint_label = QLabel(
            "Cargue un archivo secundario para visualizar sus pistas de audio. "
            "No se asume automáticamente que 'spa' sea español latino."
        )
        self._hint_label.setObjectName("mutedLabel")
        self._hint_label.setWordWrap(True)
        layout.addWidget(self._hint_label)

        self._table = QTableWidget(0, len(_COLUMNS))
        self._table.setHorizontalHeaderLabels(list(_COLUMNS))
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.setMinimumHeight(130)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self._table)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(12)

        meta_row.addWidget(QLabel("Nombre de la pista:"))
        self._title_edit = QLineEdit("Español Latino")
        self._title_edit.setPlaceholderText("Español Latino")
        self._title_edit.textEdited.connect(self._emit_metadata)
        meta_row.addWidget(self._title_edit, 2)

        meta_row.addWidget(QLabel("Idioma (ISO 639-2):"))
        self._lang_edit = QLineEdit("spa")
        self._lang_edit.setMaxLength(3)
        self._lang_edit.setFixedWidth(72)
        self._lang_edit.setPlaceholderText("spa")
        self._lang_edit.textEdited.connect(self._emit_metadata)
        meta_row.addWidget(self._lang_edit)

        self._default_checkbox = QCheckBox("Pista predeterminada")
        self._default_checkbox.setChecked(True)
        self._default_checkbox.toggled.connect(self._emit_metadata)
        meta_row.addWidget(self._default_checkbox)

        layout.addLayout(meta_row)

    def set_metadata_defaults(self, title: str, language: str, is_default: bool) -> None:
        """Initialize metadata fields without emitting redundant change signals."""
        self._title_edit.blockSignals(True)
        self._lang_edit.blockSignals(True)
        self._default_checkbox.blockSignals(True)
        self._title_edit.setText(title)
        self._lang_edit.setText(language)
        self._default_checkbox.setChecked(is_default)
        self._title_edit.blockSignals(False)
        self._lang_edit.blockSignals(False)
        self._default_checkbox.blockSignals(False)

    def set_candidates(self, candidates: list[AudioCandidate]) -> None:
        """Populate candidate table without auto-selecting any track."""
        self._candidates = list(candidates)
        self._table.blockSignals(True)
        self._table.clearSelection()
        self._table.setRowCount(len(self._candidates))

        for row, cand in enumerate(self._candidates):
            channels = (
                f"{cand.channels} ({cand.channel_layout})"
                if cand.channels and cand.channel_layout
                else (str(cand.channels) if cand.channels else "-")
            )
            sample_rate = f"{cand.sample_rate} Hz" if cand.sample_rate else "-"
            dispositions = ", ".join(cand.dispositions) if cand.dispositions else "-"
            values = (
                str(cand.stream_index),
                _format_language(cand),
                cand.title or "-",
                cand.codec_name.upper(),
                channels,
                sample_rate,
                _format_duration_short(cand.duration_seconds),
                dispositions,
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, cand.stream_index)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row, col, item)

        self._table.blockSignals(False)
        if not self._candidates:
            self._hint_label.setText("No hay pistas de audio cargadas.")
        else:
            self._hint_label.setText(
                f"Se encontraron {len(self._candidates)} pista(s). "
                "Seleccione manualmente la fila de audio que desea incorporar."
            )

    def set_controls_enabled(self, enabled: bool) -> None:
        """Enable or disable selection and metadata inputs during processing."""
        self._table.setEnabled(enabled)
        self._title_edit.setEnabled(enabled)
        self._lang_edit.setEnabled(enabled)
        self._default_checkbox.setEnabled(enabled)

    def _on_selection_changed(self) -> None:
        selected_rows = self._table.selectionModel().selectedRows()
        if not selected_rows:
            self.track_selected.emit(None)
            return
        row = selected_rows[0].row()
        item = self._table.item(row, 0)
        stream_index = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self.track_selected.emit(stream_index)

    def _emit_metadata(self, *_args) -> None:
        self.metadata_changed.emit(
            self._title_edit.text(),
            self._lang_edit.text(),
            self._default_checkbox.isChecked(),
        )
