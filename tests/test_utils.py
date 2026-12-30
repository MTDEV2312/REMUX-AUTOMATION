"""Unit tests for Phase 1 foundation utilities (paths, config, history, logging)."""

from __future__ import annotations

import json
import logging
import shutil
from collections import namedtuple
from pathlib import Path

import pytest

from utils import (
    AppConfig,
    BinaryNotFoundError,
    ConfigManager,
    HistoryEntry,
    HistoryManager,
    InsufficientDiskSpaceError,
    MediaFileNotFoundError,
    OutputFileExistsError,
    PathCollisionError,
    PathValidationError,
    atomic_write_json,
    build_temp_output_path,
    check_disk_space,
    get_logger,
    resolve_binary,
    safe_delete_file,
    setup_logging,
    shutdown_logging,
    validate_distinct_inputs,
    validate_input_file,
    validate_output_path,
)

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])


class TestResolveBinaryOptionA:
    """Verify Option A lookup order: ./bin -> configured_path -> PATH."""

    def test_prefers_local_bin_over_configured_and_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        local_bin = tmp_path / "bin" / "ffmpeg.exe"
        local_bin.parent.mkdir(parents=True)
        local_bin.write_bytes(b"local")

        custom_bin = tmp_path / "custom" / "ffmpeg.exe"
        custom_bin.parent.mkdir(parents=True)
        custom_bin.write_bytes(b"custom")

        path_bin = tmp_path / "sys" / "ffmpeg.exe"
        path_bin.parent.mkdir(parents=True)
        path_bin.write_bytes(b"sys")

        monkeypatch.setattr(shutil, "which", lambda name: str(path_bin))

        resolved = resolve_binary(
            "ffmpeg",
            configured_path=custom_bin,
            executable_dir=tmp_path,
        )
        assert resolved == local_bin.resolve()

    def test_prefers_configured_path_over_system_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        custom_bin = tmp_path / "custom" / "ffprobe.exe"
        custom_bin.parent.mkdir(parents=True)
        custom_bin.write_bytes(b"custom")

        path_bin = tmp_path / "sys" / "ffprobe.exe"
        path_bin.parent.mkdir(parents=True)
        path_bin.write_bytes(b"sys")

        monkeypatch.setattr(shutil, "which", lambda name: str(path_bin))

        resolved = resolve_binary(
            "ffprobe",
            configured_path=custom_bin,
            executable_dir=tmp_path,
        )
        assert resolved == custom_bin.resolve()

    def test_invalid_configured_path_raises_explicit_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path_bin = tmp_path / "sys" / "ffmpeg.exe"
        path_bin.parent.mkdir(parents=True)
        path_bin.write_bytes(b"sys")
        monkeypatch.setattr(shutil, "which", lambda name: str(path_bin))

        missing_custom = tmp_path / "nonexistent" / "ffmpeg.exe"
        with pytest.raises(BinaryNotFoundError):
            resolve_binary(
                "ffmpeg",
                configured_path=missing_custom,
                executable_dir=tmp_path,
            )

    def test_falls_back_to_system_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path_bin = tmp_path / "sys" / "ffmpeg.exe"
        path_bin.parent.mkdir(parents=True)
        path_bin.write_bytes(b"sys")
        monkeypatch.setattr(shutil, "which", lambda name: str(path_bin))

        resolved = resolve_binary("ffmpeg", configured_path="", executable_dir=tmp_path)
        assert resolved == path_bin.resolve()

    def test_raises_when_binary_missing_everywhere(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shutil, "which", lambda name: None)

        with pytest.raises(BinaryNotFoundError):
            resolve_binary("ffmpeg", configured_path=None, executable_dir=tmp_path)


