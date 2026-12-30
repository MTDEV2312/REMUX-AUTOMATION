"""Shared pytest fixtures generating lightweight synthetic media files via FFmpeg."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from utils.file_utils import resolve_binary

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_DEFAULT_SRT = "1\n00:00:00,100 --> 00:00:01,200\nSample subtitle line\n"
_DEFAULT_ASS = (
    "[Script Info]\n"
    "ScriptType: v4.00+\n"
    "PlayResX: 1920\n"
    "PlayResY: 1080\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
    "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
    "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
    "0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
    "[Events]\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:00.10,0:00:01.20,Default,,0,0,0,,Subtitulo de prueba\n"
)


class MediaFactory:
    """Create tiny controlled multimedia fixtures inside a pytest ``tmp_path``."""

    def __init__(self, base_dir: Path, ffmpeg_path: Path) -> None:
        self._base_dir = base_dir
        self._ffmpeg_path = ffmpeg_path
        self._counter = 0

    def _run_ffmpeg(self, args: list[str]) -> None:
        command = [str(self._ffmpeg_path), "-hide_banner", "-loglevel", "error", "-y", *args]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
            timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"FFmpeg fixture command failed ({result.returncode}): {result.stderr.strip()}"
            )

    def _write_subtitle_file(self, spec: dict[str, Any], index: int) -> Path:
        fmt = str(spec.get("format") or spec.get("codec") or "srt").lower()
        if fmt == "ass":
            ext = ".ass"
            content = spec.get("content", _DEFAULT_ASS)
        else:
            ext = ".srt"
            text = spec.get("text", "Sample subtitle line")
            content = spec.get(
                "content", f"1\n00:00:00,100 --> 00:00:01,200\n{text}\n"
            )
        sub_path = self._base_dir / f"fixture_sub_{self._counter}_{index}{ext}"
        sub_path.write_text(content, encoding="utf-8")
        return sub_path

    def make_video(
        self,
        filename: str,
        *,
        width: int = 1920,
        height: int = 1080,
        fps: str = "24000/1001",
        duration: float = 1.5,
        audio_specs: Sequence[dict[str, Any]] | None = None,
        subtitle_specs: Sequence[dict[str, Any]] | None = None,
        attachment: tuple[Path, str] | None = None,
        global_tags: dict[str, str] | None = None,
    ) -> Path:
        """Generate a real multimedia file with configurable video, audio, subs, and tags."""
        self._counter += 1
        output_path = self._base_dir / filename
        audios = list(audio_specs) if audio_specs is not None else [
            {"codec": "aac", "language": "eng", "channels": 2, "sample_rate": 48000, "freq": 440}
        ]
        subs = list(subtitle_specs) if subtitle_specs is not None else []

        args: list[str] = [
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={width}x{height}:rate={fps}:duration={duration}",
        ]

        for spec in audios:
            freq = int(spec.get("freq", 440))
            sample_rate = int(spec.get("sample_rate", 48000))
            channels = int(spec.get("channels", 2))
            layout = spec.get("channel_layout")
            if not layout:
                layout = {1: "mono", 2: "stereo", 6: "5.1"}.get(channels, "stereo")
            audio_dur = float(spec.get("duration", duration))
            args.extend(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    f"sine=frequency={freq}:sample_rate={sample_rate}:duration={audio_dur}",
                ]
            )
            # Keep layout info in spec for encoder args below.
            spec = {**spec, "_resolved_layout": layout}

        sub_paths: list[Path] = []
        for idx, sub_spec in enumerate(subs):
            sub_path = self._write_subtitle_file(sub_spec, idx)
            sub_paths.append(sub_path)
            args.extend(["-i", str(sub_path)])

        # Map inputs explicitly.
        args.extend(["-map", "0:v:0"])
        for idx in range(len(audios)):
            args.extend(["-map", f"{idx + 1}:a:0"])
        for idx in range(len(sub_paths)):
            args.extend(["-map", f"{idx + 1 + len(audios)}:s:0"])

        # Lightweight video encoding for fast tests.
        args.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "42",
                "-pix_fmt",
                "yuv420p",
            ]
        )

        # Configure each audio stream.
        for idx, spec in enumerate(audios):
            codec = str(spec.get("codec", "aac")).lower()
            sample_rate = int(spec.get("sample_rate", 48000))
            channels = int(spec.get("channels", 2))
            args.extend(
                [
                    f"-c:a:{idx}",
                    codec,
                    f"-ar:a:{idx}",
                    str(sample_rate),
                    f"-ac:a:{idx}",
                    str(channels),
                ]
            )
            if "language" in spec and spec["language"] is not None:
                args.extend([f"-metadata:s:a:{idx}", f"language={spec['language']}"])
            if spec.get("title"):
                args.extend([f"-metadata:s:a:{idx}", f"title={spec['title']}"])
            if "default" in spec:
                disp = "default" if spec["default"] else "0"
                args.extend([f"-disposition:a:{idx}", disp])

        # Configure each subtitle stream.
        for idx, spec in enumerate(subs):
            codec = str(spec.get("codec", "srt")).lower()
            args.extend([f"-c:s:{idx}", codec])
            if spec.get("language"):
                args.extend([f"-metadata:s:s:{idx}", f"language={spec['language']}"])
            if spec.get("title"):
                args.extend([f"-metadata:s:s:{idx}", f"title={spec['title']}"])

        # Optional MKV attachment.
        if attachment is not None:
            att_path, mimetype = attachment
            args.extend(
                [
                    "-attach",
                    str(att_path),
                    "-metadata:s:t:0",
                    f"mimetype={mimetype}",
                    "-metadata:s:t:0",
                    f"filename={att_path.name}",
                ]
            )

        # Optional container-level metadata tags.
        if global_tags:
            for key, value in global_tags.items():
                args.extend(["-metadata", f"{key}={value}"])

        args.append(str(output_path))
        self._run_ffmpeg(args)
        return output_path

    def make_audio_only(
        self,
        filename: str,
        *,
        codec: str = "aac",
        language: str | None = "spa",
        title: str | None = None,
        channels: int = 2,
        sample_rate: int = 48000,
        duration: float = 1.5,
        freq: int = 660,
    ) -> Path:
        """Generate an audio-only media container (for example, ``.mka`` or ``.mp4``)."""
        self._counter += 1
        output_path = self._base_dir / filename
        args = [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate={sample_rate}:duration={duration}",
            "-c:a",
            codec,
            "-ac",
            str(channels),
            "-ar",
            str(sample_rate),
        ]
        if language is not None:
            args.extend(["-metadata:s:a:0", f"language={language}"])
        if title:
            args.extend(["-metadata:s:a:0", f"title={title}"])
        args.append(str(output_path))
        self._run_ffmpeg(args)
        return output_path


@pytest.fixture
def media_factory(tmp_path: Path) -> MediaFactory:
    """Return a ``MediaFactory`` bound to the current test's ``tmp_path``."""
    ffmpeg_path = resolve_binary("ffmpeg")
    return MediaFactory(tmp_path, ffmpeg_path)
