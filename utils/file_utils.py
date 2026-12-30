"""Filesystem, path validation, atomic JSON persistence, and binary lookup utilities."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

APP_NAME = "RemuxAutomation"
SUPPORTED_INPUT_EXTENSIONS = frozenset(
    {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".mka", ".ts", ".webm"}
)


class RemuxBaseError(Exception):
    """Base exception for all Remux Automation errors."""


class PathValidationError(RemuxBaseError):
    """Raised when an input, output, or working directory path is invalid."""


class MediaFileNotFoundError(PathValidationError):
    """Raised when a required media input file does not exist."""


class FilePermissionError(PathValidationError):
    """Raised when a file cannot be read or written due to permissions."""


class PathCollisionError(PathValidationError):
    """Raised when two paths collide (for example, source and destination)."""


class OutputFileExistsError(PathValidationError):
    """Raised when an output file already exists and overwrite is disabled."""


class InsufficientDiskSpaceError(PathValidationError):
    """Raised when the target volume lacks sufficient free space."""


class BinaryNotFoundError(RemuxBaseError):
    """Raised when FFmpeg or FFprobe cannot be resolved or validated."""


def get_executable_dir() -> Path:
    """Return the application executable directory or repository root in dev mode."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_path(*parts: str) -> Path:
    """Resolve a read-only resource path for both dev mode and PyInstaller bundles."""
    base_dir = Path(getattr(sys, "_MEIPASS", get_executable_dir()))
    return base_dir.joinpath(*parts)


def get_app_data_dir(override_dir: str | Path | None = None) -> Path:
    """Return and ensure the writable application data directory exists."""
    if override_dir is not None:
        target = Path(override_dir)
    else:
        appdata = os.environ.get("APPDATA")
        if appdata:
            target = Path(appdata) / APP_NAME
        else:
            target = Path.home() / f".{APP_NAME.lower()}"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_logs_dir(app_data_dir: str | Path | None = None) -> Path:
    """Return and ensure the logs directory exists."""
    logs_dir = get_app_data_dir(app_data_dir) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir


def resolve_binary(
    binary_name: str,
    configured_path: str | Path | None = None,
    executable_dir: str | Path | None = None,
) -> Path:
    """Resolve an external binary using Option A priority order.

    Lookup order:
        1. Local ``./bin/<binary>`` next to the executable (or repository root).
        2. Explicit ``configured_path`` from configuration (must be valid if non-empty).
        3. System ``PATH`` lookup via ``shutil.which``.

    Raises:
        BinaryNotFoundError: If the configured path is invalid or no binary is found.
    """
    exe_name = binary_name
    if os.name == "nt" and not exe_name.lower().endswith(".exe"):
        exe_name = f"{exe_name}.exe"

    base_dir = Path(executable_dir) if executable_dir is not None else get_executable_dir()
    bundled_candidate = base_dir / "bin" / exe_name
    if bundled_candidate.is_file():
        return bundled_candidate.resolve()

    if configured_path is not None:
        raw_configured = os.fspath(configured_path).strip()
        if raw_configured:
            configured_candidate = Path(raw_configured)
            if configured_candidate.is_file():
                return configured_candidate.resolve()
            raise BinaryNotFoundError(
                f"La ruta configurada para '{binary_name}' no existe o no es un archivo: "
                f"{raw_configured}"
            )

    found_on_path = shutil.which(binary_name) or shutil.which(exe_name)
    if found_on_path:
        return Path(found_on_path).resolve()

    raise BinaryNotFoundError(
        f"No se pudo localizar '{binary_name}'. Coloque '{exe_name}' en '{base_dir / 'bin'}', "
        "configure su ruta en los ajustes o agréguelo al PATH del sistema."
    )


def normalize_path_key(path: str | Path) -> str:
    """Return a normalized comparison key suitable for case-insensitive Windows checks."""
    resolved = Path(path).resolve(strict=False)
    return os.path.normcase(os.path.abspath(os.fspath(resolved)))


