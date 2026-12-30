"""Atomic JSON operation history persistence for Remux Automation."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from utils.file_utils import atomic_write_json, get_app_data_dir
from utils.logger import get_logger

logger = get_logger("history")

HISTORY_FILE_NAME = "history.json"
HISTORY_SCHEMA_VERSION = 1


@dataclass
class HistoryEntry:
    """Single remux operation record stored in ``history.json``."""

    timestamp: str
    job_id: str
    primary_file: str
    secondary_file: str
    selected_track: dict[str, Any]
    output_file: str
    status: str
    processing_duration_sec: float
    errors: list[str] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        *,
        job_id: str,
        primary_file: str,
        secondary_file: str,
        selected_track: dict[str, Any],
        output_file: str,
        status: str,
        processing_duration_sec: float,
        errors: list[str] | None = None,
    ) -> HistoryEntry:
        """Create a history entry stamped with the current local ISO-8601 time."""
        return cls(
            timestamp=datetime.now().astimezone().isoformat(timespec="seconds"),
            job_id=job_id,
            primary_file=primary_file,
            secondary_file=secondary_file,
            selected_track=dict(selected_track),
            output_file=output_file,
            status=status,
            processing_duration_sec=float(processing_duration_sec),
            errors=list(errors) if errors else [],
        )


def _backup_corrupt_file(path: Path) -> Path | None:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = path.with_name(f"{path.name}.corrupt.{timestamp}")
    try:
        os.replace(path, backup_path)
        return backup_path
    except OSError as exc:
        logger.warning("Failed to back up corrupt history file '%s': %s", path, exc)
        return None


def _parse_entry(raw: Any) -> HistoryEntry | None:
    if not isinstance(raw, dict):
        return None
    required_str_fields = (
        "timestamp",
        "job_id",
        "primary_file",
        "secondary_file",
        "output_file",
        "status",
    )
    for key in required_str_fields:
        if not isinstance(raw.get(key), str):
            return None

    selected_track = raw.get("selected_track")
    if not isinstance(selected_track, dict):
        return None

    duration = raw.get("processing_duration_sec")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return None

    errors = raw.get("errors", [])
    if not isinstance(errors, list) or not all(isinstance(item, str) for item in errors):
        return None

    return HistoryEntry(
        timestamp=raw["timestamp"],
        job_id=raw["job_id"],
        primary_file=raw["primary_file"],
        secondary_file=raw["secondary_file"],
        selected_track=selected_track,
        output_file=raw["output_file"],
        status=raw["status"],
        processing_duration_sec=float(duration),
        errors=list(errors),
    )


class HistoryManager:
    """Append-only capped history store persisted atomically as JSON."""

    def __init__(
        self,
        history_path: str | Path | None = None,
        max_entries: int = 500,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1.")
        if history_path is None:
            self._path = get_app_data_dir() / HISTORY_FILE_NAME
        else:
            self._path = Path(history_path)
        self._max_entries = max_entries

    @property
    def path(self) -> Path:
        """Return the resolved history file path."""
        return self._path

    def load_entries(self) -> list[HistoryEntry]:
        """Load all valid history entries in chronological order."""
        if not self._path.exists():
            return []

        try:
            with self._path.open("r", encoding="utf-8") as handle:
                raw_data = json.load(handle)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            logger.warning(
                "Could not read history file '%s' (%s). Backing up and resetting.",
                self._path,
                exc,
            )
            _backup_corrupt_file(self._path)
            return []

        if not isinstance(raw_data, dict) or not isinstance(raw_data.get("entries"), list):
            logger.warning(
                "History file '%s' has an invalid schema. Backing up and resetting.",
                self._path,
            )
            _backup_corrupt_file(self._path)
            return []

        entries: list[HistoryEntry] = []
        for idx, raw_entry in enumerate(raw_data["entries"]):
            parsed = _parse_entry(raw_entry)
            if parsed is None:
                logger.warning("Skipping malformed history entry at index %d.", idx)
                continue
            entries.append(parsed)
        return entries

    def append(self, entry: HistoryEntry) -> None:
        """Append a new entry, enforce ``max_entries``, and write atomically."""
        entries = self.load_entries()
        entries.append(entry)
        if len(entries) > self._max_entries:
            entries = entries[-self._max_entries :]

        payload = {
            "schema_version": HISTORY_SCHEMA_VERSION,
            "entries": [asdict(item) for item in entries],
        }
        atomic_write_json(self._path, payload)

    def get_recent(self, limit: int = 20) -> list[HistoryEntry]:
        """Return up to ``limit`` most recent entries in reverse chronological order."""
        if limit <= 0:
            return []
        entries = self.load_entries()
        return list(reversed(entries[-limit:]))