class TestInputAndOutputValidation:
    """Validate input checks, collision rules, and overwrite protection."""

    def test_validate_input_file_accepts_non_empty_file(self, tmp_path: Path) -> None:
        media = tmp_path / "movie.mkv"
        media.write_bytes(b"data")
        assert validate_input_file(media) == media.resolve()

    def test_validate_input_file_missing_raises(self, tmp_path: Path) -> None:
        with pytest.raises(MediaFileNotFoundError):
            validate_input_file(tmp_path / "does_not_exist.mkv")

    def test_validate_input_file_empty_raises(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty.mkv"
        empty.write_bytes(b"")
        with pytest.raises(PathValidationError):
            validate_input_file(empty)

    def test_validate_input_file_directory_raises(self, tmp_path: Path) -> None:
        with pytest.raises(PathValidationError):
            validate_input_file(tmp_path)

    def test_validate_distinct_inputs_detects_collision(self, tmp_path: Path) -> None:
        sample = tmp_path / "Movie.mkv"
        sample.write_bytes(b"x")
        with pytest.raises(PathCollisionError):
            validate_distinct_inputs(sample, tmp_path / "movie.mkv")

    def test_validate_output_rejects_collision_with_source(self, tmp_path: Path) -> None:
        src_a = tmp_path / "Primary.mkv"
        src_b = tmp_path / "Secondary.mkv"
        src_a.write_bytes(b"a")
        src_b.write_bytes(b"b")

        with pytest.raises(PathCollisionError):
            validate_output_path(tmp_path / "primary.mkv", source_paths=[src_a, src_b])
        with pytest.raises(PathCollisionError):
            validate_output_path(src_b, source_paths=[src_a, src_b])

    def test_validate_output_blocks_existing_without_overwrite(self, tmp_path: Path) -> None:
        out = tmp_path / "result.mkv"
        out.write_bytes(b"existing")
        with pytest.raises(OutputFileExistsError):
            validate_output_path(out, allow_overwrite=False)

    def test_validate_output_allows_existing_with_overwrite(self, tmp_path: Path) -> None:
        out = tmp_path / "result.mkv"
        out.write_bytes(b"existing")
        assert validate_output_path(out, allow_overwrite=True) == out.resolve()

    def test_validate_output_requires_mkv_extension(self, tmp_path: Path) -> None:
        with pytest.raises(PathValidationError):
            validate_output_path(tmp_path / "result.mp4")

    def test_validate_output_requires_existing_parent_dir(self, tmp_path: Path) -> None:
        with pytest.raises(PathValidationError):
            validate_output_path(tmp_path / "missing_dir" / "result.mkv")


class TestDiskSpaceTempAndAtomicJson:
    """Verify disk space checks, temp naming, atomic JSON, and safe delete."""

    def test_check_disk_space_passes_and_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shutil, "disk_usage", lambda _: DiskUsage(1000, 0, 1050))
        assert check_disk_space(tmp_path, required_bytes=1000, safety_margin=1.05) == 1050

        with pytest.raises(InsufficientDiskSpaceError):
            check_disk_space(tmp_path, required_bytes=1001, safety_margin=1.05)

    def test_build_temp_output_path_is_sibling_tmp_mkv(self, tmp_path: Path) -> None:
        output = tmp_path / "Pelicula.1080p.Dual.mkv"
        temp = build_temp_output_path(output, job_id="abcd1234")
        assert temp.parent == output.parent
        assert temp.name == ".Pelicula.1080p.Dual.abcd1234.tmp.mkv"

    def test_atomic_write_json_preserves_utf8_and_leaves_no_tmp(self, tmp_path: Path) -> None:
        target = tmp_path / "nested" / "data.json"
        payload = {"title": "Español Latino", "count": 2}
        atomic_write_json(target, payload)

        loaded = json.loads(target.read_text(encoding="utf-8"))
        assert loaded == payload
        tmp_leftovers = list(target.parent.glob("*.tmp"))
        assert tmp_leftovers == []

    def test_safe_delete_file(self, tmp_path: Path) -> None:
        target = tmp_path / "scratch.tmp"
        target.write_bytes(b"123")
        assert safe_delete_file(target) is True
        assert not target.exists()
        assert safe_delete_file(target) is False
        assert safe_delete_file(None) is False


