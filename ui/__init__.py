"""PySide6 desktop UI components for Remux Automation."""

from ui.file_selector import FileSelectorWidget, OutputSelectorWidget
from ui.main_window import MainWindow
from ui.media_info import MediaInfoWidget
from ui.progress_dialog import BinarySettingsDialog, ProgressPanel
from ui.sync_settings import SyncSettingsWidget
from ui.track_selector import TrackSelectorWidget

__all__ = [
    "BinarySettingsDialog",
    "FileSelectorWidget",
    "MainWindow",
    "MediaInfoWidget",
    "OutputSelectorWidget",
    "ProgressPanel",
    "SyncSettingsWidget",
    "TrackSelectorWidget",
]
