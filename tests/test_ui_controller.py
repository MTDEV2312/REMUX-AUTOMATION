"""Headless tests for Phase 7 UI architecture, state labels, controller, and QThread flow."""

from __future__ import annotations

import ast
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QSplashScreen

from app import UI_STATE_LABELS, AppController
from models import JobStatus, RemuxProgress, RemuxResult, UpdateInfo
from tests.conftest import MediaFactory
from ui import MainWindow
from ui.progress_dialog import ProgressPanel
from ui.splash import create_startup_splash
from ui.update_dialog import UpdateDialog
from utils import ConfigManager, HistoryManager

_FORBIDDEN_UI_IMPORTS = {
    "subprocess",
    "core",
    "core.ffmpeg_manager",
    "core.ffprobe_manager",
    "core.remux_engine",
    "core.media_analyzer",
    "core.output_validator",
}


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if existing is not None:
        return existing  # type: ignore[return-value]
    return QApplication([])


def _wait_until(app: QApplication, predicate, timeout_sec: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_ui_layer_never_imports_core_or_subprocess() -> None:
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    py_files = sorted(ui_dir.glob("*.py"))
    assert py_files

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in _FORBIDDEN_UI_IMPORTS, (
                        f"Forbidden import '{alias.name}' in {py_file.name}"
                    )
                    assert not alias.name.startswith("core."), (
                        f"Forbidden core import '{alias.name}' in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module not in _FORBIDDEN_UI_IMPORTS, (
                    f"Forbidden import from '{node.module}' in {py_file.name}"
                )
                assert not node.module.startswith("core."), (
                    f"Forbidden core import from '{node.module}' in {py_file.name}"
                )


def test_all_visual_state_labels_are_defined() -> None:
    required_statuses = {
        JobStatus.IDLE,
        JobStatus.ANALYZING,
        JobStatus.REVIEW_PENDING,
        JobStatus.READY,
        JobStatus.PROCESSING,
        JobStatus.CANCELLING,
        JobStatus.CANCELLED,
        JobStatus.COMPLETED,
        JobStatus.ERROR,
    }
    assert required_statuses.issubset(UI_STATE_LABELS.keys())
    for status in required_statuses:
        assert UI_STATE_LABELS[status].strip() != ""


def test_main_window_instantiates_and_persists_theme_toggle(
    qapp: QApplication, tmp_path: Path
) -> None:
    cfg_mgr = ConfigManager(tmp_path / "config.json")
    hist_mgr = HistoryManager(tmp_path / "history.json")
    controller = AppController(config_manager=cfg_mgr, history_manager=hist_mgr)
    window = MainWindow(controller)
    try:
        assert controller.config.theme == "dark"
        window.toggle_theme()
        assert cfg_mgr.load().theme == "light"
        window.toggle_theme()
        assert cfg_mgr.load().theme == "dark"
        assert window._status_badge.text() == "Sin archivo seleccionado"
    finally:
        controller.shutdown()
        window.close()


def test_headless_end_to_end_remux_flow_via_controller_and_window(
    qapp: QApplication, media_factory: MediaFactory, tmp_path: Path
) -> None:
    primary_path = media_factory.make_video(
        "ui_primary.mkv",
        width=1920,
        height=1080,
        duration=1.5,
        audio_specs=[{"codec": "aac", "language": "eng", "default": True}],
    )
    secondary_path = media_factory.make_video(
        "ui_secondary.mkv",
        width=1280,
        height=720,
        duration=1.5,
        audio_specs=[
            {"codec": "aac", "language": "eng", "title": "English"},
            {"codec": "ac3", "language": "spa", "title": "Audio Latino", "channels": 6},
        ],
    )
    out_dir = tmp_path / "ui_out"
    out_dir.mkdir()
    out_name = "ui_result.mkv"
    out_path = out_dir / out_name

    cfg_mgr = ConfigManager(tmp_path / "config.json")
    hist_mgr = HistoryManager(tmp_path / "history.json")
    controller = AppController(config_manager=cfg_mgr, history_manager=hist_mgr)
    window = MainWindow(controller)
    try:
        controller.set_primary_file(primary_path)
        controller.set_secondary_file(secondary_path)
        analyzed = _wait_until(
            qapp,
            lambda: (
                controller.state.primary_media is not None
                and controller.state.secondary_media is not None
                and controller.state.active_analyses == 0
            ),
        )
        assert analyzed is True
        # Must remain REVIEW_PENDING until user explicitly selects secondary audio track.
        assert controller.state.status == JobStatus.REVIEW_PENDING
        assert len(controller.state.audio_candidates) == 2

        chosen_idx = controller.state.audio_candidates[1].stream_index
        controller.set_selected_audio_stream(chosen_idx)
        controller.set_output_destination(out_dir, out_name)
        assert controller.state.status == JobStatus.READY
        assert window._status_badge.text() == "Listo para procesar"

        started = controller.start_remux()
        assert started is True
        assert controller.state.status == JobStatus.PROCESSING

        done = _wait_until(
            qapp,
            lambda: controller.state.status in {JobStatus.COMPLETED, JobStatus.ERROR},
            timeout_sec=30.0,
        )
        assert done is True
        assert controller.state.status == JobStatus.COMPLETED
        assert out_path.is_file()
        assert window._status_badge.text() == "Finalizado"
        assert "Resultado exitoso" in window._progress_panel._summary_label.text()

        entries = hist_mgr.load_entries()
        assert len(entries) == 1
        assert entries[0].status == "COMPLETED"
        assert entries[0].output_file == str(out_path.resolve())
    finally:
        controller.shutdown()
        window.close()


def test_controller_scenario_9_missing_file_sets_error_state(
    qapp: QApplication, tmp_path: Path
) -> None:
    cfg_mgr = ConfigManager(tmp_path / "config.json")
    hist_mgr = HistoryManager(tmp_path / "history.json")
    controller = AppController(config_manager=cfg_mgr, history_manager=hist_mgr)
    errors: list[str] = []
    controller.error_occurred.connect(errors.append)
    try:
        controller.set_primary_file(tmp_path / "does_not_exist.mkv")
        assert controller.state.status == JobStatus.ERROR
        assert len(errors) == 1
    finally:
        controller.shutdown()


def test_controller_scenarios_6_and_10_pre_remux_gates(
    qapp: QApplication, media_factory: MediaFactory, tmp_path: Path
) -> None:
    primary_path = media_factory.make_video("gate_a.mkv", width=640, height=360, duration=1.5)
    secondary_path = media_factory.make_video("gate_b.mkv", width=640, height=360, duration=4.5)
    out_dir = tmp_path / "gate_out"
    out_dir.mkdir()
    existing_out = out_dir / "already_exists.mkv"
    existing_out.write_bytes(b"existing-content")

    cfg_mgr = ConfigManager(tmp_path / "config.json")
    hist_mgr = HistoryManager(tmp_path / "history.json")
    controller = AppController(config_manager=cfg_mgr, history_manager=hist_mgr)
    try:
        controller.set_primary_file(primary_path)
        controller.set_secondary_file(secondary_path)
        analyzed = _wait_until(
            qapp,
            lambda: (
                controller.state.primary_media is not None
                and controller.state.secondary_media is not None
                and controller.state.active_analyses == 0
            ),
        )
        assert analyzed is True
        controller.set_selected_audio_stream(controller.state.audio_candidates[0].stream_index)
        controller.set_output_destination(out_dir, existing_out.name)

        can_start, confirmations, output_exists = controller.check_pre_remux_requirements()
        assert can_start is True
        assert len(confirmations) >= 1
        assert output_exists is True
    finally:
        controller.shutdown()


def test_progress_panel_loading_lifecycle(qapp: QApplication) -> None:
    panel = ProgressPanel()
    try:
        panel.reset_progress()
        assert panel.is_busy is True
        assert panel._progress_bar.minimum() == 0
        assert panel._progress_bar.maximum() == 0

        panel.update_progress(
            RemuxProgress(
                percent=0.0,
                out_time_seconds=0.0,
                total_duration_seconds=22.0,
                status_text="continue",
            )
        )
        assert panel.is_busy is True
        assert panel._progress_bar.minimum() == 0
        assert panel._progress_bar.maximum() == 0

        panel.update_progress(
            RemuxProgress(
                percent=45.0,
                out_time_seconds=10.0,
                total_duration_seconds=22.0,
                speed="50x",
                status_text="continue",
            )
        )
        assert panel.is_busy is False
        assert panel._progress_bar.minimum() == 0
        assert panel._progress_bar.maximum() == 100
        assert panel._progress_bar.value() == 45

        panel.update_progress(
            RemuxProgress(
                percent=100.0,
                out_time_seconds=22.0,
                total_duration_seconds=22.0,
                status_text="validating",
            )
        )
        assert panel.is_busy is True
        assert panel._progress_bar.minimum() == 0
        assert panel._progress_bar.maximum() == 0

        result = RemuxResult(
            job=None,  # type: ignore[arg-type]
            status=JobStatus.CANCELLED,
            output_path=None,
            temp_path_preserved=None,
            processing_duration_sec=1.0,
            command=(),
        )
        panel.show_result(result)
        assert panel.is_busy is False
        assert panel._progress_bar.maximum() == 100
        assert panel._spinner_timer.isActive() is False
    finally:
        panel.close()


def test_startup_splash_creates_and_closes_cleanly(qapp: QApplication) -> None:
    splash = create_startup_splash()
    assert isinstance(splash, QSplashScreen)
    splash.show()
    qapp.processEvents()
    splash.close()


class _StubUpdateManager:
    def __init__(self, info: UpdateInfo) -> None:
        self._info = info
        self.install_mode = info.install_mode

    def check_for_updates(self, current_version: str) -> UpdateInfo:
        return self._info


def test_controller_update_check_and_skip_version(
    qapp: QApplication, tmp_path: Path
) -> None:
    info = UpdateInfo(
        current_version="1.1.0",
        latest_version="1.2.0",
        tag_name="v1.2.0",
        release_name="Remux Automation v1.2.0",
        release_notes="### Novedades\n- Nueva función",
        html_url="https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/tag/v1.2.0",
        asset_name="RemuxAutomation-v1.2.0-win64.exe",
        download_url="https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/download/v1.2.0/RemuxAutomation-v1.2.0-win64.exe",
        asset_size_bytes=1024,
        is_update_available=True,
        install_mode="onefile",
    )
    cfg_mgr = ConfigManager(tmp_path / "config.json")
    hist_mgr = HistoryManager(tmp_path / "history.json")
    controller = AppController(
        config_manager=cfg_mgr,
        history_manager=hist_mgr,
        update_manager=_StubUpdateManager(info),  # type: ignore[arg-type]
    )
    received: list[tuple[UpdateInfo, bool]] = []
    controller.update_available.connect(lambda upd, manual: received.append((upd, manual)))
    try:
        controller.check_for_updates(manual=False)
        assert _wait_until(qapp, lambda: len(received) == 1) is True
        assert received[0][0].latest_version == "1.2.0"

        # Skipping persists version and silences subsequent automatic checks.
        controller.skip_update_version("1.2.0")
        assert cfg_mgr.load().skipped_update_version == "1.2.0"
        received.clear()
        controller.check_for_updates(manual=False)
        assert _wait_until(qapp, lambda: controller._active_update_check_id is None) is True
        assert received == []

        # Manual check overrides skipped version.
        controller.check_for_updates(manual=True)
        assert _wait_until(qapp, lambda: len(received) == 1) is True
        assert received[0][1] is True
    finally:
        controller.shutdown()


def test_update_dialog_progress_and_states(qapp: QApplication) -> None:
    info = UpdateInfo(
        current_version="1.1.0",
        latest_version="1.2.0",
        tag_name="v1.2.0",
        release_name="Remux Automation v1.2.0",
        release_notes="Notas",
        html_url="https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/tag/v1.2.0",
        asset_name="RemuxAutomation-v1.2.0-win64.exe",
        download_url="https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/download/v1.2.0/RemuxAutomation-v1.2.0-win64.exe",
        asset_size_bytes=1000,
        is_update_available=True,
        install_mode="onefile",
    )
    dialog = UpdateDialog(info)
    try:
        dialog.set_download_progress(500, 1000)
        assert dialog._progress_bar.maximum() == 100
        assert dialog._progress_bar.value() == 50

        dialog.set_download_progress(1000, 1000)
        assert dialog._progress_bar.maximum() == 0

        dialog.set_download_error("Fallo de red")
        assert dialog.is_downloading is False
        assert "Fallo de red" in dialog._status_label.text()

        dialog.set_installing()
        assert dialog._progress_bar.maximum() == 0
    finally:
        dialog.close()
