"""Tests for Phase 2 multimedia analysis (FFprobeManager + MediaAnalyzer + models)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from core import FFprobeManager, InvalidMediaFileError, MediaAnalyzer
from models import TrackType
from tests.conftest import MediaFactory
from utils import BinaryNotFoundError, MediaFileNotFoundError


class TestRealMediaAnalysis:
    """Integration tests inspecting real synthetic media clips via FFprobe."""

    def test_scenario_1_1080p_single_audio_track(self, media_factory: MediaFactory) -> None:
        mkv = media_factory.make_video(
            "movie_1080p_single.mkv",
            width=1920,
            height=1080,
            fps="24000/1001",
            duration=1.5,
            audio_specs=[
                {
                    "codec": "aac",
                    "language": "eng",
                    "title": "English Stereo",
                    "channels": 2,
                    "sample_rate": 48000,
                    "default": True,
                }
            ],
            global_tags={"title": "Test Feature 1080p"},
        )

        analyzer = MediaAnalyzer()
        media = analyzer.analyze(mkv, require_video=True)

        assert media.has_video is True
        assert media.has_audio is True
        assert "matroska" in media.format_name
        assert media.size_bytes > 0
        assert media.duration_seconds is not None and 1.3 <= media.duration_seconds <= 2.0
        assert media.global_tags.get("title") == "Test Feature 1080p"

        video = media.primary_video
        assert video is not None
        assert video.track_type == TrackType.VIDEO
        assert video.codec_name == "h264"
        assert video.resolution_label == "1920x1080"
        assert media.resolution_tier == "1080p"
        assert video.fps_float is not None and abs(video.fps_float - 23.976) < 0.05

        assert len(media.audio_tracks) == 1
        audio = media.audio_tracks[0]
        assert audio.codec_name == "aac"
        assert audio.language == "eng"
        assert audio.title == "English Stereo"
        assert audio.channels == 2
        assert audio.sample_rate == 48000
        assert audio.is_default is True
        assert audio.is_language_unspecified is False

    def test_scenario_2_1080p_multiple_audio_subs_and_attachment(
        self, media_factory: MediaFactory, tmp_path: Path
    ) -> None:
        font_stub = tmp_path / "dummy_font.ttf"
        font_stub.write_bytes(b"\x00\x01\x00\x00dummy-font-bytes")

        mkv = media_factory.make_video(
            "movie_1080p_multi.mkv",
            width=1920,
            height=1080,
            fps="24/1",
            duration=1.5,
            audio_specs=[
                {
                    "codec": "ac3",
                    "language": "eng",
                    "title": "English 5.1",
                    "channels": 6,
                    "sample_rate": 48000,
                    "freq": 440,
                    "default": True,
                },
                {
                    "codec": "aac",
                    "language": "jpn",
                    "title": "Japanese Stereo",
                    "channels": 2,
                    "sample_rate": 48000,
                    "freq": 550,
                    "default": False,
                },
                {
                    "codec": "aac",
                    "language": "eng",
                    "title": "Director Commentary",
                    "channels": 2,
                    "sample_rate": 44100,
                    "freq": 660,
                    "default": False,
                },
            ],
            subtitle_specs=[
                {"codec": "srt", "language": "eng", "title": "English SRT"},
                {"codec": "ass", "language": "spa", "title": "Spanish ASS"},
            ],
            attachment=(font_stub, "font/ttf"),
            global_tags={"title": "Multi Track Movie"},
        )

        media = MediaAnalyzer().analyze(mkv, require_video=True)

        assert len(media.audio_tracks) == 3
        assert [t.relative_index for t in media.audio_tracks] == [0, 1, 2]
        assert [t.codec_name for t in media.audio_tracks] == ["ac3", "aac", "aac"]
        assert [t.language for t in media.audio_tracks] == ["eng", "jpn", "eng"]
        assert [t.channels for t in media.audio_tracks] == [6, 2, 2]
        assert media.audio_tracks[2].sample_rate == 44100
        assert media.audio_tracks[2].title == "Director Commentary"

        assert len(media.subtitle_tracks) == 2
        assert [s.codec_name for s in media.subtitle_tracks] == ["subrip", "ass"]
        assert [s.language for s in media.subtitle_tracks] == ["eng", "spa"]

        assert len(media.attachments) == 1
        assert media.attachments[0].filename == "dummy_font.ttf"
        assert media.attachments[0].mimetype == "font/ttf"

    def test_widescreen_cropped_1080p_mp4_tier(self, media_factory: MediaFactory) -> None:
        mp4 = media_factory.make_video(
            "widescreen_1920x800.mp4",
            width=1920,
            height=800,
            fps="24000/1001",
            duration=1.2,
        )

        media = MediaAnalyzer().analyze(mp4, require_video=True)
        assert media.primary_video is not None
        assert media.primary_video.resolution_label == "1920x800"
        assert media.resolution_tier == "1080p"

    def test_scenario_5_audio_with_unspecified_language(
        self, media_factory: MediaFactory
    ) -> None:
        secondary = media_factory.make_video(
            "secondary_no_lang.mkv",
            width=1280,
            height=720,
            fps="24000/1001",
            duration=1.2,
            audio_specs=[
                {
                    "codec": "ac3",
                    "language": None,
                    "channels": 2,
                    "sample_rate": 48000,
                }
            ],
        )

        media = MediaAnalyzer().analyze(secondary, require_audio=True)
        assert media.resolution_tier == "720p"
        assert len(media.audio_tracks) == 1
        audio = media.audio_tracks[0]
        assert audio.is_language_unspecified is True
        assert audio.codec_name == "ac3"
        assert audio.channels == 2
        assert audio.sample_rate == 48000

    def test_audio_only_guards(self, media_factory: MediaFactory) -> None:
        audio_file = media_factory.make_audio_only("track_only.mka", codec="aac", language="spa")
        analyzer = MediaAnalyzer()

        media = analyzer.analyze(audio_file, require_audio=True)
        assert media.has_video is False
        assert media.has_audio is True
        assert media.resolution_tier == "unknown"

        with pytest.raises(InvalidMediaFileError):
            analyzer.analyze(audio_file, require_video=True)


class TestIncompleteMetadataAndErrors:
    """Unit tests for incomplete Matroska JSON tags, cover art, and failure modes."""

    def test_parse_incomplete_matroska_tags_and_attached_pic(self) -> None:
        probe_payload = {
            "format": {
                "format_name": "matroska,webm",
                "size": "123456",
                "duration": "5405.500000",
                "bit_rate": "N/A",
                "tags": {"title": "Legacy Release"},
            },
            "chapters": [{"id": 1}, {"id": 2}],
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 1920,
                    "height": 1038,
                    "avg_frame_rate": "0/0",
                    "r_frame_rate": "25/1",
                    "disposition": {"default": 1, "attached_pic": 0},
                    "tags": {"DURATION": "01:30:05.500000000", "BPS": "4500000"},
                },
                {
                    "index": 1,
                    "codec_type": "video",
                    "codec_name": "mjpeg",
                    "width": 600,
                    "height": 900,
                    "avg_frame_rate": "0/0",
                    "r_frame_rate": "0/0",
                    "disposition": {"attached_pic": 1},
                    "tags": {"filename": "cover.jpg"},
                },
                {
                    "index": 2,
                    "codec_type": "audio",
                    "codec_name": "ac3",
                    "channels": 6,
                    "sample_rate": "48000",
                    "disposition": {"default": 0},
                    "tags": {"DURATION-eng": "01:30:05.250000000"},
                },
                {
                    "index": 3,
                    "codec_type": "data",
                    "codec_name": "bin_data",
                    "tags": {"handler_name": "TimeCode"},
                },
            ],
        }

        media = MediaAnalyzer.parse_probe_data(Path("sample.mkv"), probe_payload)

        assert media.chapters_count == 2
        assert media.bit_rate is None
        assert len(media.video_tracks) == 1
        assert len(media.attached_pics) == 1
        assert media.attached_pics[0].relative_index == 1

        video = media.primary_video
        assert video is not None
        assert video.fps_rational == "25/1"
        assert video.fps_float == 25.0
        assert video.duration_seconds == pytest.approx(5405.5, rel=1e-6)
        assert video.bit_rate == 4_500_000

        audio = media.audio_tracks[0]
        assert audio.is_language_unspecified is True
        assert audio.duration_seconds == pytest.approx(5405.25, rel=1e-6)
        assert len(media.other_tracks) == 1

    def test_scenario_9_missing_file_raises_without_running_ffprobe(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        called = False

        def fail_if_called(*args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("FFprobe should not be invoked for missing files")

        monkeypatch.setattr("core.ffprobe_manager.subprocess.run", fail_if_called)

        analyzer = MediaAnalyzer(FFprobeManager(executable_dir=tmp_path))
        with pytest.raises(MediaFileNotFoundError):
            analyzer.analyze(tmp_path / "missing_movie.mkv")
        assert called is False

    def test_corrupt_fake_media_file_raises_invalid_media_error(self, tmp_path: Path) -> None:
        fake_mkv = tmp_path / "not_really_video.mkv"
        fake_mkv.write_text("this is plain text, not matroska", encoding="utf-8")

        with pytest.raises(InvalidMediaFileError):
            MediaAnalyzer().analyze(fake_mkv)

    def test_scenario_12_missing_ffprobe_raises_binary_not_found(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sample = tmp_path / "dummy.mkv"
        sample.write_bytes(b"placeholder")
        monkeypatch.setattr(shutil, "which", lambda name: None)

        manager = FFprobeManager(configured_path="", executable_dir=tmp_path)
        with pytest.raises(BinaryNotFoundError):
            MediaAnalyzer(manager).analyze(sample)
