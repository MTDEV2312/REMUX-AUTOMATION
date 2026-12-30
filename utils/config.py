"""Atomic JSON configuration persistence for Remux Automation."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from utils.file_utils import atomic_write_json, get_app_data_dir
from utils.logger import get_logger

logger = get_logger("config")

CONFIG_FILE_NAME = "config.json"
CONFIG_SCHEMA_VERSION = 1
VALID_THEMES = frozenset({"dark", "light"})
VALID_OVERWRITE_POLICIES = frozenset({"ask", "never", "overwrite"})


@dataclass
class AppConfig:
    """User preferences persisted in ``config.json``."""

    schema_version: int = CONFIG_SCHEMA_VERSION
    last_input_dir: str = ""
    last_output_dir: str = ""
    theme: str = "dark"
    default_track_title: str = "Español Latino"
    default_track_language: str = "spa"
    default_track_is_default: bool = True
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    overwrite_policy: str = "ask"
    auto_check_updates: bool = True
    skipped_update_version: str = ""


def _sanitize_str(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        return value
    return fallback


def _backup_corrupt_file(path: Path) -> Path | None:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = path.with_name(f"{path.name}.corrupt.{timestamp}")
    try:
        os.replace(path, backup_path)
        return backup_path
    except OSError as exc:
        logger.warning("Failed to back up corrupt file '%s': %s", path, exc)
        return None


class ConfigManager:
    """Load and save ``AppConfig`` safely using atomic JSON writes."""

    def __init__(self, config_path: str | Path | None = None) -> None:
        if config_path is None:
            self._path = get_app_data_dir() / CONFIG_FILE_NAME
        else:
            self._path = Path(config_path)

    @property
    def path(self) -> Path:
        """Return the resolved configuration file path."""
        return self._path

    def load(self) -> AppConfig:
        """Load configuration from disk, recovering gracefully on missing/corrupt data."""
        defaults = AppConfig()
        if not self._path.exists():
            return defaults

        try:
            with self._path.open("r", encoding="utf-8") as handle:
                raw_data = json.load(handle)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            logger.warning(
                "Could not read configuration file '%s' (%s). Backing up and using defaults.",
                self._path,
                exc,
            )
            _backup_corrupt_file(self._path)
            return defaults

        if not isinstance(raw_data, dict):
            logger.warning(
                "Configuration file '%s' does not contain a JSON object. "
                "Backing up and using defaults.",
                self._path,
            )
            _backup_corrupt_file(self._path)
            return defaults

        theme = _sanitize_str(raw_data.get("theme"), defaults.theme).lower()
        if theme not in VALID_THEMES:
            logger.warning("Invalid theme '%s' in config; falling back to '%s'.", theme, defaults.theme)
            theme = defaults.theme

        overwrite_policy = _sanitize_str(
            raw_data.get("overwrite_policy"), defaults.overwrite_policy
        ).lower()
        if overwrite_policy not in VALID_OVERWRITE_POLICIES:
            logger.warning(
                "Invalid overwrite_policy '%s' in config; falling back to '%s'.",
                overwrite_policy,
                defaults.overwrite_policy,
            )
            overwrite_policy = defaults.overwrite_policy

        default_is_default = raw_data.get(
            "default_track_is_default", defaults.default_track_is_default
        )
        if not isinstance(default_is_default, bool):
            default_is_default = defaults.default_track_is_default

        default_title = _sanitize_str(
            raw_data.get("default_track_title"), defaults.default_track_title
        ).strip() or defaults.default_track_title

        default_language = _sanitize_str(
            raw_data.get("default_track_language"), defaults.default_track_language
        ).strip() or defaults.default_track_language

        auto_check_updates = raw_data.get(
            "auto_check_updates", defaults.auto_check_updates
        )
        if not isinstance(auto_check_updates, bool):
            auto_check_updates = defaults.auto_check_updates

        skipped_update_version = _sanitize_str(
            raw_data.get("skipped_update_version"), defaults.skipped_update_version
        ).strip()

        return AppConfig(
            schema_version=CONFIG_SCHEMA_VERSION,
            last_input_dir=_sanitize_str(raw_data.get("last_input_dir"), defaults.last_input_dir),
            last_output_dir=_sanitize_str(raw_data.get("last_output_dir"), defaults.last_output_dir),
            theme=theme,
            default_track_title=default_title,
            default_track_language=default_language,
            default_track_is_default=default_is_default,
            ffmpeg_path=_sanitize_str(raw_data.get("ffmpeg_path"), defaults.ffmpeg_path),
            ffprobe_path=_sanitize_str(raw_data.get("ffprobe_path"), defaults.ffprobe_path),
            overwrite_policy=overwrite_policy,
            auto_check_updates=auto_check_updates,
            skipped_update_version=skipped_update_version,
        )

    def save(self, config: AppConfig) -> None:
        """Persist configuration atomically to disk."""
        payload = asdict(config)
        payload["schema_version"] = CONFIG_SCHEMA_VERSION
        atomic_write_json(self._path, payload)
