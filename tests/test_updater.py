"""Unit tests for core/updater.py GitHub Releases auto-updater."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import urllib.error
from pathlib import Path

import pytest

from core.updater import (
    UpdateCancelledError,
    UpdateError,
    UpdateManager,
    build_windows_updater_script,
    detect_install_mode,
    is_newer_version,
    parse_sha256sums,
    parse_version_tuple,
    select_release_asset,
    validate_https_github_url,
)
from models.update_info import UpdateInfo


class _FakeResponse:
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        self._stream = io.BytesIO(payload)
        self.headers = headers or {}

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args) -> None:
        return None


def test_version_parsing_and_comparison() -> None:
    assert parse_version_tuple("v1.2.3") == (1, 2, 3)
    assert is_newer_version("1.2.0", "1.1.0") is True
    assert is_newer_version("v1.1.1", "1.1.0") is True
    assert is_newer_version("1.1.0", "1.1.0") is False
    assert is_newer_version("1.0.9", "1.1.0") is False


def test_detect_install_mode(tmp_path: Path) -> None:
    assert detect_install_mode(frozen=False) == "source"

    onefile_exe = tmp_path / "onefile" / "RemuxAutomation.exe"
    onefile_exe.parent.mkdir(parents=True)
    onefile_exe.write_bytes(b"exe")
    assert detect_install_mode(frozen=True, executable_path=onefile_exe) == "onefile"

    onedir_exe = tmp_path / "onedir" / "RemuxAutomation.exe"
    (onedir_exe.parent / "_internal").mkdir(parents=True)
    onedir_exe.write_bytes(b"exe")
    assert detect_install_mode(frozen=True, executable_path=onedir_exe) == "onedir"


def test_validate_https_github_url() -> None:
    ok_url = "https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/latest"
    assert validate_https_github_url(ok_url) == ok_url
    cdn_url = "https://objects.githubusercontent.com/assets/file.exe"
    assert validate_https_github_url(cdn_url) == cdn_url

    with pytest.raises(UpdateError):
        validate_https_github_url("http://github.com/foo/bar")
    with pytest.raises(UpdateError):
        validate_https_github_url("https://evil.example/file.exe")


def test_parse_sha256sums_and_asset_selection() -> None:
    digest = "a" * 64
    sums = parse_sha256sums(f"{digest}  RemuxAutomation-v1.2.0-win64.exe\ninvalid line\n")
    assert sums == {"RemuxAutomation-v1.2.0-win64.exe": digest}

    assets = [
        {"name": "RemuxAutomation-v1.2.0-win64.exe", "browser_download_url": "https://github.com/a.exe"},
        {"name": "RemuxAutomation-v1.2.0-win64-portable.zip", "browser_download_url": "https://github.com/a.zip"},
        {"name": "SHA256SUMS.txt", "browser_download_url": "https://github.com/sums.txt"},
    ]
    exe_asset, sum_asset = select_release_asset(assets, "onefile")
    assert exe_asset is not None and exe_asset["name"].endswith(".exe")
    assert sum_asset is not None and sum_asset["name"] == "SHA256SUMS.txt"

    zip_asset, _ = select_release_asset(assets, "onedir")
    assert zip_asset is not None and zip_asset["name"].endswith(".zip")


def test_check_for_updates_available_and_checksum() -> None:
    expected_hash = hashlib.sha256(b"binary-bytes").hexdigest()
    release_payload = {
        "tag_name": "v1.2.0",
        "name": "Remux Automation v1.2.0",
        "body": "### Novedades\n- Mejora",
        "html_url": "https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/tag/v1.2.0",
        "assets": [
            {
                "name": "RemuxAutomation-v1.2.0-win64.exe",
                "browser_download_url": "https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/download/v1.2.0/RemuxAutomation-v1.2.0-win64.exe",
                "size": 12,
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/download/v1.2.0/SHA256SUMS.txt",
                "size": 99,
            },
        ],
    }

    def fake_opener(request, timeout=10.0):
        url = request.full_url
        if url.endswith("/releases/latest"):
            return _FakeResponse(json.dumps(release_payload).encode("utf-8"))
        if url.endswith("SHA256SUMS.txt"):
            return _FakeResponse(
                f"{expected_hash}  RemuxAutomation-v1.2.0-win64.exe\n".encode("utf-8")
            )
        raise AssertionError(f"Unexpected URL: {url}")

    manager = UpdateManager(http_opener=fake_opener, install_mode="onefile")
    info = manager.check_for_updates("1.1.0")
    assert info.is_update_available is True
    assert info.latest_version == "1.2.0"
    assert info.sha256_expected == expected_hash
    assert info.asset_name == "RemuxAutomation-v1.2.0-win64.exe"

    same = manager.check_for_updates("1.2.0")
    assert same.is_update_available is False


def test_check_for_updates_handles_404_and_network_error() -> None:
    def opener_404(request, timeout=10.0):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    info = UpdateManager(http_opener=opener_404, install_mode="source").check_for_updates("1.1.0")
    assert info.is_update_available is False
    assert info.latest_version == "1.1.0"

    def opener_down(request, timeout=10.0):
        raise urllib.error.URLError("offline")

    with pytest.raises(UpdateError):
        UpdateManager(http_opener=opener_down, install_mode="source").check_for_updates("1.1.0")


def test_download_update_verifies_sha256_and_cancellation(tmp_path: Path) -> None:
    content = b"remux-updater-payload" * 5
    good_hash = hashlib.sha256(content).hexdigest()
    info = UpdateInfo(
        current_version="1.1.0",
        latest_version="1.2.0",
        tag_name="v1.2.0",
        release_name="v1.2.0",
        release_notes="",
        html_url="https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/tag/v1.2.0",
        asset_name="RemuxAutomation-v1.2.0-win64.exe",
        download_url="https://github.com/MTDEV2312/REMUX-AUTOMATION/releases/download/v1.2.0/RemuxAutomation-v1.2.0-win64.exe",
        asset_size_bytes=len(content),
        sha256_expected=good_hash,
        is_update_available=True,
        install_mode="onefile",
    )

    progress_calls: list[tuple[int, int]] = []
    manager = UpdateManager(
        http_opener=lambda req, timeout=60.0: _FakeResponse(content),
        install_mode="onefile",
    )
    downloaded = manager.download_update(
        info,
        dest_dir=tmp_path,
        progress_callback=lambda got, total: progress_calls.append((got, total)),
    )
    assert downloaded.read_bytes() == content
    assert progress_calls and progress_calls[-1] == (len(content), len(content))

    # Mismatched SHA-256 must fail and remove .part file.
    bad_info = UpdateInfo(**{**info.__dict__, "sha256_expected": "0" * 64})
    bad_dir = tmp_path / "bad"
    with pytest.raises(UpdateError):
        manager.download_update(bad_info, dest_dir=bad_dir)
    assert list(bad_dir.glob("*.part")) == []

    # Cancelled download must raise UpdateCancelledError and clean .part.
    cancel_ev = threading.Event()
    cancel_ev.set()
    cancel_dir = tmp_path / "cancel"
    with pytest.raises(UpdateCancelledError):
        manager.download_update(info, dest_dir=cancel_dir, cancel_event=cancel_ev)
    assert list(cancel_dir.glob("*.part")) == []


def test_build_windows_updater_script_modes(tmp_path: Path) -> None:
    onefile_script = build_windows_updater_script(
        downloaded_path=tmp_path / "new.exe",
        install_mode="onefile",
        current_exe=tmp_path / "RemuxAutomation.exe",
        pid=1234,
    )
    assert ".bak" in onefile_script
    assert "Start-Process -FilePath $target" in onefile_script
    assert "Wait-Process -Id $appPid" in onefile_script

    onedir_script = build_windows_updater_script(
        downloaded_path=tmp_path / "portable.zip",
        install_mode="onedir",
        current_exe=tmp_path / "app" / "RemuxAutomation.exe",
        pid=5678,
    )
    assert "Expand-Archive" in onedir_script
    assert "$_.Name -ieq 'bin'" in onedir_script
    assert "Start-Process -FilePath $targetExe" in onedir_script
