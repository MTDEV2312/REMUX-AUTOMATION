"""Safe subprocess wrapper around FFmpeg with progress parsing and cancellation."""

from __future__ import annotations

import re
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path

from models.remux_job import RemuxProgress
from utils.file_utils import BinaryNotFoundError, RemuxBaseError, resolve_binary
from utils.logger import get_logger

logger = get_logger("ffmpeg_manager")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_HMS_PATTERN = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)\s*$")
_MAX_STDERR_LINES = 200


class FFmpegError(RemuxBaseError):
    """Base exception for FFmpeg execution errors."""


class FFmpegExecutionError(FFmpegError):
    """Raised when FFmpeg exits with a non-zero return code or fails to start."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stderr: str = "",
        command: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr
        self.command = command


class FFmpegCancelledError(FFmpegError):
    """Raised when an FFmpeg operation is cancelled by the caller."""


def _parse_progress_time_seconds(block: dict[str, str]) -> float | None:
    raw_us = block.get("out_time_us")
    if raw_us and raw_us.strip().upper() != "N/A":
        try:
            microseconds = int(raw_us.strip())
            if microseconds >= 0:
                return microseconds / 1_000_000.0
        except ValueError:
            pass

    raw_hms = block.get("out_time")
    if raw_hms and raw_hms.strip().upper() != "N/A":
        match = _HMS_PATTERN.match(raw_hms)
        if match:
            hours = int(match.group(1))
            minutes = int(match.group(2))
            seconds = float(match.group(3))
            return hours * 3600.0 + minutes * 60.0 + seconds
    return None


def _parse_total_size(block: dict[str, str]) -> int | None:
    raw_size = block.get("total_size")
    if raw_size and raw_size.strip().upper() != "N/A":
        try:
            value = int(raw_size.strip())
            return value if value >= 0 else None
        except ValueError:
            return None
    return None


class FFmpegManager:
    """Locate and run FFmpeg safely without shell interpolation."""

    def __init__(
        self,
        configured_path: str | Path | None = None,
        executable_dir: str | Path | None = None,
    ) -> None:
        self._configured_path = configured_path
        self._executable_dir = executable_dir

    def resolve_ffmpeg_path(self) -> Path:
        """Resolve the FFmpeg executable using Option A lookup order."""
        return resolve_binary(
            "ffmpeg",
            configured_path=self._configured_path,
            executable_dir=self._executable_dir,
        )

    def get_version(self) -> str:
        """Return the first version line reported by FFmpeg."""
        ffmpeg_path = self.resolve_ffmpeg_path()
        command = [str(ffmpeg_path), "-version"]
        logger.debug("Checking FFmpeg version: %s", command)
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15.0,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise BinaryNotFoundError(f"No se encontró el ejecutable de FFmpeg: {ffmpeg_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise FFmpegExecutionError("Se agotó el tiempo de espera al verificar la versión de FFmpeg.") from exc

        if result.returncode != 0:
            raise FFmpegExecutionError(
                f"La verificación de versión de FFmpeg falló con código {result.returncode}.",
                returncode=result.returncode,
                stderr=result.stderr.strip(),
                command=tuple(command),
            )
        return result.stdout.splitlines()[0].strip() if result.stdout else ""

    def run(
        self,
        command: Sequence[str],
        *,
        total_duration_sec: float | None = None,
        progress_callback: Callable[[RemuxProgress], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str]:
        """Run an FFmpeg command with structured progress streaming and safe cancellation."""
        cmd_list = [str(part) for part in command]
        if not cmd_list:
            raise FFmpegExecutionError("El comando de FFmpeg no puede estar vacío.")

        if cancel_event is not None and cancel_event.is_set():
            raise FFmpegCancelledError("La operación de FFmpeg fue cancelada antes de iniciar.")

        logger.info("Starting FFmpeg process: %s", cmd_list)
        try:
            process = subprocess.Popen(
                cmd_list,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise BinaryNotFoundError(f"No se encontró el ejecutable de FFmpeg: {cmd_list[0]}") from exc
        except OSError as exc:
            raise FFmpegExecutionError(
                f"No se pudo iniciar FFmpeg: {exc}", command=tuple(cmd_list)
            ) from exc

        stderr_buffer: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        done_event = threading.Event()
        cancelled_flag = threading.Event()

        def _drain_stderr() -> None:
            if process.stderr is None:
                return
            try:
                for line in process.stderr:
                    stripped = line.rstrip("\r\n")
                    if stripped:
                        stderr_buffer.append(stripped)
            except Exception:
                pass

        def _terminate_process() -> None:
            cancelled_flag.set()
            if process.poll() is not None:
                return
            try:
                if process.stdin is not None and not process.stdin.closed:
                    process.stdin.write("q\n")
                    process.stdin.flush()
            except OSError:
                pass
            try:
                process.wait(timeout=0.5)
                return
            except subprocess.TimeoutExpired:
                pass

            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    return
                try:
                    process.wait(timeout=1.5)
                    return
                except subprocess.TimeoutExpired:
                    pass

            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass

        def _watch_cancel() -> None:
            assert cancel_event is not None
            while not done_event.is_set():
                if cancel_event.is_set():
                    logger.info("Cancellation requested; terminating FFmpeg process.")
                    _terminate_process()
                    return
                done_event.wait(timeout=0.05)

        stderr_thread = threading.Thread(
            target=_drain_stderr, name="ffmpeg-stderr-reader", daemon=True
        )
        stderr_thread.start()

        cancel_thread: threading.Thread | None = None
        if cancel_event is not None:
            cancel_thread = threading.Thread(
                target=_watch_cancel, name="ffmpeg-cancel-watcher", daemon=True
            )
            cancel_thread.start()

        progress_block: dict[str, str] = {}
        try:
            if process.stdout is not None:
                for raw_line in process.stdout:
                    if cancel_event is not None and cancel_event.is_set():
                        _terminate_process()
                        break

                    line = raw_line.strip()
                    if not line or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip()
                    progress_block[key] = value

                    if key == "progress":
                        if progress_callback is not None:
                            out_time = _parse_progress_time_seconds(progress_block) or 0.0
                            if value == "end":
                                percent = 100.0
                            elif total_duration_sec and total_duration_sec > 0:
                                percent = max(
                                    0.0, min(99.9, (out_time / total_duration_sec) * 100.0)
                                )
                            else:
                                percent = 0.0

                            speed_raw = progress_block.get("speed")
                            speed = (
                                speed_raw
                                if speed_raw and speed_raw.upper() != "N/A"
                                else None
                            )
                            snapshot = RemuxProgress(
                                percent=percent,
                                out_time_seconds=out_time,
                                total_duration_seconds=total_duration_sec,
                                speed=speed,
                                total_size_bytes=_parse_total_size(progress_block),
                                status_text=value,
                            )
                            try:
                                progress_callback(snapshot)
                            except Exception as cb_exc:
                                logger.warning("Progress callback failed: %s", cb_exc)
                        progress_block.clear()

            returncode = process.wait()
        finally:
            done_event.set()
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            stderr_thread.join(timeout=2.0)
            if cancel_thread is not None:
                cancel_thread.join(timeout=2.0)

        stderr_text = "\n".join(stderr_buffer)
        if cancelled_flag.is_set() or (cancel_event is not None and cancel_event.is_set()):
            raise FFmpegCancelledError("La operación de FFmpeg fue cancelada por el usuario.")

        if returncode != 0:
            raise FFmpegExecutionError(
                f"FFmpeg finalizó con código {returncode}: {stderr_text or 'sin salida de error'}",
                returncode=returncode,
                stderr=stderr_text,
                command=tuple(cmd_list),
            )

        return returncode, stderr_text
