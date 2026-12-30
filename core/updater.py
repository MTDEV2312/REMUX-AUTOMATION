"""GitHub Releases auto-update checker, SHA-256 downloader, and Windows self-updater."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from models.update_info import UpdateInfo
from utils.file_utils import RemuxBaseError, get_app_data_dir, safe_delete_file
from utils.logger import get_logger

logger = get_logger("updater")

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_ALLOWED_EXACT_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_CHUNK_SIZE = 65_536
_USER_AGENT = "RemuxAutomation-Updater"


class UpdateError(RemuxBaseError):
    """Raised when checking, downloading, verifying, or applying an update fails."""


class UpdateCancelledError(UpdateError):
    """Raised when an update download is cancelled by the user."""


def parse_version_tuple(version: str) -> tuple[int, int, int]:
    """Parse a SemVer string (with optional leading ``v``) into ``(major, minor, patch)``."""
    match = _SEMVER_RE.match(version.strip())
    if not match:
        raise ValueError(f"Versión SemVer no válida: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def is_newer_version(latest: str, current: str) -> bool:
    """Return True when ``latest`` is strictly greater than ``current``."""
    return parse_version_tuple(latest) > parse_version_tuple(current)


def detect_install_mode(
    frozen: bool | None = None,
    executable_path: Path | None = None,
) -> str:
    """Detect whether the app runs as ``source``, ``onedir``, or ``onefile``."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if not is_frozen:
        return "source"
    exe = Path(sys.executable).resolve() if executable_path is None else Path(executable_path)
    if (exe.parent / "_internal").is_dir():
        return "onedir"
    return "onefile"


def validate_https_github_url(url: str) -> str:
    """Allow only HTTPS URLs hosted on GitHub or ``githubusercontent.com``."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https":
        raise UpdateError(f"URL de actualización no segura (se requiere HTTPS): {url}")
    if host in _ALLOWED_EXACT_HOSTS or host.endswith(".githubusercontent.com"):
        return url.strip()
    raise UpdateError(f"Dominio de actualización no permitido: {host or '<vacío>'}")


def parse_sha256sums(content: str) -> dict[str, str]:
    """Parse a ``SHA256SUMS.txt`` payload into ``{filename: lowercase_sha256}``."""
    sums: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        digest = parts[0].strip().lower()
        name = parts[1].strip().lstrip("*")
        if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
            sums[name] = digest
    return sums


def select_release_asset(
    assets: Sequence[dict[str, Any]],
    install_mode: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Select the best binary asset for ``install_mode`` and optional ``SHA256SUMS.txt``."""
    checksum_asset: dict[str, Any] | None = None
    exe_asset: dict[str, Any] | None = None
    zip_asset: dict[str, Any] | None = None

    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        lower = name.lower()
        if lower == "sha256sums.txt":
            checksum_asset = asset
        elif lower.endswith(".zip") and "win64" in lower:
            zip_asset = asset
        elif lower.endswith(".exe") and "win64" in lower:
            exe_asset = asset

    if install_mode == "onedir":
        chosen = zip_asset or exe_asset
    else:
        chosen = exe_asset or zip_asset
    return chosen, checksum_asset


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_windows_updater_script(
    downloaded_path: Path,
    install_mode: str,
    current_exe: Path,
    pid: int,
) -> str:
    """Build a PowerShell script that waits for exit, replaces files safely, and relaunches."""
    src = _ps_quote(str(downloaded_path))
    exe = _ps_quote(str(current_exe))
    app_dir = _ps_quote(str(current_exe.parent))
    backup = _ps_quote(f"{current_exe}.bak")

    if install_mode == "onefile":
        return f"""$ErrorActionPreference = 'Stop'
$source = {src}
$target = {exe}
$backup = {backup}
$appPid = {pid}

Wait-Process -Id $appPid -Timeout 30 -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

if (Test-Path $target) {{
    Copy-Item -Path $target -Destination $backup -Force
}}

$replaced = $false
for ($i = 0; $i -lt 10; $i++) {{
    try {{
        Copy-Item -Path $source -Destination $target -Force
        $replaced = $true
        break
    }} catch {{
        Start-Sleep -Milliseconds 500
    }}
}}

if ($replaced) {{
    Remove-Item -Path $backup -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $source -Force -ErrorAction SilentlyContinue
}} else {{
    if (Test-Path $backup) {{
        Copy-Item -Path $backup -Destination $target -Force -ErrorAction SilentlyContinue
    }}
    exit 1
}}

Start-Process -FilePath $target
"""

    if install_mode == "onedir":
        return f"""$ErrorActionPreference = 'Stop'
$zipPath = {src}
$targetExe = {exe}
$appDir = {app_dir}
$appPid = {pid}
$staging = Join-Path $env:TEMP ("remux_update_" + [guid]::NewGuid().ToString("N"))

Wait-Process -Id $appPid -Timeout 30 -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

try {{
    Expand-Archive -Path $zipPath -DestinationPath $staging -Force
    $entries = Get-ChildItem -Path $staging
    $sourceRoot = if ($entries.Count -eq 1 -and $entries[0].PSIsContainer) {{
        $entries[0].FullName
    }} else {{
        $staging
    }}

    for ($i = 0; $i -lt 10; $i++) {{
        try {{
            Get-ChildItem -Path $sourceRoot -Force | ForEach-Object {{
                if ($_.Name -ieq 'bin') {{
                    return
                }}
                $dest = Join-Path $appDir $_.Name
                if ($_.PSIsContainer) {{
                    if (Test-Path $dest) {{
                        Remove-Item -Path $dest -Recurse -Force
                    }}
                    Copy-Item -Path $_.FullName -Destination $dest -Recurse -Force
                }} else {{
                    Copy-Item -Path $_.FullName -Destination $dest -Force
                }}
            }}
            break
        }} catch {{
            if ($i -eq 9) {{ throw }}
            Start-Sleep -Milliseconds 500
        }}
    }}

    Remove-Item -Path $zipPath -Force -ErrorAction SilentlyContinue
}} finally {{
    Remove-Item -Path $staging -Recurse -Force -ErrorAction SilentlyContinue
}}

Start-Process -FilePath $targetExe
"""

    raise UpdateError(f"Modo de instalación no compatible para auto-actualización: {install_mode}")


