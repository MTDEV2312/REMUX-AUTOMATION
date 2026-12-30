"""Entry point for the Remux Automation Windows desktop application."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QApplication

from app.state import APP_NAME
from utils.file_utils import get_resource_path


def _parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--smoke-test", action="store_true")
    return parser.parse_known_args(argv)


def _update_splash(splash, app: QApplication, message: str) -> None:
    if splash is not None:
        splash.showMessage(
            message,
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
            QColor("#cbd5e1"),
        )
        app.processEvents()


def main(argv: list[str] | None = None) -> int:
    """Bootstrap logging, startup splash, configuration, Qt application, and main window."""
    args, qt_args = _parse_args(sys.argv[1:] if argv is None else argv)

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(APP_NAME)
    icon_path = get_resource_path("resources", "icons", "app_icon.ico")
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    splash = None
    if not args.smoke_test:
        from ui.splash import create_startup_splash

        splash = create_startup_splash(icon_path if icon_path.is_file() else None)
        splash.show()
        app.processEvents()

    _update_splash(splash, app, "Cargando módulos...")
    from app.controller import AppController
    from ui.main_window import MainWindow
    from utils.config import ConfigManager
    from utils.history import HistoryManager
    from utils.logger import setup_logging, shutdown_logging

    logger = setup_logging()
    logger.info("Starting %s desktop application.", APP_NAME)

    _update_splash(splash, app, "Inicializando configuración...")
    config_manager = ConfigManager()
    history_manager = HistoryManager()
    controller = AppController(
        config_manager=config_manager,
        history_manager=history_manager,
    )

    _update_splash(splash, app, "Preparando interfaz...")
    window = MainWindow(controller)
    window.show()
    if splash is not None:
        splash.finish(window)

    if args.smoke_test:
        QTimer.singleShot(250, window.close)
    else:
        QTimer.singleShot(1500, lambda: controller.check_for_updates(manual=False))

    try:
        return app.exec()
    finally:
        controller.shutdown()
        shutdown_logging()


if __name__ == "__main__":
    raise SystemExit(main())
