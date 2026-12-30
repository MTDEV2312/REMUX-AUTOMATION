"""Dark-themed startup splash screen displayed while the desktop window loads."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSplashScreen

from app.state import APP_NAME, APP_VERSION


def create_startup_splash(icon_path: Path | None = None) -> QSplashScreen:
    """Build and return the startup ``QSplashScreen`` with immediate loading copy."""
    width, height = 440, 200
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Dark card background and subtle border.
    painter.setBrush(QColor("#0f141e"))
    painter.setPen(QPen(QColor("#2d3a52"), 2))
    painter.drawRoundedRect(1, 1, width - 2, height - 2, 12, 12)

    # Top accent bar.
    painter.setBrush(QColor("#2563eb"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, width - 4, 6, 3, 3)

    text_left = 28
    if icon_path is not None and icon_path.is_file():
        icon_pixmap = QPixmap(str(icon_path))
        if not icon_pixmap.isNull():
            scaled = icon_pixmap.scaled(
                56,
                56,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(28, 48, scaled)
            text_left = 100

    title_font = QFont("Segoe UI", 18, QFont.Weight.Bold)
    painter.setFont(title_font)
    painter.setPen(QColor("#f8fafc"))
    painter.drawText(
        QRect(text_left, 44, width - text_left - 24, 34),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        f"{APP_NAME} v{APP_VERSION}",
    )

    subtitle_font = QFont("Segoe UI", 11)
    painter.setFont(subtitle_font)
    painter.setPen(QColor("#94a3b8"))
    painter.drawText(
        QRect(text_left, 80, width - text_left - 24, 24),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        "Remux MKV sin recodificar",
    )

    painter.end()

    splash = QSplashScreen(pixmap, Qt.WindowType.WindowStaysOnTopHint)
    splash.setFont(QFont("Segoe UI", 10))
    splash.showMessage(
        "Iniciando aplicación...",
        Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
        QColor("#cbd5e1"),
    )
    return splash