class UpdateManager:
    """Query GitHub Releases, verify SHA-256 downloads, and launch Windows self-update."""

    def __init__(
        self,
        repo_owner: str = "MTDEV2312",
        repo_name: str = "REMUX-AUTOMATION",
        *,
        http_opener: Callable[..., Any] | None = None,
        install_mode: str | None = None,
    ) -> None:
        self._repo_owner = repo_owner.strip()
        self._repo_name = repo_name.strip()
        self._http_opener = http_opener or urllib.request.urlopen
        self._install_mode = install_mode or detect_install_mode()

    @property
    def install_mode(self) -> str:
        """Return detected or injected installation mode."""
        return self._install_mode

    def _open_url(self, url: str, timeout: float, accept: str = "*/*") -> Any:
        safe_url = validate_https_github_url(url)
        request = urllib.request.Request(
            safe_url,
            headers={
                "Accept": accept,
                "User-Agent": _USER_AGENT,
            },
        )
        return self._http_opener(request, timeout=timeout)

    def _fetch_checksums(self, url: str, timeout: float) -> dict[str, str]:
        try:
            with self._open_url(url, timeout=timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
            return parse_sha256sums(raw)
        except Exception as exc:
            logger.warning("No se pudo descargar SHA256SUMS.txt: %s", exc)
            return {}

    def check_for_updates(
        self,
        current_version: str,
        *,
        timeout: float = 10.0,
    ) -> UpdateInfo:
        """Check GitHub's latest release and return an ``UpdateInfo`` snapshot."""
        api_url = (
            f"https://api.github.com/repos/{self._repo_owner}/{self._repo_name}/releases/latest"
        )
        try:
            with self._open_url(
                api_url, timeout=timeout, accept="application/vnd.github+json"
            ) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return UpdateInfo(
                    current_version=current_version,
                    latest_version=current_version,
                    tag_name=f"v{current_version}",
                    release_name="",
                    release_notes="",
                    html_url=f"https://github.com/{self._repo_owner}/{self._repo_name}/releases",
                    is_update_available=False,
                    install_mode=self._install_mode,
                )
            raise UpdateError(
                f"GitHub respondió con HTTP {exc.code} al buscar actualizaciones."
            ) from exc
        except urllib.error.URLError as exc:
            raise UpdateError(
                f"No se pudo conectar con GitHub para verificar actualizaciones: {exc.reason}"
            ) from exc
        except (json.JSONDecodeError, ValueError, OSError) as exc:
            raise UpdateError(f"Error al leer la información de actualización: {exc}") from exc

        if not isinstance(payload, dict):
            raise UpdateError("La respuesta de GitHub Releases no tiene un formato válido.")

        tag_name = str(payload.get("tag_name") or "").strip()
        if not tag_name:
            raise UpdateError("El release de GitHub no contiene un tag de versión válido.")

        try:
            latest_tuple = parse_version_tuple(tag_name)
        except ValueError as exc:
            raise UpdateError(str(exc)) from exc

        latest_version = f"{latest_tuple[0]}.{latest_tuple[1]}.{latest_tuple[2]}"
        available = is_newer_version(latest_version, current_version)
        html_url = str(
            payload.get("html_url")
            or f"https://github.com/{self._repo_owner}/{self._repo_name}/releases"
        )
        release_name = str(payload.get("name") or f"Remux Automation v{latest_version}")
        release_notes = str(payload.get("body") or "").strip()

        raw_assets = payload.get("assets")
        assets = raw_assets if isinstance(raw_assets, list) else []
        chosen_asset, checksum_asset = select_release_asset(assets, self._install_mode)

        asset_name: str | None = None
        download_url: str | None = None
        asset_size_bytes: int | None = None
        sha256_expected: str | None = None

        if chosen_asset is not None:
            asset_name = str(chosen_asset.get("name") or "") or None
            raw_url = str(chosen_asset.get("browser_download_url") or "").strip()
            download_url = validate_https_github_url(raw_url) if raw_url else None
            raw_size = chosen_asset.get("size")
            asset_size_bytes = int(raw_size) if isinstance(raw_size, int) and raw_size >= 0 else None

        if available and checksum_asset is not None and asset_name is not None:
            raw_sum_url = str(checksum_asset.get("browser_download_url") or "").strip()
            if raw_sum_url:
                checksums = self._fetch_checksums(raw_sum_url, timeout=timeout)
                sha256_expected = checksums.get(asset_name)

        return UpdateInfo(
            current_version=current_version,
            latest_version=latest_version,
            tag_name=tag_name,
            release_name=release_name,
            release_notes=release_notes,
            html_url=html_url,
            asset_name=asset_name,
            download_url=download_url,
            asset_size_bytes=asset_size_bytes,
            sha256_expected=sha256_expected,
            is_update_available=available,
            install_mode=self._install_mode,
        )

    def download_update(
        self,
        update_info: UpdateInfo,
        *,
        dest_dir: Path | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event: threading.Event | None = None,
        timeout: float = 60.0,
    ) -> Path:
        """Download the update asset to disk and validate SHA-256 when provided."""
        if not update_info.download_url or not update_info.asset_name:
            raise UpdateError("El release no contiene un archivo descargable compatible.")

        safe_url = validate_https_github_url(update_info.download_url)
        target_dir = dest_dir or (get_app_data_dir() / "updates")
        target_dir.mkdir(parents=True, exist_ok=True)
        final_path = target_dir / Path(update_info.asset_name).name
        part_path = target_dir / f"{final_path.name}.part"

        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelledError("Descarga de actualización cancelada por el usuario.")

        hasher = hashlib.sha256()
        downloaded = 0
        expected_total = update_info.asset_size_bytes or 0

        try:
            with self._open_url(safe_url, timeout=timeout) as response:
                if expected_total <= 0:
                    headers = getattr(response, "headers", None)
                    raw_len = headers.get("Content-Length") if headers is not None else None
                    if raw_len and str(raw_len).isdigit():
                        expected_total = int(raw_len)

                with part_path.open("wb") as handle:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise UpdateCancelledError(
                                "Descarga de actualización cancelada por el usuario."
                            )
                        chunk = response.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        handle.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if progress_callback is not None:
                            progress_callback(downloaded, expected_total)
        except UpdateCancelledError:
            safe_delete_file(part_path)
            raise
        except Exception as exc:
            safe_delete_file(part_path)
            if isinstance(exc, UpdateError):
                raise
            raise UpdateError(f"Error al descargar la actualización: {exc}") from exc

        actual_sha256 = hasher.hexdigest().lower()
        if update_info.sha256_expected and actual_sha256 != update_info.sha256_expected.lower():
            safe_delete_file(part_path)
            raise UpdateError(
                "La verificación SHA-256 del archivo descargado falló; se descartó la descarga por seguridad."
            )

        os.replace(part_path, final_path)
        return final_path

    def launch_windows_self_update(
        self,
        downloaded_path: Path,
        install_mode: str,
        *,
        current_exe: Path | None = None,
        pid: int | None = None,
    ) -> Path:
        """Write and spawn the detached PowerShell script that applies the update."""
        if install_mode not in {"onefile", "onedir"}:
            raise UpdateError(
                "La auto-instalación solo está disponible en la versión compilada (.exe)."
            )

        exe_path = Path(sys.executable).resolve() if current_exe is None else Path(current_exe)
        process_id = os.getpid() if pid is None else pid
        script_content = build_windows_updater_script(
            downloaded_path=Path(downloaded_path).resolve(),
            install_mode=install_mode,
            current_exe=exe_path,
            pid=process_id,
        )

        updates_dir = get_app_data_dir() / "updates"
        updates_dir.mkdir(parents=True, exist_ok=True)
        script_path = updates_dir / "apply_update.ps1"
        # UTF-8 with BOM ensures Windows PowerShell 5.1 reads non-ASCII paths properly.
        script_path.write_text(script_content, encoding="utf-8-sig")

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ],
            shell=False,
            creationflags=creation_flags,
        )
        return script_path
