"""Integration tests for Phase 5 remux engine (FFmpegManager + RemuxEngine)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from core import (
    FFmpegCancelledError,
    FFmpegManager,
    MediaAnalyzer,
    RemuxEngine,
    RemuxEngineError,
    SyncValidationError,
    TrackSelectionError,
)
from models import (
    JobStatus,
    NewTrackConfig,
    RemuxProgress,
    ValidationCheck,
    ValidationReport,
)
from tests.conftest import MediaFactory
from utils import BinaryNotFoundError, OutputFileExistsError, resolve_binary

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _get_video_stream_sha256(media_path: Path) -> str:
    ffmpeg = resolve_binary("ffmpeg")
    result = subprocess.run(
        [
            str(ffmpeg),
            "-v",
            "error",
            "-i",
            str(media_path),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-f",
            "hash",
            "-hash",
            "sha256",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        creationflags=_CREATE_NO_WINDOW,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    digest = result.stdout.strip()
    assert digest.startswith("SHA256=") and len(digest) == len("SHA256=") + 64, digest
    return digest


def _get_packet_pts_times(media_path: Path, stream_selector: str) -> list[float]:
    ffprobe = resolve_binary("ffprobe")
    result = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-select_streams",
            stream_selector,
            "-show_entries",
            "packet=pts_time",
            "-of",
            "json",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        creationflags=_CREATE_NO_WINDOW,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    pts_values: list[float] = []
    for pkt in payload.get("packets", []):
        raw = pkt.get("pts_time")
        if raw is not None and raw != "N/A":
            pts_values.append(float(raw))
    return pts_values


class TestRemuxEngineEndToEnd:
    """Real FFmpeg execution tests for RemuxEngine."""

    def test_engine_scenarios_1_and_15_no_reencode_and_progress(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video(
            "primary_1080p.mkv",
            width=1920,
            height=1080,
            fps="24000/1001",
            duration=1.5,
            audio_specs=[
                {
                    "codec": "aac",
                    "language": "eng",
                    "title": "English Original",
                    "channels": 2,
                    "default": True,
                }
            ],
        )
        secondary_path = media_factory.make_video(
            "secondary_720p.mkv",
            width=1280,
            height=720,
            fps="24000/1001",
            duration=1.5,
            audio_specs=[
                {
                    "codec": "ac3",
                    "language": "spa",
                    "title": "Audio Latino",
                    "channels": 6,
                    "default": False,
                }
            ],
        )
        output_path = tmp_path / "out_dual.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        engine = RemuxEngine()
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                title="Español Latino",
                language="spa",
                is_default=True,
            ),
            output_path=output_path,
        )

        progress_updates: list[RemuxProgress] = []
        result = engine.execute(job, progress_callback=progress_updates.append)

        assert result.status == JobStatus.COMPLETED
        assert result.output_path == output_path.resolve()
        assert result.temp_path_preserved is None
        assert result.validation_report is not None
        assert result.validation_report.is_valid is True
        assert output_path.is_file()
        assert list(tmp_path.glob("*.tmp.mkv")) == []
        assert progress_updates and progress_updates[-1].percent == 100.0

        # Scenario 15: prove compressed video bitstream is identical bit-for-bit.
        assert _get_video_stream_sha256(output_path) == _get_video_stream_sha256(primary_path)

        out_media = analyzer.analyze(output_path, require_video=True)
        assert "matroska" in out_media.format_name
        assert out_media.primary_video is not None
        assert out_media.primary_video.resolution_label == "1920x1080"
        assert len(out_media.audio_tracks) == 2
        assert out_media.audio_tracks[0].language == "spa"
        assert out_media.audio_tracks[0].codec_name == "ac3"
        assert out_media.audio_tracks[0].channels == 6
        assert out_media.audio_tracks[0].title == "Español Latino"
        assert out_media.audio_tracks[0].is_default is True
        assert out_media.audio_tracks[1].language == "eng"
        assert out_media.audio_tracks[1].codec_name == "aac"
        assert out_media.audio_tracks[1].is_default is False

    def test_engine_scenarios_2_7_8_multi_audio_subs_and_attachment(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        att_file = tmp_path / "notes_font.ttf"
        att_file.write_bytes(b"\x00\x01\x00\x00font-stub")

        primary_path = media_factory.make_video(
            "primary_multi.mkv",
            width=1920,
            height=1080,
            duration=1.5,
            audio_specs=[
                {"codec": "ac3", "language": "eng", "channels": 6, "default": True},
                {"codec": "aac", "language": "jpn", "channels": 2, "default": False},
            ],
            subtitle_specs=[
                {"codec": "srt", "language": "eng"},
                {"codec": "ass", "language": "spa"},
            ],
            attachment=(att_file, "font/ttf"),
        )
        secondary_path = media_factory.make_video(
            "secondary_opus.mkv",
            width=1280,
            height=720,
            duration=1.5,
            audio_specs=[
                {"codec": "libopus", "language": "spa", "channels": 2, "sample_rate": 48000}
            ],
        )
        output_path = tmp_path / "out_multi.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        engine = RemuxEngine()
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                is_default=False,
            ),
            output_path=output_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        out_media = analyzer.analyze(output_path, require_video=True)
        assert [a.codec_name for a in out_media.audio_tracks] == ["ac3", "aac", "opus"]
        assert out_media.audio_tracks[0].is_default is True
        assert out_media.audio_tracks[2].is_default is False
        assert [s.codec_name for s in out_media.subtitle_tracks] == ["subrip", "ass"]
        assert len(out_media.attachments) == 1
        assert out_media.attachments[0].filename == "notes_font.ttf"

    def test_engine_mp4_mov_text_converts_without_video_reencode(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video(
            "primary_mp4.mp4",
            width=1280,
            height=720,
            duration=1.2,
            subtitle_specs=[{"codec": "mov_text", "language": "eng", "text": "Hello MP4"}],
        )
        secondary_path = media_factory.make_audio_only(
            "secondary_lat.mka", codec="ac3", language="spa", duration=1.2
        )
        output_path = tmp_path / "out_from_mp4.mkv"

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
            output_path=output_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        assert _get_video_stream_sha256(output_path) == _get_video_stream_sha256(primary_path)
        out_media = analyzer.analyze(output_path)
        assert len(out_media.subtitle_tracks) == 1
        assert out_media.subtitle_tracks[0].codec_name == "subrip"

    def test_engine_scenario_10_blocks_existing_output_without_overwrite(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video("a.mkv", width=640, height=360, duration=1.0)
        secondary_path = media_factory.make_audio_only("b.mka", duration=1.0)
        output_path = tmp_path / "existing.mkv"
        output_path.write_bytes(b"keep-me-intact")

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)
        engine = RemuxEngine()

        with pytest.raises(OutputFileExistsError):
            engine.prepare_job(
                primary_file=primary,
                secondary_file=secondary,
                track_config=NewTrackConfig(
                    source_stream_index=secondary.audio_tracks[0].stream_index
                ),
                output_path=output_path,
                overwrite=False,
            )
        assert output_path.read_bytes() == b"keep-me-intact"

        job_overwrite = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index
            ),
            output_path=output_path,
            overwrite=True,
        )
        result = engine.execute(job_overwrite)
        assert result.status == JobStatus.COMPLETED
        assert output_path.read_bytes() != b"keep-me-intact"

    def test_engine_scenario_11_cancellation_cleans_temp_file(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        # Part A: cancel a real slow FFmpeg process mid-flight.
        ffmpeg = resolve_binary("ffmpeg")
        cancel_ev = threading.Event()
        slow_out = tmp_path / "slow.mkv"
        slow_cmd = [
            str(ffmpeg),
            "-hide_banner",
            "-y",
            "-progress",
            "pipe:1",
            "-nostats",
            "-loglevel",
            "error",
            "-re",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=10:duration=15",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-f",
            "matroska",
            str(slow_out),
        ]
        timer = threading.Timer(0.3, cancel_ev.set)
        timer.start()
        try:
            with pytest.raises(FFmpegCancelledError):
                FFmpegManager().run(slow_cmd, total_duration_sec=15.0, cancel_event=cancel_ev)
        finally:
            timer.cancel()

        # Part B: cancel via RemuxEngine ensures CANCELLED status and temp cleanup.
        primary_path = media_factory.make_video("ca.mkv", width=640, height=360, duration=1.0)
        secondary_path = media_factory.make_audio_only("cb.mka", duration=1.0)
        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        engine = RemuxEngine()
        output_path = tmp_path / "cancelled.mkv"
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index
            ),
            output_path=output_path,
        )
        # Simulate partial temp file created before cancellation.
        job.temp_path.write_bytes(b"partial-temp-data")
        pre_cancelled = threading.Event()
        pre_cancelled.set()

        result = engine.execute(job, cancel_event=pre_cancelled)
        assert result.status == JobStatus.CANCELLED
        assert result.output_path is None
        assert not job.temp_path.exists()
        assert not output_path.exists()

    def test_engine_scenario_12_missing_ffmpeg_raises_binary_not_found(
        self,
        media_factory: MediaFactory,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        primary_path = media_factory.make_video("ma.mkv", width=640, height=360, duration=1.0)
        secondary_path = media_factory.make_audio_only("mb.mka", duration=1.0)
        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        monkeypatch.setattr(shutil, "which", lambda name: None)
        engine = RemuxEngine(ffmpeg_manager=FFmpegManager(configured_path="", executable_dir=tmp_path))
        with pytest.raises(BinaryNotFoundError):
            engine.prepare_job(
                primary_file=primary,
                secondary_file=secondary,
                track_config=NewTrackConfig(
                    source_stream_index=secondary.audio_tracks[0].stream_index
                ),
                output_path=tmp_path / "out.mkv",
            )

    def test_engine_scenario_13_positive_and_negative_sync_offsets(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video("oa.mkv", width=640, height=360, duration=2.5)
        secondary_path = media_factory.make_audio_only(
            "ob.mka", codec="ac3", language="spa", duration=2.5
        )
        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)
        engine = RemuxEngine()

        # Positive +500 ms delays new audio while primary video stays at PTS ~0.000.
        pos_out = tmp_path / "offset_pos.mkv"
        pos_job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                sync_offset_ms=500,
            ),
            output_path=pos_out,
        )
        pos_res = engine.execute(pos_job)
        assert pos_res.status == JobStatus.COMPLETED

        pos_v_pts = _get_packet_pts_times(pos_out, "v:0")
        pos_a0_pts = _get_packet_pts_times(pos_out, "a:0")
        assert pos_v_pts[0] <= 0.05
        assert 0.40 <= pos_a0_pts[0] <= 0.65

        # Negative -500 ms trims start of secondary audio; primary video stays at PTS ~0.000.
        neg_out = tmp_path / "offset_neg.mkv"
        neg_job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                sync_offset_ms=-500,
            ),
            output_path=neg_out,
        )
        neg_res = engine.execute(neg_job)
        assert neg_res.status == JobStatus.COMPLETED

        neg_v_pts = _get_packet_pts_times(neg_out, "v:0")
        neg_a0_pts = _get_packet_pts_times(neg_out, "a:0")
        assert neg_v_pts[0] <= 0.05
        span_seconds = neg_a0_pts[-1] - neg_a0_pts[0]
        assert span_seconds <= 2.15

    def test_engine_concurrency_guard(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video("la.mkv", width=640, height=360, duration=1.0)
        secondary_path = media_factory.make_audio_only("lb.mka", duration=1.0)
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
            output_path=tmp_path / "locked.mkv",
        )
        with engine._execution_lock:
            with pytest.raises(RemuxEngineError):
                engine.execute(job)

    def test_engine_validation_failure_preserves_temp_and_skips_promotion(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video("va.mkv", width=640, height=360, duration=1.0)
        secondary_path = media_factory.make_audio_only("vb.mka", duration=1.0)
        output_path = tmp_path / "never_promoted.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        def _failing_validator(job, candidate_path: Path) -> ValidationReport:
            return ValidationReport(
                is_valid=False,
                checks=(
                    ValidationCheck(
                        name="simulated_failure",
                        passed=False,
                        expected="valid output",
                        actual="corrupted",
                        message="Simulated post-remux mismatch.",
                    ),
                ),
                inspected_path=candidate_path,
                analyzed_output=None,
                preserved_temp_path=candidate_path,
                summary_message="Simulated validation failure.",
            )

        engine = RemuxEngine(output_validator=_failing_validator)
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index
            ),
            output_path=output_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.ERROR
        assert result.output_path is None
        assert not output_path.exists()
        assert result.temp_path_preserved is not None
        assert result.temp_path_preserved.is_file()
        assert result.validation_report is not None
        assert result.validation_report.is_valid is False

    def test_engine_scenario_4_secondary_multi_audio_imports_only_selected_track(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video(
            "s4_primary.mkv",
            width=1920,
            height=1080,
            duration=1.5,
            audio_specs=[{"codec": "aac", "language": "eng", "channels": 2, "default": True}],
        )
        secondary_path = media_factory.make_video(
            "s4_secondary.mp4",
            width=1280,
            height=720,
            duration=1.5,
            audio_specs=[
                {"codec": "aac", "language": "eng", "title": "English", "channels": 2},
                {"codec": "aac", "language": "spa", "title": "Castellano", "channels": 2},
                {"codec": "ac3", "language": "spa", "title": "Latino", "channels": 6},
            ],
        )
        out_path = tmp_path / "s4_out.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)
        engine = RemuxEngine()

        with pytest.raises(TrackSelectionError):
            engine.prepare_job(
                primary_file=primary,
                secondary_file=secondary,
                track_config=NewTrackConfig(source_stream_index=None),
                output_path=out_path,
            )

        chosen = secondary.audio_tracks[2]
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=chosen.stream_index,
                title="Español Latino",
                language="spa",
                is_default=True,
            ),
            output_path=out_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        assert result.validation_report is not None and result.validation_report.is_valid is True
        out_media = analyzer.analyze(out_path, require_video=True)
        assert len(out_media.audio_tracks) == 2
        assert out_media.audio_tracks[0].language == "spa"
        assert out_media.audio_tracks[0].codec_name == "ac3"
        assert out_media.audio_tracks[0].channels == 6
        assert out_media.audio_tracks[0].title == "Español Latino"
        assert out_media.audio_tracks[1].language == "eng"
        assert out_media.audio_tracks[1].codec_name == "aac"
        assert out_media.audio_tracks[1].channels == 2

    def test_engine_scenario_5_unspecified_secondary_language_remuxes_as_spa(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video(
            "s5_primary.mkv",
            width=1920,
            height=1080,
            duration=1.2,
            audio_specs=[{"codec": "aac", "language": "eng", "default": True}],
        )
        secondary_path = media_factory.make_video(
            "s5_secondary_und.mkv",
            width=1280,
            height=720,
            duration=1.2,
            audio_specs=[{"codec": "ac3", "language": None, "channels": 2}],
        )
        out_path = tmp_path / "s5_out.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)
        assert secondary.audio_tracks[0].is_language_unspecified is True

        engine = RemuxEngine()
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                title="Español Latino",
                language="spa",
                is_default=True,
            ),
            output_path=out_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        assert result.validation_report is not None and result.validation_report.is_valid is True
        out_media = analyzer.analyze(out_path)
        assert out_media.audio_tracks[0].language == "spa"
        assert out_media.audio_tracks[0].title == "Español Latino"

    def test_engine_scenario_6_different_durations_requires_confirmation_then_succeeds(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        primary_path = media_factory.make_video(
            "s6_primary_short.mkv", width=640, height=360, duration=1.5
        )
        secondary_path = media_factory.make_video(
            "s6_secondary_long.mkv", width=640, height=360, duration=4.5
        )
        out_path = tmp_path / "s6_out.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)
        engine = RemuxEngine()

        with pytest.raises(SyncValidationError):
            engine.prepare_job(
                primary_file=primary,
                secondary_file=secondary,
                track_config=NewTrackConfig(
                    source_stream_index=secondary.audio_tracks[0].stream_index
                ),
                output_path=out_path,
                warnings_confirmed=False,
            )

        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index
            ),
            output_path=out_path,
            warnings_confirmed=True,
        )
        result = engine.execute(job)
        assert result.status == JobStatus.COMPLETED
        assert result.validation_report is not None and result.validation_report.is_valid is True

    def test_engine_windows_unicode_spaces_special_chars_and_source_immutability(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        special_dir = tmp_path / "Película (2026) [1080p] & Extras"
        special_dir.mkdir(parents=True)

        primary_src = media_factory.make_video(
            "tmp_primary.mov",
            width=1920,
            height=1080,
            duration=1.2,
            audio_specs=[{"codec": "aac", "language": "eng", "channels": 2, "default": True}],
        )
        secondary_src = media_factory.make_video(
            "tmp_secondary.mp4",
            width=1280,
            height=720,
            duration=1.2,
            audio_specs=[{"codec": "ac3", "language": "spa", "channels": 2}],
        )

        primary_path = special_dir / "Video Principal ñáéíóú (1080p).mov"
        secondary_path = special_dir / "Audio Español Latino & Más (720p).mp4"
        output_path = special_dir / "Salida Final [Dual 1080p] ñáéíóú.mkv"
        primary_src.replace(primary_path)
        secondary_src.replace(secondary_path)

        primary_hash_before = hashlib.sha256(primary_path.read_bytes()).hexdigest()
        secondary_hash_before = hashlib.sha256(secondary_path.read_bytes()).hexdigest()
        video_stream_hash_before = _get_video_stream_sha256(primary_path)

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        engine = RemuxEngine()
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                title="Español Latino",
                language="spa",
                is_default=True,
            ),
            output_path=output_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        assert result.validation_report is not None and result.validation_report.is_valid is True
        assert output_path.is_file()
        assert _get_video_stream_sha256(output_path) == video_stream_hash_before
        assert hashlib.sha256(primary_path.read_bytes()).hexdigest() == primary_hash_before
        assert hashlib.sha256(secondary_path.read_bytes()).hexdigest() == secondary_hash_before

    def test_engine_omits_attached_pic_cover_art_and_keeps_single_video_stream(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        ffmpeg = resolve_binary("ffmpeg")
        cover_jpg = tmp_path / "cover.jpg"
        gen_cover = subprocess.run(
            [
                str(ffmpeg),
                "-hide_banner",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=64x64:d=1",
                "-frames:v",
                "1",
                str(cover_jpg),
            ],
            capture_output=True,
            text=True,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
            timeout=30,
        )
        assert gen_cover.returncode == 0, gen_cover.stderr

        base_primary = media_factory.make_video(
            "base_primary.mkv",
            width=640,
            height=360,
            duration=1.2,
            audio_specs=[{"codec": "aac", "language": "eng", "default": True}],
        )
        primary_with_cover = tmp_path / "primary_with_cover.mkv"
        attach_res = subprocess.run(
            [
                str(ffmpeg),
                "-hide_banner",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(base_primary),
                "-i",
                str(cover_jpg),
                "-map",
                "0",
                "-map",
                "1:0",
                "-c",
                "copy",
                "-disposition:v:1",
                "attached_pic",
                "-metadata:s:v:1",
                "mimetype=image/jpeg",
                "-metadata:s:v:1",
                "filename=cover.jpg",
                "-f",
                "matroska",
                str(primary_with_cover),
            ],
            capture_output=True,
            text=True,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
            timeout=30,
        )
        assert attach_res.returncode == 0, attach_res.stderr

        # Wait: verify whether FFmpeg wrote cover.jpg as attached_pic; if not, test
        # MediaAnalyzer/RemuxEngine with an explicit attached_pic snapshot too.
        secondary_path = media_factory.make_video(
            "cover_secondary.mkv",
            width=640,
            height=360,
            duration=1.2,
            audio_specs=[{"codec": "ac3", "language": "spa", "channels": 2}],
        )
        output_path = tmp_path / "cover_out.mkv"

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_with_cover, require_video=True)
        # Ensure we test the exact attached_pic scenario even if FFmpeg's muxer
        # normalizes disposition=0 on synthetic fixture generation.
        from dataclasses import replace

        if not primary.attached_pics and len(primary.video_tracks) == 2:
            primary = replace(
                primary,
                video_tracks=(primary.video_tracks[0],),
                attached_pics=(replace(primary.video_tracks[1], is_attached_pic=True),),
            )
        assert len(primary.attached_pics) == 1

        secondary = analyzer.analyze(secondary_path, require_audio=True)
        engine = RemuxEngine()
        job = engine.prepare_job(
            primary_file=primary,
            secondary_file=secondary,
            track_config=NewTrackConfig(
                source_stream_index=secondary.audio_tracks[0].stream_index,
                title="Español Latino",
                language="spa",
                is_default=True,
            ),
            output_path=output_path,
        )
        result = engine.execute(job)

        assert result.status == JobStatus.COMPLETED
        assert result.validation_report is not None and result.validation_report.is_valid is True
        assert any("portada" in w.lower() for w in result.warnings)
        out_media = analyzer.analyze(output_path, require_video=True)
        assert len(out_media.video_tracks) == 1
        assert out_media.video_tracks[0].codec_name == "h264"
        assert out_media.audio_tracks[0].language == "spa"
        assert out_media.audio_tracks[0].is_default is True
        assert out_media.audio_tracks[1].language == "eng"
        assert out_media.audio_tracks[1].is_default is False
        assert _get_video_stream_sha256(output_path) == _get_video_stream_sha256(base_primary)
