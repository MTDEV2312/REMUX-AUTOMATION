"""Unit tests for scripts/bump_version.py SemVer automation."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "bump_version.py"
_SPEC = importlib.util.spec_from_file_location("bump_version", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
bump_version = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bump_version)


def test_parse_and_compute_semver() -> None:
    assert bump_version.parse_semver("1.2.3") == (1, 2, 3)
    assert bump_version.parse_semver("v1.2.3") == (1, 2, 3)
    assert bump_version.compute_next_version("1.2.3", "patch") == "1.2.4"
    assert bump_version.compute_next_version("1.2.3", "minor") == "1.3.0"
    assert bump_version.compute_next_version("1.2.3", "major") == "2.0.0"

    with pytest.raises(ValueError):
        bump_version.parse_semver("1.2")


def test_detect_bump_from_commits() -> None:
    assert bump_version.detect_bump_from_commits(["docs: update guide", "chore: tidy"]) is None
    assert bump_version.detect_bump_from_commits(["chore(release): bump version to v1.2.0"]) is None
    assert bump_version.detect_bump_from_commits(["fix(sync): handle offset"]) == "patch"
    assert bump_version.detect_bump_from_commits(["perf: speed up scan"]) == "patch"
    assert bump_version.detect_bump_from_commits(["fix: bug", "feat(ui): add updater"]) == "minor"
    assert bump_version.detect_bump_from_commits(["feat!: drop legacy api"]) == "major"
    assert (
        bump_version.detect_bump_from_commits(
            ["feat: new format\n\nBREAKING CHANGE: config schema updated"]
        )
        == "major"
    )


def test_read_write_app_version_round_trip(tmp_path: Path) -> None:
    state_file = tmp_path / "state.py"
    state_file.write_text('APP_NAME = "Remux Automation"\nAPP_VERSION = "1.1.0"\n', encoding="utf-8")

    assert bump_version.read_app_version(state_file) == "1.1.0"
    bump_version.write_app_version(state_file, "1.2.0")
    assert bump_version.read_app_version(state_file) == "1.2.0"


def test_generate_windows_version_info_is_valid_python(tmp_path: Path) -> None:
    out_file = tmp_path / "version_info.txt"
    bump_version.generate_windows_version_info("1.4.2", out_file)
    text = out_file.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(out_file))
    assert tree is not None
    assert "filevers=(1, 4, 2, 0)" in text
    assert "StringStruct('ProductVersion', '1.4.2')" in text


def test_generate_release_notes_groups_commits_in_spanish() -> None:
    notes = bump_version.generate_release_notes(
        [
            "feat(ui): add auto-updater dialog",
            "fix(remux): skip cover art stream",
            "docs: refresh readme",
            "chore(release): bump version to v1.2.0 [skip ci]",
        ],
        "1.2.0",
    )
    assert "## Remux Automation v1.2.0" in notes
    assert "### Novedades" in notes
    assert "### Correcciones" in notes
    assert "### Otros cambios" in notes
    assert "chore(release):" not in notes
    assert "RemuxAutomation-v1.2.0-win64.exe" in notes
    assert "RemuxAutomation-v1.2.0-win64-portable.zip" in notes
