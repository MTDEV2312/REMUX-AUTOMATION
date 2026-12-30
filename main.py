"""Entry point for the Remux Automation Windows desktop application."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app.controller import AppController
from app.state import APP_NAME
from ui.main_window import MainWindow
from utils.config import ConfigManager
from utils.file_utils import get_resource_path
from utils.history import HistoryManager
from utils.logger import setup_logging, shutdown_logging


def _parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--smoke-test", action="store_true")
    return parser.parse_known_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Bootstrap logging, configuration, Qt application, and main window."""
    args, qt_args = _parse_args(sys.argv[1:] if argv is None else argv)

    logger = setup_logging()
    logger.info("Starting %s desktop application.", APP_NAME)

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(APP_NAME)
    icon_path = get_resource_path("resources", "icons", "app_icon.ico")
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    config_manager = ConfigManager()
    history_manager = HistoryManager()
    controller = AppController(
        config_manager=config_manager,
        history_manager=history_manager,
    )
    window = MainWindow(controller)
    window.show()

    if args.smoke_test:
        QTimer.singleShot(250, window.close)

    try:
        return app.exec()
    finally:
        controller.shutdown()
        shutdown_logging()


if __name__ == "__main__":
    raise SystemExit(main())
