"""Application state model and user-facing lifecycle status labels."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from models.media_file import MediaFile
from models.remux_job import (
    AudioCandidate,
    JobStatus,
    RemuxResult,
    SyncAssessment,
)

APP_NAME = "Remux Automation"
APP_VERSION = "1.1.0"
APP_REPO_OWNER = "MTDEV2312"
APP_REPO_NAME = "REMUX-AUTOMATION"

UI_STATE_LABELS: dict[JobStatus, str] = {
    JobStatus.IDLE: "Sin archivo seleccionado",
    JobStatus.ANALYZING: "Analizando",
    JobStatus.REVIEW_PENDING: "Pendiente de revisión",
    JobStatus.READY: "Listo para procesar",
    JobStatus.PROCESSING: "Procesando",
    JobStatus.CANCELLING: "Cancelando",
    JobStatus.CANCELLED: "Cancelado",
    JobStatus.COMPLETED: "Finalizado",
    JobStatus.ERROR: "Error",
}


@dataclass
class AppState:
    """Mutable UI session state synchronized exclusively by ``AppController``."""

    status: JobStatus = JobStatus.IDLE
    primary_path: Path | None = None
    secondary_path: Path | None = None
    primary_media: MediaFile | None = None
    secondary_media: MediaFile | None = None
    audio_candidates: list[AudioCandidate] = field(default_factory=list)
    selected_stream_index: int | None = None
    track_title: str = "Español Latino"
    track_language: str = "spa"
    track_is_default: bool = True
    sync_offset_ms: int = 0
    output_dir: Path | None = None
    output_filename: str = ""
    sync_assessment: SyncAssessment | None = None
    last_result: RemuxResult | None = None
    last_error: str | None = None
    ffmpeg_available: bool = False
    ffprobe_available: bool = False
    active_analyses: int = 0

    @property
    def status_label(self) -> str:
        """Return the localized status label for the current lifecycle state."""
        return UI_STATE_LABELS.get(self.status, self.status.value)

    @property
    def is_busy(self) -> bool:
        """Return True while background analysis or remuxing is active."""
        return (
            self.active_analyses > 0
            or self.status
            in {JobStatus.ANALYZING, JobStatus.PROCESSING, JobStatus.CANCELLING}
        )

    @property
    def output_path(self) -> Path | None:
        """Return the normalized target MKV output path when directory and name are set."""
        if self.output_dir is None:
            return None
        name = self.output_filename.strip()
        if not name:
            return None
        candidate = self.output_dir / name
        if candidate.suffix.lower() != ".mkv":
            candidate = candidate.with_name(f"{candidate.name}.mkv")
        return candidate
