"""Background QObject workers isolating FFprobe and FFmpeg calls from the UI thread."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from core.media_analyzer import MediaAnalyzer
from core.remux_engine import RemuxEngine
from models.remux_job import RemuxJob, RemuxProgress


class AnalyzeWorker(QObject):
    """Run ``MediaAnalyzer.analyze`` inside a dedicated ``QThread``."""

    finished = Signal(str, object)
    failed = Signal(str, str)

    def __init__(
        self,
        *,
        role: str,
        media_path: Path,
        analyzer: MediaAnalyzer,
        require_video: bool = False,
        require_audio: bool = False,
    ) -> None:
        super().__init__()
        self._role = role
        self._media_path = media_path
        self._analyzer = analyzer
        self._require_video = require_video
        self._require_audio = require_audio

    @Slot()
    def run(self) -> None:
        """Execute media inspection and emit result or error."""
        try:
            media_file = self._analyzer.analyze(
                self._media_path,
                require_video=self._require_video,
                require_audio=self._require_audio,
            )
        except Exception as exc:
            self.failed.emit(self._role, str(exc))
            return
        self.finished.emit(self._role, media_file)


class RemuxWorker(QObject):
    """Run ``RemuxEngine.execute`` inside a dedicated ``QThread``."""

    progress_updated = Signal(object)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        *,
        engine: RemuxEngine,
        job: RemuxJob,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._job = job
        self._cancel_event = cancel_event

    @Slot()
    def run(self) -> None:
        """Execute the remux job and stream progress back to the main thread."""

        def _on_progress(progress: RemuxProgress) -> None:
            self.progress_updated.emit(progress)

        try:
            result = self._engine.execute(
                self._job,
                progress_callback=_on_progress,
                cancel_event=self._cancel_event,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.finished.emit(result)
