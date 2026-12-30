"""Domain models representing track selection, remux planning, and job lifecycle."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from models.media_file import MediaFile
from models.media_track import MediaTrack


class JobStatus(str, Enum):
    """Lifecycle states for a remux job and coordination layer."""

    IDLE = "IDLE"
    ANALYZING = "ANALYZING"
    REVIEW_PENDING = "REVIEW_PENDING"
    READY = "READY"
    PROCESSING = "PROCESSING"
    CANCELLING = "CANCELLING"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


class SubtitleAction(str, Enum):
    """Action applied to each subtitle stream from the primary input file."""

    COPY = "copy"
    CONVERT_SRT = "convert_srt"
    SKIP = "skip"


class SyncIssueType(str, Enum):
    """Classification of temporal differences between primary and secondary sources."""

    NONE = "none"
    CONSTANT_OFFSET = "constant_offset"
    DURATION_MISMATCH = "duration_mismatch"
    SPEED_DIFFERENCE = "speed_difference"
    EDITION_DIFFERENCE = "edition_difference"
    UNKNOWN = "unknown"


class SyncSeverity(str, Enum):
    """Severity level controlling UI warnings and confirmation gates."""

    OK = "ok"
    INFO = "info"
    WARNING = "warning"
    CONFIRM_REQUIRED = "confirm_required"
    BLOCKED = "blocked"


class ValidationSeverity(str, Enum):
    """Severity level for an individual post-remux validation check."""

    CRITICAL = "critical"
    WARNING = "warning"


@dataclass(frozen=True)
class SyncAssessment:
    """Temporal comparison and offset validation result before remux execution."""

    issue_type: SyncIssueType
    severity: SyncSeverity
    primary_duration_sec: float | None
    secondary_duration_sec: float | None
    primary_track_duration_sec: float | None
    secondary_track_duration_sec: float | None
    container_delta_sec: float | None
    stream_delta_sec: float | None
    effective_delta_sec: float | None
    duration_ratio: float | None
    primary_fps: float | None
    secondary_fps: float | None
    fps_mismatch: bool
    sync_offset_ms: int
    requires_confirmation: bool
    can_proceed: bool
    summary: str
    warnings: tuple[str, ...] = ()
    recommendations: tuple[str, ...] = ()


@dataclass(frozen=True)
class AudioCandidate:
    """Display-ready summary of an audio track available in the secondary file."""

    stream_index: int
    audio_index: int
    language: str | None
    language_display: str
    title: str | None
    codec_name: str
    channels: int | None
    channel_layout: str | None
    sample_rate: int | None
    duration_seconds: float | None
    dispositions: tuple[str, ...]
    is_default: bool


@dataclass(frozen=True)
class NewTrackConfig:
    """User-specified configuration for the audio track imported from the secondary file."""

    source_stream_index: int | None
    title: str = "Español Latino"
    language: str = "spa"
    is_default: bool = True
    sync_offset_ms: int = 0


@dataclass(frozen=True)
class SubtitlePlanItem:
    """Planned handling for a single subtitle stream from the primary source."""

    source_stream_index: int
    output_subtitle_index: int | None
    source_codec: str
    action: SubtitleAction
    reason: str = ""


@dataclass(frozen=True)
class TrackPlan:
    """Explicit, deterministic stream mapping plan for FFmpeg execution."""

    primary_video_stream_index: int
    included_attached_pic_indices: tuple[int, ...]
    original_audio_stream_indices: tuple[int, ...]
    selected_secondary_track: MediaTrack
    new_audio_output_index: int
    subtitle_plan: tuple[SubtitlePlanItem, ...]
    included_attachment_indices: tuple[int, ...]
    excluded_other_stream_indices: tuple[int, ...]
    warnings: tuple[str, ...]
    ffmpeg_mapping_args: tuple[str, ...]


@dataclass(frozen=True)
class RemuxProgress:
    """Structured progress snapshot parsed from FFmpeg ``-progress pipe:1`` output."""

    percent: float
    out_time_seconds: float
    total_duration_seconds: float | None
    speed: str | None = None
    total_size_bytes: int | None = None
    status_text: str = "continue"


@dataclass(frozen=True)
class ValidationCheck:
    """Single structural verification check performed on the remuxed output file."""

    name: str
    passed: bool
    expected: str
    actual: str
    severity: ValidationSeverity = ValidationSeverity.CRITICAL
    message: str = ""


@dataclass(frozen=True)
class ValidationReport:
    """Aggregate post-remux FFprobe verification report."""

    is_valid: bool
    checks: tuple[ValidationCheck, ...]
    inspected_path: Path
    analyzed_output: MediaFile | None
    preserved_temp_path: Path | None = None
    summary_message: str = ""

    @property
    def failed_checks(self) -> tuple[ValidationCheck, ...]:
        """Return all checks that did not pass."""
        return tuple(check for check in self.checks if not check.passed)

    @property
    def critical_failures(self) -> tuple[ValidationCheck, ...]:
        """Return critical checks that failed."""
        return tuple(
            check
            for check in self.checks
            if not check.passed and check.severity == ValidationSeverity.CRITICAL
        )

    @property
    def warning_checks(self) -> tuple[ValidationCheck, ...]:
        """Return warning-level checks that did not pass."""
        return tuple(
            check
            for check in self.checks
            if not check.passed and check.severity == ValidationSeverity.WARNING
        )


@dataclass
class RemuxJob:
    """Mutable runtime representation of a prepared or executing remux job."""

    job_id: str
    primary_file: MediaFile
    secondary_file: MediaFile
    track_config: NewTrackConfig
    output_path: Path
    temp_path: Path
    overwrite: bool = False
    warnings_confirmed: bool = False
    track_plan: TrackPlan | None = None
    sync_assessment: SyncAssessment | None = None
    command_executed: list[str] = field(default_factory=list)
    status: JobStatus = JobStatus.READY
    error_message: str | None = None


@dataclass(frozen=True)
class RemuxResult:
    """Final outcome returned by ``RemuxEngine.execute``."""

    job: RemuxJob
    status: JobStatus
    output_path: Path | None
    temp_path_preserved: Path | None
    processing_duration_sec: float
    command: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    validation_report: ValidationReport | None = None