def validate_input_file(path: str | Path) -> Path:
    """Validate that an input media path exists, is a readable file, and is non-empty."""
    raw = os.fspath(path).strip()
    if not raw:
        raise PathValidationError("La ruta del archivo de entrada no puede estar vacía.")

    candidate = Path(raw)
    if not candidate.exists():
        raise MediaFileNotFoundError(f"El archivo de entrada no existe: {candidate}")
    if not candidate.is_file():
        raise PathValidationError(f"La ruta de entrada no es un archivo regular: {candidate}")

    try:
        with candidate.open("rb") as handle:
            handle.read(1)
    except PermissionError as exc:
        raise FilePermissionError(f"Permiso de lectura denegado para el archivo: {candidate}") from exc
    except OSError as exc:
        raise PathValidationError(f"No se pudo acceder al archivo de entrada '{candidate}': {exc}") from exc

    try:
        size_bytes = candidate.stat().st_size
    except OSError as exc:
        raise PathValidationError(f"No se pudo obtener el tamaño del archivo de entrada '{candidate}': {exc}") from exc

    if size_bytes <= 0:
        raise PathValidationError(f"El archivo de entrada está vacío (0 bytes): {candidate}")

    return candidate.resolve()


def validate_distinct_inputs(primary_path: str | Path, secondary_path: str | Path) -> None:
    """Ensure primary and secondary source paths do not point to the same file."""
    if normalize_path_key(primary_path) == normalize_path_key(secondary_path):
        raise PathCollisionError(
            "El archivo principal y el archivo secundario no pueden ser el mismo archivo."
        )


def validate_output_path(
    output_path: str | Path,
    source_paths: Sequence[str | Path] = (),
    allow_overwrite: bool = False,
) -> Path:
    """Validate the destination MKV path against collisions, extension, and overwrite rules."""
    raw = os.fspath(output_path).strip()
    if not raw:
        raise PathValidationError("La ruta del archivo de salida no puede estar vacía.")

    target = Path(raw)
    if target.exists() and target.is_dir():
        raise PathValidationError(f"La ruta de salida apunta a una carpeta: {target}")

    if target.suffix.lower() != ".mkv":
        raise PathValidationError(
            f"El archivo de salida debe usar la extensión '.mkv'; se recibió '{target.suffix or '<ninguna>'}'."
        )

    parent_dir = target.parent
    if not parent_dir.exists() or not parent_dir.is_dir():
        raise PathValidationError(f"La carpeta de destino no existe: {parent_dir}")

    target_key = normalize_path_key(target)
    for source in source_paths:
        if source is not None and os.fspath(source).strip():
            if target_key == normalize_path_key(source):
                raise PathCollisionError(
                    f"La ruta de salida no puede coincidir con un archivo fuente: {target}"
                )

    if target.exists() and not allow_overwrite:
        raise OutputFileExistsError(f"El archivo de salida ya existe: {target}")

    return target.resolve(strict=False)


def check_disk_space(
    target_dir: str | Path,
    required_bytes: int,
    safety_margin: float = 1.05,
) -> int:
    """Verify free disk space on the target volume and return available bytes."""
    if required_bytes < 0:
        raise ValueError("required_bytes must be non-negative.")
    if safety_margin < 1.0:
        raise ValueError("safety_margin must be at least 1.0.")

    directory = Path(target_dir)
    if not directory.exists() or not directory.is_dir():
        raise PathValidationError(f"La carpeta de destino no existe: {directory}")

    free_bytes = shutil.disk_usage(directory).free
    needed_bytes = int(required_bytes * safety_margin)
    if free_bytes < needed_bytes:
        needed_mb = needed_bytes / (1024 * 1024)
        free_mb = free_bytes / (1024 * 1024)
        raise InsufficientDiskSpaceError(
            f"Espacio libre insuficiente en '{directory}'. "
            f"Requerido: {needed_mb:.1f} MB ({needed_bytes} bytes), "
            f"disponible: {free_mb:.1f} MB ({free_bytes} bytes)."
        )
    return free_bytes


def build_temp_output_path(output_path: str | Path, job_id: str | None = None) -> Path:
    """Create a sibling hidden temporary MKV path for atomic promotion."""
    target = Path(output_path)
    short_id = job_id or uuid.uuid4().hex[:8]
    return target.parent / f".{target.stem}.{short_id}.tmp.mkv"


def atomic_write_json(path: str | Path, payload: dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON to disk via sibling temp file and ``os.replace``."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None:
            safe_delete_file(tmp_path)
        raise


def safe_delete_file(path: str | Path | None) -> bool:
    """Delete a file safely if it exists, returning True only when removed."""
    if path is None:
        return False
    target = Path(path)
    try:
        if target.exists() and target.is_file():
            target.unlink()
            return True
    except OSError:
        return False
    return False