class TestConfigManager:
    """Verify defaults, round-trip persistence, sanitization, and corrupt recovery."""

    def test_missing_file_returns_defaults(self, tmp_path: Path) -> None:
        manager = ConfigManager(tmp_path / "config.json")
        config = manager.load()
        assert config.theme == "dark"
        assert config.default_track_title == "Español Latino"
        assert config.default_track_language == "spa"
        assert config.default_track_is_default is True
        assert config.overwrite_policy == "ask"

    def test_save_and_reload_round_trip(self, tmp_path: Path) -> None:
        manager = ConfigManager(tmp_path / "config.json")
        cfg = AppConfig(
            last_input_dir="D:/Movies",
            last_output_dir="E:/Remux",
            theme="light",
            default_track_title="Español Latino",
            default_track_language="spa",
            default_track_is_default=False,
            ffmpeg_path="C:/Tools/ffmpeg.exe",
            ffprobe_path="C:/Tools/ffprobe.exe",
            overwrite_policy="never",
        )
        manager.save(cfg)
        reloaded = manager.load()
        assert reloaded == cfg

    def test_corrupt_json_backs_up_and_returns_defaults(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text("{broken json", encoding="utf-8")

        manager = ConfigManager(cfg_path)
        config = manager.load()
        assert config == AppConfig()
        backups = list(tmp_path.glob("config.json.corrupt.*"))
        assert len(backups) == 1

    def test_invalid_values_are_sanitized(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "theme": "neon",
                    "overwrite_policy": "always",
                    "default_track_is_default": "yes",
                    "unknown_extra_key": 42,
                }
            ),
            encoding="utf-8",
        )

        config = ConfigManager(cfg_path).load()
        assert config.theme == "dark"
        assert config.overwrite_policy == "ask"
        assert config.default_track_is_default is True
        assert config.auto_check_updates is True
        assert config.skipped_update_version == ""

    def test_update_preferences_round_trip_and_sanitize(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "config.json"
        manager = ConfigManager(cfg_path)
        cfg = AppConfig(auto_check_updates=False, skipped_update_version="1.2.0")
        manager.save(cfg)

        loaded = manager.load()
        assert loaded.auto_check_updates is False
        assert loaded.skipped_update_version == "1.2.0"

        cfg_path.write_text(
            json.dumps({"auto_check_updates": "invalid", "skipped_update_version": 123}),
            encoding="utf-8",
        )
        sanitized = manager.load()
        assert sanitized.auto_check_updates is True
        assert sanitized.skipped_update_version == ""


class TestHistoryManager:
    """Verify history append, ordering, capping, and corrupt recovery."""

    def _make_entry(self, job_id: str) -> HistoryEntry:
        return HistoryEntry.create(
            job_id=job_id,
            primary_file="D:/Media/A.mkv",
            secondary_file="D:/Media/B.mkv",
            selected_track={
                "stream_index": 1,
                "assigned_title": "Español Latino",
                "assigned_language": "spa",
            },
            output_file=f"D:/Out/{job_id}.mkv",
            status="COMPLETED",
            processing_duration_sec=3.5,
        )

    def test_append_and_get_recent_returns_newest_first(self, tmp_path: Path) -> None:
        manager = HistoryManager(tmp_path / "history.json")
        manager.append(self._make_entry("job1"))
        manager.append(self._make_entry("job2"))
        manager.append(self._make_entry("job3"))

        recent = manager.get_recent(limit=2)
        assert [entry.job_id for entry in recent] == ["job3", "job2"]

    def test_enforces_max_entries_cap(self, tmp_path: Path) -> None:
        manager = HistoryManager(tmp_path / "history.json", max_entries=2)
        manager.append(self._make_entry("job1"))
        manager.append(self._make_entry("job2"))
        manager.append(self._make_entry("job3"))

        loaded = manager.load_entries()
        assert [entry.job_id for entry in loaded] == ["job2", "job3"]

    def test_corrupt_history_backs_up_and_returns_empty(self, tmp_path: Path) -> None:
        hist_path = tmp_path / "history.json"
        hist_path.write_text("not-json", encoding="utf-8")

        manager = HistoryManager(hist_path)
        assert manager.load_entries() == []
        backups = list(tmp_path.glob("history.json.corrupt.*"))
        assert len(backups) == 1

    def test_skips_malformed_individual_entry(self, tmp_path: Path) -> None:
        hist_path = tmp_path / "history.json"
        good = self._make_entry("valid")
        payload = {
            "schema_version": 1,
            "entries": [
                {"bad": "entry"},
                {
                    "timestamp": good.timestamp,
                    "job_id": good.job_id,
                    "primary_file": good.primary_file,
                    "secondary_file": good.secondary_file,
                    "selected_track": good.selected_track,
                    "output_file": good.output_file,
                    "status": good.status,
                    "processing_duration_sec": good.processing_duration_sec,
                    "errors": good.errors,
                },
            ],
        }
        hist_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = HistoryManager(hist_path).load_entries()
        assert [item.job_id for item in loaded] == ["valid"]


class TestLoggingSetup:
    """Verify rotating file logging, UTF-8 output, UI callback, and clean shutdown."""

    def test_setup_writes_utf8_fires_callback_and_shuts_down(self, tmp_path: Path) -> None:
        captured: list[tuple[str, str]] = []

        def on_log(level: str, formatted: str) -> None:
            captured.append((level, formatted))

        setup_logging(log_dir=tmp_path, level=logging.INFO, ui_callback=on_log)
        try:
            log = get_logger("test_unit")
            log.info("Track configured: Español Latino")
        finally:
            shutdown_logging()

        log_file = tmp_path / "remux_automation.log"
        assert log_file.is_file()
        content = log_file.read_text(encoding="utf-8")
        assert "Track configured: Español Latino" in content
        assert len(captured) == 1
        assert captured[0][0] == "INFO"
        assert "Español Latino" in captured[0][1]
