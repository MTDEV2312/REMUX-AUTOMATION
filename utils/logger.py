"""Structured rotating file logging with optional UI callback bridge."""

from __future__ import annotations

import logging
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from utils.file_utils import get_logs_dir

LOGGER_NAME = "remux_automation"
LOG_FILE_NAME = "remux_automation.log"
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"


class CallbackLogHandler(logging.Handler):
    """Forward formatted log records to a callable (for example, a UI log panel)."""

    def __init__(self, callback: Callable[[str, str], None]) -> None:
        super().__init__()
        self._callback = callback

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
            self._callback(record.levelname, message)
        except Exception:
            self.handleError(record)


def setup_logging(
    log_dir: str | Path | None = None,
    level: int = logging.INFO,
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 3,
    ui_callback: Callable[[str, str], None] | None = None,
) -> logging.Logger:
    """Configure the root application logger idempotently."""
    shutdown_logging()

    target_dir = get_logs_dir() if log_dir is None else Path(log_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / LOG_FILE_NAME

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    formatter = logging.Formatter(LOG_FORMAT)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if ui_callback is not None:
        callback_handler = CallbackLogHandler(ui_callback)
        callback_handler.setLevel(level)
        callback_handler.setFormatter(formatter)
        logger.addHandler(callback_handler)

    return logger


def get_logger(module_name: str) -> logging.Logger:
    """Return a namespaced child logger under ``remux_automation``."""
    return logging.getLogger(f"{LOGGER_NAME}.{module_name}")


def shutdown_logging() -> None:
    """Flush, close, and detach all handlers from the application logger."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        try:
            handler.flush()
        finally:
            handler.close()
            logger.removeHandler(handler)
