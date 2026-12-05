"""ffmpeg/ffprobe helpers for probing and rendering vertical clips."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

log = logging.getLogger("autoclip.media")


class MediaError(RuntimeError):
    pass


@dataclass
class MediaInfo:
    duration: float
    width: int
    height: int
    has_audio: bool


def require_ffmpeg() -> None:
    for binary in ("ffmpeg", "ffprobe"):
        if shutil.which(binary) is None:
            raise MediaError(
                f"{binary} not found on PATH. Install FFmpeg and try again."
            )


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    log.debug("running: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise MediaError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-2000:]}"
        )
    return proc


def ffprobe(path: str) -> MediaInfo:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        path,
    ]
    proc = _run(cmd)
    data = json.loads(proc.stdout or "{}")
    duration = float((data.get("format") or {}).get("duration") or 0.0)
    width = height = 0
    has_audio = False
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video" and not width:
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            if not duration:
                duration = float(stream.get("duration") or 0.0)
        elif stream.get("codec_type") == "audio":
            has_audio = True
    return MediaInfo(duration=duration, width=width, height=height, has_audio=has_audio)


def _escape_filter_path(path: str) -> str:
    # ffmpeg filter parser: backslash, colon and single quote are special.
    return (
        str(Path(path).resolve())
        .replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
    )


def _crop_filter(
    info: MediaInfo,
    out_w: int,
    out_h: int,
    fit_mode: str,
    crop: Optional[tuple[int, int, int, int]],
) -> str:
    if fit_mode == "pad":
        return (
            f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
            f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
        )

    if fit_mode == "blur":
        return (
            f"split=2[bg][fg];"
            f"[bg]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},boxblur=luma_radius=32:luma_power=2[bgb];"
            f"[fg]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease[fgc];"
            f"[bgb][fgc]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )

    # Default: crop to the target aspect ratio, then scale.
    if crop:
        x, y, w, h = crop
        x = max(0, min(int(x), max(0, info.width - 2)))
        y = max(0, min(int(y), max(0, info.height - 2)))
        w = max(2, min(int(w), info.width - x))
        h = max(2, min(int(h), info.height - y))
    elif info.width and info.height:
        target_ar = out_w / out_h
        src_ar = info.width / info.height
        if src_ar > target_ar:
            h = info.height
            w = int(round(h * target_ar))
            x = (info.width - w) // 2
            y = 0
        else:
            w = info.width
            h = int(round(w / target_ar))
            x = 0
            y = (info.height - h) // 2
    else:
        x = y = 0
        w = h = 0

    if w and h:
        return (
            f"crop={w}:{h}:{x}:{y},"
            f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},setsar=1"
        )
    return (
        f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
        f"crop={out_w}:{out_h},setsar=1"
    )


def render_vertical_clip(
    source: str,
    out_path: str,
    start: float,
    end: float,
    *,
    width: int = 1080,
    height: int = 1920,
    fit_mode: str = "crop",
    crop: Optional[tuple[int, int, int, int]] = None,
    captions_path: Optional[str] = None,
    loudness_target: float = -16.0,
    crf: int = 20,
    preset: str = "veryfast",
) -> str:
    info = ffprobe(source)
    duration = max(0.5, end - start)
    if info.duration and end > info.duration:
        end = info.duration
        duration = max(0.5, end - start)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    caption_chain = ""
    if captions_path:
        caption_chain = (
            ",subtitles=filename='" + _escape_filter_path(captions_path) + "'"
        )

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-i",
        source,
        "-t",
        f"{duration:.3f}",
    ]

    if fit_mode == "blur":
        filter_complex = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=luma_radius=32:luma_power=2[bgb];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgc];"
            f"[bgb][fgc]overlay=(W-w)/2:(H-h)/2[ov]"
        )
        if captions_path:
            filter_complex += (
                ";[ov]subtitles=filename='"
                + _escape_filter_path(captions_path)
                + "'[vout]"
            )
        else:
            filter_complex += ";[ov]null[vout]"
        cmd += ["-filter_complex", filter_complex, "-map", "[vout]"]
    else:
        vf = _crop_filter(info, width, height, fit_mode, crop) + caption_chain
        cmd += ["-vf", vf, "-map", "0:v:0"]

    if info.has_audio:
        cmd += [
            "-map",
            "0:a:0?",
            "-af",
            f"loudnorm=I={loudness_target}:TP=-1.5:LRA=11",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
        ]
    else:
        cmd += ["-an"]

    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-shortest",
        out_path,
    ]
    _run(cmd)
    return out_path


def extract_thumbnail(video: str, out_path: str, at: float = 1.0) -> str:
    info = ffprobe(video)
    at = max(0.0, min(at, max(0.0, info.duration - 0.1)))
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{at:.3f}",
            "-i",
            video,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            out_path,
        ]
    )
    return out_path
