"""Unit and integration tests for Phase 4 synchronization checking."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import MediaAnalyzer, SyncChecker, SyncValidationError
from models import MediaFile, MediaTrack, SyncIssueType, SyncSeverity, TrackType
from tests.conftest import MediaFactory


def _build_media(
    name: str,
    *,
    duration: float | None = 5400.0,
    video_fps: float | None = 24000.0 / 1001.0,
    include_video: bool = True,
    audio_duration: float | None = None,
) -> MediaFile:
    video_tracks = (
        (
            MediaTrack(
                stream_index=0,
                relative_index=0,
                track_type=TrackType.VIDEO,
                codec_name="h264",
                width=1920 if include_video else None,
                height=1080 if include_video else None,
                fps_float=video_fps,
                duration_seconds=duration,
                is_default=True,
            ),
        )
        if include_video
        else ()
    )
    audio_idx = 1 if include_video else 0
    audio_track = MediaTrack(
        stream_index=audio_idx,
        relative_index=0,
        track_type=TrackType.AUDIO,
        codec_name="ac3",
        language="spa",
        channels=6,
        sample_rate=48000,
        duration_seconds=audio_duration,
    )
    return MediaFile(
        path=Path(name),
        size_bytes=1024,
        format_name="matroska",
        duration_seconds=duration,
        video_tracks=video_tracks,
        audio_tracks=(audio_track,),
    )


class TestSyncClassification:
    """Verify exact classification across all 5 temporal regimes."""

    def test_aligned_sources_return_ok(self) -> None:
        primary = _build_media("A.mkv", duration=5400.0, video_fps=23.976)
        secondary = _build_media("B.mkv", duration=5400.2, video_fps=23.976)

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.NONE
        assert result.severity == SyncSeverity.OK
        assert result.requires_confirmation is False
        assert result.can_proceed is True
        SyncChecker.ensure_can_proceed(result, warnings_confirmed=False)

    def test_constant_offset_info_and_confirm_required(self) -> None:
        primary = _build_media("A.mkv", duration=5400.0, video_fps=23.976)

        small_shift = _build_media("B_small.mkv", duration=5401.2, video_fps=23.976)
        res_small = SyncChecker().evaluate(primary, small_shift, small_shift.audio_tracks[0])
        assert res_small.issue_type == SyncIssueType.CONSTANT_OFFSET
        assert res_small.severity == SyncSeverity.INFO
        assert res_small.requires_confirmation is False

        intro_shift = _build_media("B_intro.mkv", duration=5406.0, video_fps=23.976)
        res_intro = SyncChecker().evaluate(primary, intro_shift, intro_shift.audio_tracks[0])
        assert res_intro.issue_type == SyncIssueType.CONSTANT_OFFSET
        assert res_intro.severity == SyncSeverity.CONFIRM_REQUIRED
        assert res_intro.requires_confirmation is True

    def test_scenario_6_duration_mismatch_blocks_until_confirmed(self) -> None:
        primary_short = _build_media("A_4s.mkv", duration=4.0, video_fps=23.976)
        secondary_short = _build_media("B_25s.mkv", duration=25.0, video_fps=23.976)
        res_short = SyncChecker().evaluate(
            primary_short, secondary_short, secondary_short.audio_tracks[0]
        )
        assert res_short.issue_type == SyncIssueType.DURATION_MISMATCH
        assert res_short.severity == SyncSeverity.CONFIRM_REQUIRED
        assert res_short.requires_confirmation is True

        primary_long = _build_media("A_long.mkv", duration=5400.0, video_fps=23.976)
        secondary_long = _build_media("B_long.mkv", duration=5445.0, video_fps=23.976)
        res_long = SyncChecker().evaluate(
            primary_long, secondary_long, secondary_long.audio_tracks[0]
        )
        assert res_long.issue_type == SyncIssueType.DURATION_MISMATCH
        assert res_long.severity == SyncSeverity.CONFIRM_REQUIRED

        with pytest.raises(SyncValidationError):
            SyncChecker.ensure_can_proceed(res_long, warnings_confirmed=False)
        SyncChecker.ensure_can_proceed(res_long, warnings_confirmed=True)

    def test_scenario_14a_edition_difference_large_delta(self) -> None:
        primary = _build_media("Theatrical.mkv", duration=5400.0, video_fps=23.976)
        secondary = _build_media("Extended.mkv", duration=5700.0, video_fps=23.976)

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.EDITION_DIFFERENCE
        assert result.severity == SyncSeverity.CONFIRM_REQUIRED
        assert result.requires_confirmation is True
        assert any("cortes" in w.lower() or "ediciones" in w.lower() for w in result.warnings)

    def test_edition_difference_not_masked_by_small_fps_mismatch(self) -> None:
        primary = _build_media(
            "BluRay_23976.mkv", duration=5450.487, video_fps=24000.0 / 1001.0
        )
        secondary = _build_media("HDTV_24.mp4", duration=5306.218, video_fps=24.0)

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.EDITION_DIFFERENCE
        assert result.severity == SyncSeverity.CONFIRM_REQUIRED
        assert result.fps_mismatch is True
        assert result.requires_confirmation is True
        assert any("cortes" in w.lower() or "ediciones" in w.lower() for w in result.warnings)
        assert any("fps" in w.lower() for w in result.warnings)

    def test_scenario_14b_speed_difference_fps_and_pal_ratio(self) -> None:
        # Explicit 23.976 vs 25.000 fps PAL speedup.
        primary = _build_media("A_ntsc.mkv", duration=7200.0, video_fps=24000.0 / 1001.0)
        secondary_pal = _build_media("B_pal.mkv", duration=6905.1, video_fps=25.0)
        res_pal = SyncChecker().evaluate(
            primary, secondary_pal, secondary_pal.audio_tracks[0]
        )
        assert res_pal.issue_type == SyncIssueType.SPEED_DIFFERENCE
        assert res_pal.fps_mismatch is True
        assert res_pal.severity == SyncSeverity.CONFIRM_REQUIRED

        # Audio-only secondary file detected solely via PAL duration ratio.
        secondary_audio_only = _build_media(
            "B_pal.mka", duration=6905.1, include_video=False
        )
        res_audio_only = SyncChecker().evaluate(
            primary, secondary_audio_only, secondary_audio_only.audio_tracks[0]
        )
        assert res_audio_only.issue_type == SyncIssueType.SPEED_DIFFERENCE
        assert res_audio_only.fps_mismatch is False
        assert res_audio_only.requires_confirmation is True

        # Subtle 23.976 vs 24.000 fps drift.
        secondary_24 = _build_media("B_24.mkv", duration=7192.8, video_fps=24.0)
        res_24 = SyncChecker().evaluate(primary, secondary_24, secondary_24.audio_tracks[0])
        assert res_24.issue_type == SyncIssueType.SPEED_DIFFERENCE
        assert res_24.fps_mismatch is True

    def test_duration_matched_telecine_warns_without_forcing_confirmation(self) -> None:
        primary = _build_media("A_23976.mkv", duration=5400.0, video_fps=24000.0 / 1001.0)
        secondary = _build_media("B_2997.mkv", duration=5400.1, video_fps=30000.0 / 1001.0)

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.NONE
        assert result.severity == SyncSeverity.WARNING
        assert result.fps_mismatch is True
        assert result.requires_confirmation is False

    def test_missing_duration_requires_manual_confirmation(self) -> None:
        primary = _build_media("A.mkv", duration=None, video_fps=23.976)
        secondary = _build_media("B.mkv", duration=5400.0, video_fps=23.976)

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.UNKNOWN
        assert result.severity == SyncSeverity.WARNING
        assert result.requires_confirmation is True

    def test_primary_video_shorter_than_own_container_and_audio_aligns_without_false_pal(
        self,
    ) -> None:
        primary = MediaFile(
            path=Path("Primary_2160p.mkv"),
            size_bytes=4096,
            format_name="matroska",
            duration_seconds=5723.584,
            video_tracks=(
                MediaTrack(
                    stream_index=0,
                    relative_index=0,
                    track_type=TrackType.VIDEO,
                    codec_name="hevc",
                    width=3840,
                    height=2160,
                    fps_float=24000.0 / 1001.0,
                    duration_seconds=5490.569,
                    is_default=True,
                ),
            ),
            audio_tracks=(
                MediaTrack(
                    stream_index=1,
                    relative_index=0,
                    track_type=TrackType.AUDIO,
                    codec_name="eac3",
                    language="eng",
                    channels=6,
                    sample_rate=48000,
                    duration_seconds=5723.584,
                ),
            ),
        )
        secondary = _build_media(
            "Secondary_1080p.mp4",
            duration=5724.050,
            video_fps=24000.0 / 1001.0,
            audio_duration=5724.032,
        )

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.NONE
        assert result.severity == SyncSeverity.OK
        assert result.requires_confirmation is False
        assert result.can_proceed is True
        assert result.effective_delta_sec == pytest.approx(0.448, abs=0.01)
        assert any("video principal termina" in rec.lower() for rec in result.recommendations)

    def test_primary_video_shorter_still_flags_real_fps_mismatch(self) -> None:
        primary = MediaFile(
            path=Path("Primary_23976.mkv"),
            size_bytes=4096,
            format_name="matroska",
            duration_seconds=5723.584,
            video_tracks=(
                MediaTrack(
                    stream_index=0,
                    relative_index=0,
                    track_type=TrackType.VIDEO,
                    codec_name="hevc",
                    width=3840,
                    height=2160,
                    fps_float=24000.0 / 1001.0,
                    duration_seconds=5490.569,
                    is_default=True,
                ),
            ),
            audio_tracks=(
                MediaTrack(
                    stream_index=1,
                    relative_index=0,
                    track_type=TrackType.AUDIO,
                    codec_name="eac3",
                    language="eng",
                    channels=6,
                    sample_rate=48000,
                    duration_seconds=5723.584,
                ),
            ),
        )
        secondary = _build_media(
            "Secondary_25fps.mp4",
            duration=5724.050,
            video_fps=25.0,
            audio_duration=5724.032,
        )

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.issue_type == SyncIssueType.SPEED_DIFFERENCE
        assert result.requires_confirmation is True

    def test_primary_video_shorter_still_flags_unmatched_secondary(self) -> None:
        primary = MediaFile(
            path=Path("Primary_23976.mkv"),
            size_bytes=4096,
            format_name="matroska",
            duration_seconds=5723.584,
            video_tracks=(
                MediaTrack(
                    stream_index=0,
                    relative_index=0,
                    track_type=TrackType.VIDEO,
                    codec_name="hevc",
                    width=3840,
                    height=2160,
                    fps_float=24000.0 / 1001.0,
                    duration_seconds=5490.569,
                    is_default=True,
                ),
            ),
            audio_tracks=(
                MediaTrack(
                    stream_index=1,
                    relative_index=0,
                    track_type=TrackType.AUDIO,
                    codec_name="eac3",
                    language="eng",
                    channels=6,
                    sample_rate=48000,
                    duration_seconds=5723.584,
                ),
            ),
        )
        secondary = _build_media(
            "Secondary_extended.mp4",
            duration=6000.0,
            video_fps=24000.0 / 1001.0,
            audio_duration=6000.0,
        )

        result = SyncChecker().evaluate(primary, secondary, secondary.audio_tracks[0])
        assert result.requires_confirmation is True


class TestSyncOffsetArgsAndGuards:
    """Verify FFmpeg offset translation and blocking safety checks."""

    def test_scenario_13_offset_args_translation(self) -> None:
        assert SyncChecker.build_secondary_input_offset_args(0) == ()
        assert SyncChecker.build_secondary_input_offset_args(500) == ("-itsoffset", "0.500")
        assert SyncChecker.build_secondary_input_offset_args(-500) == ("-ss", "0.500")
        assert SyncChecker.build_secondary_input_offset_args(-1250) == ("-ss", "1.250")

    def test_negative_offset_exceeding_secondary_duration_is_blocked(self) -> None:
        primary = _build_media("A.mkv", duration=5.0, video_fps=24.0)
        secondary = _build_media("B.mkv", duration=2.0, video_fps=24.0)

        result = SyncChecker().evaluate(
            primary, secondary, secondary.audio_tracks[0], sync_offset_ms=-2500
        )
        assert result.severity == SyncSeverity.BLOCKED
        assert result.can_proceed is False
        with pytest.raises(SyncValidationError):
            SyncChecker.ensure_can_proceed(result, warnings_confirmed=True)

    def test_negative_offset_adds_packet_boundary_note(self) -> None:
        primary = _build_media("A.mkv", duration=10.0, video_fps=24.0)
        secondary = _build_media("B.mkv", duration=10.0, video_fps=24.0)

        result = SyncChecker().evaluate(
            primary, secondary, secondary.audio_tracks[0], sync_offset_ms=-350
        )
        assert result.can_proceed is True
        assert any("-ss" in rec for rec in result.recommendations)

    @pytest.mark.parametrize("bad_offset", [True, False, 1.5, 99_999_999, -99_999_999])
    def test_invalid_offset_values_raise(self, bad_offset) -> None:
        with pytest.raises(SyncValidationError):
            SyncChecker.build_secondary_input_offset_args(bad_offset)


class TestSyncCheckerIntegrationWithRealMedia:
    """Verify SyncChecker against real synthetic media analyzed via FFprobe."""

    def test_detects_fps_mismatch_and_constant_offset_on_real_clips(
        self, media_factory: MediaFactory
    ) -> None:
        primary_path = media_factory.make_video(
            "primary_23976.mkv", width=1920, height=1080, fps="24000/1001", duration=1.5
        )
        pal_path = media_factory.make_video(
            "secondary_25.mkv", width=1280, height=720, fps="25/1", duration=1.5
        )
        shifted_path = media_factory.make_video(
            "secondary_shifted.mkv", width=1280, height=720, fps="24000/1001", duration=4.5
        )

        analyzer = MediaAnalyzer()
        primary = analyzer.analyze(primary_path, require_video=True)
        pal = analyzer.analyze(pal_path, require_audio=True)
        shifted = analyzer.analyze(shifted_path, require_audio=True)

        checker = SyncChecker()
        res_pal = checker.evaluate(primary, pal, pal.audio_tracks[0])
        assert res_pal.issue_type == SyncIssueType.SPEED_DIFFERENCE
        assert res_pal.fps_mismatch is True

        res_shift = checker.evaluate(primary, shifted, shifted.audio_tracks[0])
        assert res_shift.issue_type == SyncIssueType.CONSTANT_OFFSET
        assert res_shift.severity == SyncSeverity.CONFIRM_REQUIRED
