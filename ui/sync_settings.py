"""Synchronization diagnostic readout and manual millisecond offset control."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from models.remux_job import SyncAssessment, SyncSeverity
from ui.styles import SYNC_SEVERITY_COLORS


class SyncSettingsWidget(QGroupBox):
    """Display temporal comparison warnings and configure manual offset in ms."""

    offset_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("4. Sincronización de audio", parent)

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        self._status_label = QLabel("Sin evaluación temporal todavía.")
        self._status_label.setWordWrap(True)
        self._status_label.setObjectName("mutedLabel")
        layout.addWidget(self._status_label)

        self._details_label = QLabel("")
        self._details_label.setWordWrap(True)
        self._details_label.setObjectName("mutedLabel")
        self._details_label.setVisible(False)
        layout.addWidget(self._details_label)

        controls_row = QHBoxLayout()
        controls_row.setSpacing(10)

        controls_row.addWidget(QLabel("Ajuste manual de sincronización:"))
        self._offset_spin = QSpinBox()
        self._offset_spin.setRange(-600_000, 600_000)
        self._offset_spin.setSingleStep(50)
        self._offset_spin.setSuffix(" ms")
        self._offset_spin.setFixedWidth(130)
        self._offset_spin.valueChanged.connect(self.offset_changed.emit)
        controls_row.addWidget(self._offset_spin)

        self._reset_btn = QPushButton("Restablecer (0 ms)")
        self._reset_btn.clicked.connect(lambda: self._offset_spin.setValue(0))
        controls_row.addWidget(self._reset_btn)

        hint = QLabel(
            "Positivo: retrasa el audio secundario (-itsoffset). "
            "Negativo: adelanta recortando su inicio (-ss)."
        )
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        controls_row.addWidget(hint, 1)

        layout.addLayout(controls_row)

    def update_assessment(self, assessment: SyncAssessment | None) -> None:
        """Render the current ``SyncAssessment`` summary, warnings, and notes."""
        if assessment is None:
            self._status_label.setText(
                "Seleccione ambos archivos y una pista de audio para evaluar la sincronización."
            )
            self._status_label.setStyleSheet("")
            self._status_label.setObjectName("mutedLabel")
            self._details_label.setVisible(False)
            self._details_label.setText("")
            return

        color = SYNC_SEVERITY_COLORS.get(assessment.severity, "#94a3b8")
        delta_text = (
            f"  |  Diferencia: {assessment.effective_delta_sec:+.2f} s"
            if assessment.effective_delta_sec is not None
            and "diferencia" not in assessment.summary.lower()
            else ""
        )
        fps_text = (
            f"  |  FPS: {assessment.primary_fps:.3f} vs {assessment.secondary_fps:.3f}"
            if assessment.primary_fps is not None and assessment.secondary_fps is not None
            else ""
        )
        self._status_label.setObjectName("")
        self._status_label.setStyleSheet(f"color: {color}; font-weight: 600;")
        self._status_label.setText(f"{assessment.summary}{delta_text}{fps_text}")

        detail_lines: list[str] = []
        for warning in assessment.warnings:
            detail_lines.append(f"• Advertencia: {warning}")
        for rec in assessment.recommendations:
            detail_lines.append(f"• Recomendación: {rec}")

        if detail_lines:
            self._details_label.setText("\n".join(detail_lines))
            self._details_label.setVisible(True)
        else:
            self._details_label.setText("")
            self._details_label.setVisible(False)

    def set_controls_enabled(self, enabled: bool) -> None:
        """Enable or disable offset controls during active processing."""
        self._offset_spin.setEnabled(enabled)
        self._reset_btn.setEnabled(enabled)
