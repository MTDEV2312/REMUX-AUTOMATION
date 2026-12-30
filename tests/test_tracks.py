"""Unit and integration tests for Phase 3 track selection and mapping planner."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import (
    IncompatibleTrackError,
    MediaAnalyzer,
    TrackManager,
    TrackSelectionError,
)
from models import (
    AttachmentInfo,
    MediaFile,
    MediaTrack,
    NewTrackConfig,
    SubtitleAction,
    TrackType,
)
from tests.conftest import MediaFactory


def _make_video_track(
    stream_index: int = 0,
    relative_index: int = 0,
    width: int = 1920,
    height: int = 1080,
    codec: str = "h264",
    is_default: bool = True,
    is_attached_pic: bool = False,
) -> MediaTrack:
    return MediaTrack(
        stream_index=stream_index,
        relative_index=relative_index,
        track_type=TrackType.VIDEO,
        codec_name=codec,
        width=width,
        height=height,
        fps_rational="24000/1001",
        fps_float=23.976,
        is_default=is_default,
        is_attached_pic=is_attached_pic,
    )


def _make_audio_track(
    stream_index: int,
    relative_index: int,
    codec: str = "aac",
    language: str | None = "eng",
    title: str | None = None,
    channels: int = 2,
    sample_rate: int = 48000,
    is_default: bool = False,
) -> MediaTrack:
    dispositions = {"default": is_default}
    return MediaTrack(
        stream_index=stream_index,
        relative_index=relative_index,
        track_type=TrackType.AUDIO,
        codec_name=codec,
        language=language,
        title=title,
        channels=channels,
        channel_layout="stereo" if channels == 2 else "5.1",
        sample_rate=sample_rate,
        is_default=is_default,
        dispositions=dispositions,
    )


def _make_sub_track(
    stream_index: int,
    relative_index: int,
    codec: str = "subrip",
    language: str | None = "eng",
) -> MediaTrack:
    return MediaTrack(
        stream_index=stream_index,
        relative_index=relative_index,
        track_type=TrackType.SUBTITLE,
        codec_name=codec,
        language=language,
    )


class TestTrackSelectionAndMapping:
    """Verify explicit manual selection, mapping order, dispositions, and metadata."""

    def test_scenario_3_secondary_single_latino_audio(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(_make_audio_track(1, 0, codec="aac", language="eng", is_default=True),),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0, width=1280, height=720),),
            audio_tracks=(
                _make_audio_track(
                    1, 0, codec="ac3", language="spa", title="Audio Latino", channels=6
                ),
            ),
        )

        manager = TrackManager()
        candidates = manager.list_secondary_audio_candidates(secondary)
        assert len(candidates) == 1
        assert candidates[0].stream_index == 1
        assert candidates[0].codec_name == "ac3"
        assert candidates[0].channels == 6
        assert candidates[0].language_display == "spa"

        plan = manager.build_track_plan(
            primary,
            secondary,
            NewTrackConfig(source_stream_index=1),
        )
        assert plan.new_audio_output_index == 0
        assert plan.selected_secondary_track.stream_index == 1
        args = list(plan.ffmpeg_mapping_args)
        assert args == [
            "-map", "0:0",
            "-map", "1:1",
            "-map", "0:1",
            "-map_metadata", "0",
            "-map_chapters", "0",
            "-c:v", "copy",
            "-c:a", "copy",
            "-disposition:v:0", "default",
            "-disposition:a:0", "default",
            "-disposition:a:1", "-default",
            "-metadata:s:a:0", "language=spa",
            "-metadata:s:a:0", "title=Español Latino",
        ]

    def test_scenario_4_secondary_multiple_audios_forbids_auto_selection(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(_make_audio_track(1, 0, language="eng", is_default=True),),
        )
        secondary = MediaFile(
            path=Path("B.mp4"),
            size_bytes=600,
            format_name="mov,mp4",
            video_tracks=(_make_video_track(0, 0, width=1280, height=720),),
            audio_tracks=(
                _make_audio_track(1, 0, language="eng", title="English"),
                _make_audio_track(2, 1, language="spa", title="Castellano"),
                _make_audio_track(3, 2, language="spa", title="Latino"),
            ),
        )

        manager = TrackManager()
        # Must refuse to guess even though Spanish tracks exist.
        with pytest.raises(TrackSelectionError):
            manager.build_track_plan(
                primary,
                secondary,
                NewTrackConfig(source_stream_index=None),
            )

        plan = manager.build_track_plan(
            primary,
            secondary,
            NewTrackConfig(source_stream_index=3, is_default=False),
        )
        args = list(plan.ffmpeg_mapping_args)
        assert "-map" in args
        assert "1:3" in args
        assert "1:1" not in args
        assert "1:2" not in args
        # Original disposition untouched when new track is not default.
        assert "-disposition:a:0" not in args
        assert args[args.index("-disposition:a:1") + 1] == "0"

    def test_scenario_5_unspecified_language_display_and_override(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(_make_audio_track(1, 0, language="eng"),),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            audio_tracks=(
                _make_audio_track(0, 0, codec="ac3", language=None),
                _make_audio_track(1, 1, codec="aac", language="und"),
            ),
        )

        manager = TrackManager()
        candidates = manager.list_secondary_audio_candidates(secondary)
        assert [c.language_display for c in candidates] == ["Unspecified", "Unspecified"]

        plan = manager.build_track_plan(
            primary,
            secondary,
            NewTrackConfig(
                source_stream_index=0,
                language="SPA",
                title="  Español Latino  ",
                is_default=True,
            ),
        )
        args = list(plan.ffmpeg_mapping_args)
        assert "language=spa" in args
        assert "title=Español Latino" in args

    def test_scenario_7_different_audio_codecs_preserve_stream_copy(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(_make_audio_track(1, 0, codec="aac", language="eng"),),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            audio_tracks=(_make_audio_track(0, 0, codec="eac3", language="spa", channels=6),),
        )

        plan = TrackManager().build_track_plan(
            primary, secondary, NewTrackConfig(source_stream_index=0)
        )
        args = list(plan.ffmpeg_mapping_args)
        v_idx = args.index("-c:v")
        a_idx = args.index("-c:a")
        assert args[v_idx + 1] == "copy"
        assert args[a_idx + 1] == "copy"

    def test_scenario_8_subtitles_copy_convert_and_skip(self) -> None:
        primary = MediaFile(
            path=Path("A.mp4"),
            size_bytes=1000,
            format_name="mov,mp4",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(_make_audio_track(1, 0, language="eng", is_default=True),),
            subtitle_tracks=(
                _make_sub_track(2, 0, codec="subrip", language="eng"),
                _make_sub_track(3, 1, codec="ass", language="spa"),
                _make_sub_track(4, 2, codec="mov_text", language="fre"),
                _make_sub_track(5, 3, codec="eia_608", language="eng"),
            ),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            audio_tracks=(_make_audio_track(0, 0, codec="ac3", language="spa"),),
        )

        plan = TrackManager().build_track_plan(
            primary, secondary, NewTrackConfig(source_stream_index=0)
        )
        assert [item.action for item in plan.subtitle_plan] == [
            SubtitleAction.COPY,
            SubtitleAction.COPY,
            SubtitleAction.CONVERT_SRT,
            SubtitleAction.SKIP,
        ]
        assert [item.output_subtitle_index for item in plan.subtitle_plan] == [0, 1, 2, None]

        args = list(plan.ffmpeg_mapping_args)
        assert "0:2" in args and "0:3" in args and "0:4" in args
        assert "0:5" not in args
        assert args[args.index("-c:s:0") + 1] == "copy"
        assert args[args.index("-c:s:1") + 1] == "copy"
        assert args[args.index("-c:s:2") + 1] == "srt"
        assert len(plan.warnings) == 2

    def test_disposition_clears_only_default_original_tracks(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(
                _make_audio_track(1, 0, language="eng", is_default=True),
                _make_audio_track(2, 1, language="jpn", is_default=False),
            ),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            audio_tracks=(_make_audio_track(0, 0, language="spa", is_default=True),),
        )

        manager = TrackManager()
        plan_default = manager.build_track_plan(
            primary, secondary, NewTrackConfig(source_stream_index=0, is_default=True)
        )
        args_default = list(plan_default.ffmpeg_mapping_args)
        assert args_default[args_default.index("-disposition:a:0") + 1] == "default"
        assert "-disposition:a:1" in args_default
        assert args_default[args_default.index("-disposition:a:1") + 1] == "-default"
        assert "-disposition:a:2" not in args_default

        plan_non_default = manager.build_track_plan(
            primary, secondary, NewTrackConfig(source_stream_index=0, is_default=False)
        )
        args_non_default = list(plan_non_default.ffmpeg_mapping_args)
        assert "-disposition:a:0" not in args_non_default
        assert "-disposition:a:1" not in args_non_default
        assert args_non_default[args_non_default.index("-disposition:a:2") + 1] == "0"

    def test_attachments_cover_art_and_excluded_data_streams(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            attached_pics=(_make_video_track(1, 1, codec="mjpeg", is_attached_pic=True),),
            audio_tracks=(_make_audio_track(2, 0, language="eng"),),
            attachments=(AttachmentInfo(stream_index=3, filename="font.ttf", mimetype="font/ttf"),),
            other_tracks=(
                MediaTrack(
                    stream_index=4,
                    relative_index=0,
                    track_type=TrackType.DATA,
                    codec_name="bin_data",
                ),
            ),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            audio_tracks=(_make_audio_track(0, 0, language="spa"),),
        )

        plan = TrackManager().build_track_plan(
            primary, secondary, NewTrackConfig(source_stream_index=0)
        )
        assert plan.included_attached_pic_indices == ()
        assert plan.included_attachment_indices == (3,)
        assert plan.excluded_other_stream_indices == (4,)
        args = list(plan.ffmpeg_mapping_args)
        assert "0:1" not in args
        assert "0:3" in args
        assert "0:4" not in args
        assert any("4" in warning for warning in plan.warnings)
        assert any("portada" in warning.lower() or "cover" in warning.lower() for warning in plan.warnings)


class TestTrackValidationErrorsAndWarnings:
    """Verify explicit errors and warnings for invalid inputs and configurations."""

    def test_invalid_configs_and_missing_streams(self) -> None:
        primary = MediaFile(
            path=Path("A.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
            audio_tracks=(_make_audio_track(1, 0),),
        )
        secondary = MediaFile(
            path=Path("B.mkv"),
            size_bytes=500,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0, width=1280, height=720),),
            audio_tracks=(_make_audio_track(1, 0, codec="ac3", language="spa"),),
        )
        manager = TrackManager()

        # Non-audio stream index rejected.
        with pytest.raises(TrackSelectionError):
            manager.build_track_plan(primary, secondary, NewTrackConfig(source_stream_index=0))

        # Invalid language code rejected.
        with pytest.raises(TrackSelectionError):
            manager.build_track_plan(
                primary, secondary, NewTrackConfig(source_stream_index=1, language="spanish")
            )

        # Empty title rejected.
        with pytest.raises(TrackSelectionError):
            manager.build_track_plan(
                primary, secondary, NewTrackConfig(source_stream_index=1, title="   ")
            )

        # Primary without video rejected.
        no_video = MediaFile(path=Path("no_v.mka"), size_bytes=100, format_name="matroska")
        with pytest.raises(IncompatibleTrackError):
            manager.build_track_plan(no_video, secondary, NewTrackConfig(source_stream_index=1))

        # Secondary without audio rejected.
        no_audio = MediaFile(
            path=Path("no_a.mkv"),
            size_bytes=100,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0),),
        )
        with pytest.raises(IncompatibleTrackError):
            manager.build_track_plan(primary, no_audio, NewTrackConfig(source_stream_index=1))

    def test_warns_when_secondary_resolution_exceeds_primary(self) -> None:
        primary_720 = MediaFile(
            path=Path("A_720.mkv"),
            size_bytes=500,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0, width=1280, height=720),),
            audio_tracks=(_make_audio_track(1, 0),),
        )
        secondary_1080 = MediaFile(
            path=Path("B_1080.mkv"),
            size_bytes=1000,
            format_name="matroska",
            video_tracks=(_make_video_track(0, 0, width=1920, height=1080),),
            audio_tracks=(_make_audio_track(1, 0, language="spa"),),
        )

        plan = TrackManager().build_track_plan(
            primary_720, secondary_1080, NewTrackConfig(source_stream_index=1)
        )
        assert any("superior" in warning.lower() for warning in plan.warnings)


class TestTrackManagerIntegrationWithAnalyzer:
    """End-to-end planning test using real synthetic media analyzed via FFprobe."""

    def test_real_media_planning(self, media_factory: MediaFactory) -> None:
        primary_path = media_factory.make_video(
            "primary.mkv",
            width=1920,
            height=1080,
            duration=1.2,
            audio_specs=[
                {"codec": "ac3", "language": "eng", "channels": 6, "default": True},
                {"codec": "aac", "language": "jpn", "channels": 2, "default": False},
            ],
            subtitle_specs=[
                {"codec": "srt", "language": "eng"},
                {"codec": "ass", "language": "spa"},
            ],
        )
        secondary_path = media_factory.make_video(
            "secondary.mkv",
            width=1280,
            height=720,
            duration=1.2,
            audio_specs=[
                {"codec": "aac", "language": "eng", "channels": 2},
                {"codec": "ac3", "language": "spa", "title": "Castellano", "channels": 2},
                {"codec": "ac3", "language": "spa", "title": "Latino", "channels": 6},
            ],
        )

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        secondary = analyzer.analyze(secondary_path, require_audio=True)

        manager = TrackManager()
        candidates = manager.list_secondary_audio_candidates(secondary)
        assert len(candidates) == 3

        chosen = candidates[2]
        plan = manager.build_track_plan(
            primary,
            secondary,
            NewTrackConfig(source_stream_index=chosen.stream_index, is_default=True),
        )
        assert plan.new_audio_output_index == 0
        assert plan.original_audio_stream_indices == (
            primary.audio_tracks[0].stream_index,
            primary.audio_tracks[1].stream_index,
        )
        assert len(plan.subtitle_plan) == 2
        assert all(item.action == SubtitleAction.COPY for item in plan.subtitle_plan)
