"""Side-by-side multimedia metadata inspection panel."""

from __future__ import annotations

from PySide6.QtWidgets import QGridLayout, QGroupBox, QLabel, QWidget

from models.media_file import MediaFile


def _format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "No disponible"
    total_sec = int(round(seconds))
    hours, remainder = divmod(total_sec, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d} ({seconds:.2f} s)"


def _format_bitrate(bit_rate: int | None) -> str:
    if bit_rate is None or bit_rate <= 0:
        return "No disponible"
    if bit_rate >= 1_000_000:
        return f"{bit_rate / 1_000_000:.2f} Mbps"
    return f"{bit_rate / 1_000:.0f} kbps"


def _format_size(size_bytes: int) -> str:
    if size_bytes >= 1024 ** 3:
        return f"{size_bytes / (1024 ** 3):.2f} GB"
    if size_bytes >= 1024 ** 2:
        return f"{size_bytes / (1024 ** 2):.1f} MB"
    return f"{size_bytes / 1024:.0f} KB"


class MediaInfoWidget(QGroupBox):
    """Display summarized FFprobe metadata for primary and secondary inputs."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("2. Información multimedia", parent)
        layout = QGridLayout(self)
        layout.setHorizontalSpacing(18)
        layout.setVerticalSpacing(6)

        primary_title = QLabel("Archivo principal (Video)")
        primary_title.setStyleSheet("font-weight: 700;")
        secondary_title = QLabel("Archivo secundario (Audio)")
        secondary_title.setStyleSheet("font-weight: 700;")
        layout.addWidget(primary_title, 0, 0)
        layout.addWidget(secondary_title, 0, 1)

        self._primary_summary = QLabel("Sin archivo analizado.")
        self._primary_summary.setWordWrap(True)
        self._primary_summary.setObjectName("mutedLabel")
        layout.addWidget(self._primary_summary, 1, 0)

        self._secondary_summary = QLabel("Sin archivo analizado.")
        self._secondary_summary.setWordWrap(True)
        self._secondary_summary.setObjectName("mutedLabel")
        layout.addWidget(self._secondary_summary, 1, 1)

        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

    def set_analyzing(self, role: str) -> None:
        """Show immediate loading text while a selected file is analyzed."""
        target = self._primary_summary if role == "primary" else self._secondary_summary
        target.setObjectName("mutedLabel")
        target.setText("Analizando archivo multimedia...")
        target.style().unpolish(target)
        target.style().polish(target)

    def update_media(self, role: str, media: MediaFile | None) -> None:
        """Populate primary or secondary metadata summary."""
        if role == "primary":
            target = self._primary_summary
        else:
            target = self._secondary_summary

        if media is None:
            target.setText("Sin archivo analizado.")
            target.setObjectName("mutedLabel")
            return

        target.setObjectName("")
        video = media.primary_video
        if role == "primary":
            resolution = (
                f"{video.resolution_label} ({media.resolution_tier})"
                if video and video.resolution_label
                else "Sin video"
            )
            codec = video.codec_name.upper() if video else "N/A"
            fps = f"{video.fps_float:.3f} fps" if video and video.fps_float else "N/A"
            lines = [
                f"Contenedor: {media.format_name}  |  Tamaño: {_format_size(media.size_bytes)}",
                f"Video: {resolution}  |  Códec: {codec}  |  FPS: {fps}",
                f"Duración: {_format_duration(media.duration_seconds)}  |  Bitrate: {_format_bitrate(media.bit_rate)}",
                f"Pistas: {len(media.audio_tracks)} audio(s), "
                f"{len(media.subtitle_tracks)} subtítulo(s), "
                f"{len(media.attachments)} adjunto(s), "
                f"{media.chapters_count} capítulo(s)",
            ]
        else:
            resolution = (
                f"{video.resolution_label} ({media.resolution_tier})"
                if video and video.resolution_label
                else "Solo audio"
            )
            fps = f"{video.fps_float:.3f} fps" if video and video.fps_float else "N/A"
            lines = [
                f"Contenedor: {media.format_name}  |  Tamaño: {_format_size(media.size_bytes)}",
                f"Video: {resolution}  |  FPS: {fps}",
                f"Duración: {_format_duration(media.duration_seconds)}",
                f"Pistas de audio disponibles: {len(media.audio_tracks)}",
            ]

        target.setText("\n".join(lines))
        target.style().unpolish(target)
        target.style().polish(target)
