"""Domain model representing an application update check result."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class UpdateInfo:
    """Metadata describing the current and latest GitHub Release."""

    current_version: str
    latest_version: str
    tag_name: str
    release_name: str
    release_notes: str
    html_url: str
    asset_name: str | None = None
    download_url: str | None = None
    asset_size_bytes: int | None = None
    sha256_expected: str | None = None
    is_update_available: bool = False
    install_mode: str = "source"
