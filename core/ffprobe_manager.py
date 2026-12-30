"""Safe subprocess wrapper around FFprobe returning structured JSON metadata."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from utils.file_utils import BinaryNotFoundError, RemuxBaseError, resolve_binary, validate_input_file
from utils.logger import get_logger

logger = get_logger("ffprobe_manager")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_INVALID_MEDIA_MARKERS = (
    "invalid data found",
    "error opening input",
    "could not find codec parameters",
    "moov atom not found",
    "unsupported format",
    "ebml header parsing failed",
    "no such file or directory",
)


class FFprobeError(RemuxBaseError):
    """Base exception for FFprobe execution and parsing failures."""


class FFprobeExecutionError(FFprobeError):
    """Raised when FFprobe fails to execute cleanly or times out."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class FFprobeParseError(FFprobeError):
    """Raised when FFprobe output cannot be decoded as valid JSON."""


class InvalidMediaFileError(FFprobeError):
    """Raised when a file is not a valid or supported multimedia container."""


class FFprobeManager:
    """Locate and invoke FFprobe safely without shell interpolation."""

    def __init__(
        self,
        configured_path: str | Path | None = None,
        executable_dir: str | Path | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self._configured_path = configured_path
        self._executable_dir = executable_dir
        self._timeout_seconds = timeout_seconds

    def resolve_ffprobe_path(self) -> Path:
        """Resolve the FFprobe executable using Option A lookup order."""
        return resolve_binary(
            "ffprobe",
            configured_path=self._configured_path,
            executable_dir=self._executable_dir,
        )

    def get_version(self) -> str:
        """Return the first version line reported by FFprobe."""
        ffprobe_path = self.resolve_ffprobe_path()
        command = [str(ffprobe_path), "-version"]
        logger.debug("Checking FFprobe version: %s", command)
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_seconds,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise BinaryNotFoundError(f"No se encontró el ejecutable de FFprobe: {ffprobe_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise FFprobeExecutionError("Se agotó el tiempo de espera al verificar la versión de FFprobe.") from exc

        if result.returncode != 0:
            raise FFprobeExecutionError(
                f"La verificación de versión de FFprobe falló con código {result.returncode}.",
                returncode=result.returncode,
                stderr=result.stderr.strip(),
            )
        first_line = result.stdout.splitlines()[0].strip() if result.stdout else ""
        return first_line

    def probe(self, media_path: str | Path) -> dict[str, Any]:
        """Inspect a multimedia file and return parsed FFprobe JSON data."""
        validated_path = validate_input_file(media_path)
        ffprobe_path = self.resolve_ffprobe_path()

        command = [
            str(ffprobe_path),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(validated_path),
        ]
        logger.info("Probing media file with command: %s", command)

        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_seconds,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise BinaryNotFoundError(f"No se encontró el ejecutable de FFprobe: {ffprobe_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise FFprobeExecutionError(
                f"FFprobe agotó el tiempo de espera ({self._timeout_seconds:.1f} s) al analizar: "
                f"{validated_path}"
            ) from exc

        if result.returncode != 0:
            stderr_clean = result.stderr.strip()
            stderr_lower = stderr_clean.lower()
            if any(marker in stderr_lower for marker in _INVALID_MEDIA_MARKERS):
                raise InvalidMediaFileError(
                    f"El archivo no es un contenedor multimedia válido o legible: {validated_path}. "
                    f"Detalles: {stderr_clean}"
                )
            raise FFprobeExecutionError(
                f"FFprobe finalizó con código {result.returncode} para '{validated_path}'.",
                returncode=result.returncode,
                stderr=stderr_clean,
            )

        if not result.stdout.strip():
            raise InvalidMediaFileError(
                f"FFprobe devolvió una salida vacía para el archivo: {validated_path}"
            )

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise FFprobeParseError(
                f"No se pudo interpretar la salida JSON de FFprobe para '{validated_path}': {exc}"
            ) from exc

        if not isinstance(payload, dict) or (
            "format" not in payload and "streams" not in payload
        ):
            raise InvalidMediaFileError(
                f"La salida de FFprobe no contiene metadatos de contenedor ni pistas para: {validated_path}"
            )

        return payload
