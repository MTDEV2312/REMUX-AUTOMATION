"""Light and dark QSS stylesheets and status badge styles for Remux Automation."""

from __future__ import annotations

from models.remux_job import JobStatus, SyncSeverity

STATE_BADGE_COLORS: dict[JobStatus, tuple[str, str]] = {
    JobStatus.IDLE: ("#475569", "#f8fafc"),
    JobStatus.ANALYZING: ("#0284c7", "#f8fafc"),
    JobStatus.REVIEW_PENDING: ("#d97706", "#0f172a"),
    JobStatus.READY: ("#16a34a", "#f8fafc"),
    JobStatus.PROCESSING: ("#2563eb", "#f8fafc"),
    JobStatus.CANCELLING: ("#ea580c", "#f8fafc"),
    JobStatus.CANCELLED: ("#64748b", "#f8fafc"),
    JobStatus.COMPLETED: ("#15803d", "#f8fafc"),
    JobStatus.ERROR: ("#dc2626", "#f8fafc"),
}

SYNC_SEVERITY_COLORS: dict[SyncSeverity, str] = {
    SyncSeverity.OK: "#16a34a",
    SyncSeverity.INFO: "#0284c7",
    SyncSeverity.WARNING: "#d97706",
    SyncSeverity.CONFIRM_REQUIRED: "#ea580c",
    SyncSeverity.BLOCKED: "#dc2626",
}


def build_badge_style(status: JobStatus) -> str:
    """Return inline QSS style for the lifecycle status pill badge."""
    bg, fg = STATE_BADGE_COLORS.get(status, ("#475569", "#f8fafc"))
    return (
        f"background-color: {bg}; color: {fg}; border-radius: 10px; "
        "padding: 4px 12px; font-weight: 600; font-size: 12px;"
    )


def get_stylesheet(theme: str) -> str:
    """Return the complete QSS stylesheet for ``dark`` or ``light`` theme."""
    if theme == "light":
        bg = "#f4f6fa"
        surface = "#ffffff"
        surface_alt = "#eef2f7"
        border = "#cbd5e1"
        text = "#0f172a"
        text_muted = "#475569"
        accent = "#1d4ed8"
        accent_hover = "#1e40af"
        danger = "#dc2626"
        danger_hover = "#b91c1c"
        selection = "#dbeafe"
        selection_text = "#0f172a"
        console_bg = "#f8fafc"
    else:
        bg = "#0f141e"
        surface = "#171e2b"
        surface_alt = "#1e2738"
        border = "#2d3a52"
        text = "#e2e8f0"
        text_muted = "#94a3b8"
        accent = "#2563eb"
        accent_hover = "#3b82f6"
        danger = "#dc2626"
        danger_hover = "#ef4444"
        selection = "#1e3a5f"
        selection_text = "#f8fafc"
        console_bg = "#0b0f17"

    return f"""
        QMainWindow, QWidget#rootContent, QScrollArea {{
            background-color: {bg};
            color: {text};
            font-family: "Segoe UI", "Inter", sans-serif;
            font-size: 13px;
        }}
        QDialog {{
            background-color: {surface};
            color: {text};
        }}
        QGroupBox {{
            background-color: {surface};
            border: 1px solid {border};
            border-radius: 8px;
            margin-top: 12px;
            padding: 12px;
            padding-top: 18px;
            font-weight: 600;
            color: {text};
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            left: 12px;
            padding: 0 6px;
            color: {text};
        }}
        QLabel {{
            color: {text};
            background-color: transparent;
        }}
        QLabel#subtitleLabel, QLabel#mutedLabel {{
            color: {text_muted};
            font-weight: 400;
            font-size: 12px;
        }}
        QLabel#headerTitle {{
            font-size: 20px;
            font-weight: 700;
            color: {text};
        }}
        QLineEdit, QSpinBox {{
            background-color: {surface_alt};
            color: {text};
            border: 1px solid {border};
            border-radius: 5px;
            padding: 6px 8px;
            selection-background-color: {accent};
            selection-color: #ffffff;
        }}
        QLineEdit:focus, QSpinBox:focus {{
            border: 1px solid {accent};
        }}
        QPushButton {{
            background-color: {surface_alt};
            color: {text};
            border: 1px solid {border};
            border-radius: 6px;
            padding: 6px 14px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            border-color: {accent};
        }}
        QPushButton:disabled {{
            color: {text_muted};
            border-color: {border};
        }}
        QPushButton#primaryButton {{
            background-color: {accent};
            border-color: {accent};
            color: #ffffff;
            padding: 8px 18px;
        }}
        QPushButton#primaryButton:hover {{
            background-color: {accent_hover};
        }}
        QPushButton#primaryButton:disabled {{
            background-color: {border};
            border-color: {border};
            color: {text_muted};
        }}
        QPushButton#dangerButton {{
            background-color: {danger};
            border-color: {danger};
            color: #ffffff;
            padding: 8px 16px;
        }}
        QPushButton#dangerButton:hover {{
            background-color: {danger_hover};
        }}
        QPushButton#dangerButton:disabled {{
            background-color: {surface_alt};
            border-color: {border};
            color: {text_muted};
        }}
        QTableWidget {{
            background-color: {surface_alt};
            alternate-background-color: {surface};
            color: {text};
            border: 1px solid {border};
            border-radius: 5px;
            gridline-color: {border};
            selection-background-color: {selection};
            selection-color: {selection_text};
        }}
        QHeaderView::section {{
            background-color: {surface};
            color: {text};
            border: none;
            border-bottom: 1px solid {border};
            border-right: 1px solid {border};
            padding: 6px;
            font-weight: 600;
        }}
        QProgressBar {{
            background-color: {surface_alt};
            border: 1px solid {border};
            border-radius: 6px;
            text-align: center;
            color: {text};
            min-height: 22px;
        }}
        QProgressBar::chunk {{
            background-color: {accent};
            border-radius: 5px;
        }}
        QPlainTextEdit {{
            background-color: {console_bg};
            color: {text};
            border: 1px solid {border};
            border-radius: 5px;
            font-family: "Consolas", "Cascadia Mono", monospace;
            font-size: 12px;
            padding: 6px;
        }}
        QCheckBox {{
            color: {text};
            spacing: 6px;
        }}
    """
