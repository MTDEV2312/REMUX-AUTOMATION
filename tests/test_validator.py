"""Unit and integration tests for Phase 6 post-remux OutputValidator."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from core import MediaAnalyzer, OutputValidator, RemuxEngine
from models import (
    JobStatus,
    MediaFile,
    MediaTrack,
    NewTrackConfig,
    RemuxJob,
    TrackType,
)
from tests.conftest import MediaFactory


class _StubAnalyzer:
    """Fake MediaAnalyzer returning a pre-built MediaFile for negative tests."""

    def __init__(self, media: MediaFile) -> None:
        self._media = media

    def analyze(self, media_path: str | Path) -> MediaFile:
        return self._media


def _make_sample_job(tmp_path: Path) -> tuple[RemuxJob, MediaFile]:
    primary = MediaFile(
        path=tmp_path / "primary.mkv",
        size_bytes=5000,
        format_name="matroska,webm",
        duration_seconds=10.0,
        video_tracks=(
            MediaTrack(
                stream_index=0,
                relative_index=0,
                track_type=TrackType.VIDEO,
                codec_name="h264",
                width=1920,
                height=1080,
                fps_float=23.976,
                is_default=True,
            ),
        ),
        audio_tracks=(
            MediaTrack(
                stream_index=1,
                relative_index=0,
                track_type=TrackType.AUDIO,
                codec_name="aac",
                language="eng",
                channels=2,
                sample_rate=48000,
                is_default=True,
            ),
        ),
        subtitle_tracks=(
            MediaTrack(
                stream_index=2,
                relative_index=0,
                track_type=TrackType.SUBTITLE,
                codec_name="subrip",
                language="eng",
            ),
        ),
    )
    secondary_track = MediaTrack(
        stream_index=1,
        relative_index=0,
        track_type=TrackType.AUDIO,
        codec_name="ac3",
        language="spa",
        channels=6,
        sample_rate=48000,
    )
    secondary = MediaFile(
        path=tmp_path / "secondary.mkv",
        size_bytes=2000,
        format_name="matroska,webm",
        duration_seconds=10.0,
        audio_tracks=(secondary_track,),
    )
    valid_output = MediaFile(
        path=tmp_path / "out.tmp.mkv",
        size_bytes=6000,
        format_name="matroska,webm",
        duration_seconds=10.0,
        video_tracks=primary.video_tracks,
        audio_tracks=(
            MediaTrack(
                stream_index=1,
                relative_index=0,
                track_type=TrackType.AUDIO,
                codec_name="ac3",
                language="spa",
                title="Español Latino",
                channels=6,
                sample_rate=48000,
                is_default=True,
            ),
            replace(primary.audio_tracks[0], stream_index=2, relative_index=1, is_default=False),
        ),
        subtitle_tracks=primary.subtitle_tracks,
    )
    job = RemuxJob(
        job_id="val12345",
        primary_file=primary,
        secondary_file=secondary,
        track_config=NewTrackConfig(
            source_stream_index=1,
            title="Español Latino",
            language="spa",
            is_default=True,
        ),
        output_path=tmp_path / "out.mkv",
        temp_path=tmp_path / "out.tmp.mkv",
    )
    return job, valid_output


def _failed_names(report) -> set[str]:
    return {check.name for check in report.critical_failures}


class TestOutputValidatorChecks:
    """Verify each individual validation check catches tampering or corruption."""

    def test_valid_real_remux_passes_all_8_checks(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video(
            "vp.mkv",
            width=1920,
            height=1080,
            duration=1.5,
            audio_specs=[{"codec": "aac", "language": "eng", "default": True}],
            subtitle_specs=[{"codec": "srt", "language": "eng"}],
        )
        secondary_path = media_factory.make_video(
            "vs.mkv",
            width=1280,
            height=720,
            duration=1.5,
            audio_specs=[{"codec": "ac3", "language": "spa", "channels": 6}],
        )
        out_path = tmp_path / "validated.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        engine = RemuxEngine()
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index
            ),
            output_path=out_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        assert result.validation_report is not None
        assert result.validation_report.is_valid is True
        assert result.validation_report.preserved_temp_path is None
        assert len(result.validation_report.checks) == 8
        assert all(check.passed for check in result.validation_report.checks)

    def test_missing_and_empty_files_fail_file_exists(self, tmp_path: Path) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        validator = OutputValidator(_StubAnalyzer(valid_output))  # type: ignore[arg-type]

        missing_report = validator.validate(job, tmp_path / "absent.tmp.mkv")
        assert missing_report.is_valid is False
        assert missing_report.preserved_temp_path is None
        assert "file_exists" in _failed_names(missing_report)

        empty_file = tmp_path / "empty.tmp.mkv"
        empty_file.write_bytes(b"")
        empty_report = validator.validate(job, empty_file)
        assert empty_report.is_valid is False
        assert empty_report.preserved_temp_path is None
        assert "file_exists" in _failed_names(empty_report)

    def test_corrupt_file_fails_ffprobe_readable_and_preserves_temp(
        self, tmp_path: Path
    ) -> None:
        job, _ = _make_sample_job(tmp_path)
        bad_file = tmp_path / "corrupt.tmp.mkv"
        bad_file.write_text("not matroska bytes", encoding="utf-8")

        report = OutputValidator().validate(job, bad_file)
        assert report.is_valid is False
        assert report.preserved_temp_path == bad_file
        assert "ffprobe_readable" in _failed_names(report)

    def test_wrong_container_fails_container_mkv(self, tmp_path: Path) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        temp_file = tmp_path / "out.tmp.mkv"
        temp_file.write_bytes(b"data")

        altered = replace(valid_output, format_name="mov,mp4")
        report = OutputValidator(_StubAnalyzer(altered)).validate(job, temp_file)  # type: ignore[arg-type]
        assert report.is_valid is False
        assert "container_mkv" in _failed_names(report)

    def test_altered_video_resolution_and_codec_fail_video_integrity(
        self, tmp_path: Path
    ) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        temp_file = tmp_path / "out.tmp.mkv"
        temp_file.write_bytes(b"data")

        bad_video = replace(valid_output.video_tracks[0], width=1280, height=720, codec_name="vp9")
        altered = replace(valid_output, video_tracks=(bad_video,))
        report = OutputValidator(_StubAnalyzer(altered)).validate(job, temp_file)  # type: ignore[arg-type]
        assert report.is_valid is False
        assert "video_integrity" in _failed_names(report)

    def test_extra_video_track_fails_video_integrity(self, tmp_path: Path) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        temp_file = tmp_path / "out.tmp.mkv"
        temp_file.write_bytes(b"data")

        bogus_cover_video = MediaTrack(
            stream_index=1,
            relative_index=1,
            track_type=TrackType.VIDEO,
            codec_name="mjpeg",
            width=300,
            height=440,
            fps_float=1000.0,
            is_default=False,
        )
        altered = replace(
            valid_output,
            video_tracks=(valid_output.video_tracks[0], bogus_cover_video),
        )
        report = OutputValidator(_StubAnalyzer(altered)).validate(job, temp_file)  # type: ignore[arg-type]
        assert report.is_valid is False
        assert "video_integrity" in _failed_names(report)

    def test_missing_or_altered_audio_tracks_fail(self, tmp_path: Path) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        temp_file = tmp_path / "out.tmp.mkv"
        temp_file.write_bytes(b"data")

        # Missing new track altogether.
        only_orig = replace(valid_output, audio_tracks=(valid_output.audio_tracks[1],))
        rep_missing = OutputValidator(_StubAnalyzer(only_orig)).validate(job, temp_file)  # type: ignore[arg-type]
        assert rep_missing.is_valid is False
        assert "original_audio_tracks" in _failed_names(rep_missing)
        assert "new_audio_track" in _failed_names(rep_missing)

        # Wrong codec on added track (index 0) and original track (index 1).
        altered_new = replace(valid_output.audio_tracks[0], codec_name="aac")
        altered_orig = replace(valid_output.audio_tracks[1], codec_name="mp3")
        rep_codecs = OutputValidator(
            _StubAnalyzer(replace(valid_output, audio_tracks=(altered_new, altered_orig)))  # type: ignore[arg-type]
        ).validate(job, temp_file)
        assert "original_audio_tracks" in _failed_names(rep_codecs)
        assert "new_audio_track" in _failed_names(rep_codecs)

    def test_wrong_metadata_or_duplicate_default_fails_new_audio_metadata(
        self, tmp_path: Path
    ) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        temp_file = tmp_path / "out.tmp.mkv"
        temp_file.write_bytes(b"data")

        bad_new = replace(
            valid_output.audio_tracks[0],
            language="eng",
            title="Wrong Title",
            is_default=False,
        )
        rep_meta = OutputValidator(
            _StubAnalyzer(replace(valid_output, audio_tracks=(bad_new, valid_output.audio_tracks[1])))  # type: ignore[arg-type]
        ).validate(job, temp_file)
        assert "new_audio_metadata" in _failed_names(rep_meta)

        dup_orig = replace(valid_output.audio_tracks[1], is_default=True)
        rep_dup = OutputValidator(
            _StubAnalyzer(replace(valid_output, audio_tracks=(valid_output.audio_tracks[0], dup_orig)))  # type: ignore[arg-type]
        ).validate(job, temp_file)
        assert "new_audio_metadata" in _failed_names(rep_dup)

    def test_missing_subtitle_and_truncated_duration_fail(self, tmp_path: Path) -> None:
        job, valid_output = _make_sample_job(tmp_path)
        temp_file = tmp_path / "out.tmp.mkv"
        temp_file.write_bytes(b"data")

        altered = replace(valid_output, subtitle_tracks=(), duration_seconds=1.0)
        report = OutputValidator(_StubAnalyzer(altered)).validate(job, temp_file)  # type: ignore[arg-type]
        assert report.is_valid is False
        assert "subtitles" in _failed_names(report)
        assert "duration_coherence" in _failed_names(report)
