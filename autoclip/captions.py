"""ASS subtitle generation for word-synced, burn-in vertical captions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .models import Word


@dataclass(frozen=True)
class CaptionPreset:
    font: str = "DejaVu Sans"
    fontsize: int = 82
    primary: str = "&H00FFFFFF"      # white fill
    secondary: str = "&H0000A5FF"    # karaoke highlight (orange)
    outline_color: str = "&H00000000"
    back_color: str = "&H80000000"
    bold: bool = True
    outline: int = 5
    shadow: int = 2
    border_style: int = 1
    alignment: int = 2               # bottom-center
    margin_v: int = 260
    uppercase: bool = True
    karaoke: bool = True
    max_words: int = 3
    max_chars: int = 26


PRESETS: dict[str, CaptionPreset] = {
    "pop": CaptionPreset(),
    "clean": CaptionPreset(
        fontsize=72, primary="&H00FFFFFF", secondary="&H00FFFFFF",
        outline=4, shadow=0, uppercase=False, karaoke=False,
    ),
    "box": CaptionPreset(
        border_style=3, outline=0, shadow=0, back_color="&HCC111111",
        primary="&H00FFFFFF", secondary="&H0000D7FF",
    ),
    "neon": CaptionPreset(
        primary="&H00FFF2FF", secondary="&H00FF00FF", outline_color="&H00FF1493",
        outline=6, shadow=4, fontsize=86,
    ),
    "outline": CaptionPreset(
        primary="&H00FFFFFF", secondary="&H0000E5FF", outline=8, shadow=0,
    ),
    "comic": CaptionPreset(
        font="DejaVu Sans", primary="&H0000FFFF", secondary="&H00FF00FF",
        outline_color="&H00000000", outline=7, shadow=3,
    ),
    "minimal": CaptionPreset(
        fontsize=64, primary="&H00FFFFFF", secondary="&H00FFFFFF",
        outline=3, shadow=0, uppercase=False, karaoke=False, margin_v=300,
    ),
    "highlight": CaptionPreset(
        primary="&H00000000", secondary="&H00FFFFFF", border_style=3,
        back_color="&H8000E5FF", outline=0, shadow=0,
    ),
    "gradient": CaptionPreset(
        primary="&H00FFFFFF", secondary="&H00FF7F50", outline=5, shadow=3,
    ),
    "typewriter": CaptionPreset(
        uppercase=False, karaoke=False, max_words=5, max_chars=42,
        fontsize=68, alignment=2,
    ),
}


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def _escape(text: str) -> str:
    text = text.replace("\\", "\\\\")
    text = text.replace("{", "\\{").replace("}", "\\}")
    text = text.replace("\n", " ").replace("\r", " ")
    return re.sub(r"\s+", " ", text).strip()


def _chunk_words(words: list[Word], preset: CaptionPreset) -> list[list[Word]]:
    chunks: list[list[Word]] = []
    current: list[Word] = []
    for word in words:
        if current:
            gap = word.start - current[-1].end
            chars = sum(len(w.text) + 1 for w in current) + len(word.text)
            too_long = len(current) >= preset.max_words or chars > preset.max_chars
            sentence_end = bool(re.search(r"[.!?]$", current[-1].text))
            if too_long or sentence_end or gap > 0.8:
                chunks.append(current)
                current = []
        current.append(word)
    if current:
        chunks.append(current)
    return chunks


def build_ass(
    words: Iterable[Word],
    clip_start: float,
    clip_end: float,
    preset_name: str = "pop",
    width: int = 1080,
    height: int = 1920,
) -> str:
    preset = PRESETS.get(preset_name, PRESETS["pop"])
    clip_duration = max(0.01, clip_end - clip_start)

    local_words: list[Word] = []
    for word in words:
        if word.end <= clip_start or word.start >= clip_end:
            continue
        local_words.append(
            Word(
                text=word.text,
                start=max(0.0, word.start - clip_start),
                end=min(clip_duration, word.end - clip_start),
            )
        )
    local_words.sort(key=lambda w: w.start)

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        "Style: Auto,{font},{size},{primary},{secondary},{outline_c},{back_c},"
        "{bold},0,0,0,100,100,0,0,{border},{outline},{shadow},{align},90,90,"
        "{margin_v},1".format(
            font=preset.font,
            size=preset.fontsize,
            primary=preset.primary,
            secondary=preset.secondary,
            outline_c=preset.outline_color,
            back_c=preset.back_color,
            bold=-1 if preset.bold else 0,
            border=preset.border_style,
            outline=preset.outline,
            shadow=preset.shadow,
            align=preset.alignment,
            margin_v=preset.margin_v,
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text",
    ]

    events: list[str] = []
    chunks = _chunk_words(local_words, preset)
    for index, chunk in enumerate(chunks):
        start = chunk[0].start
        if index + 1 < len(chunks):
            end = min(chunks[index + 1][0].start, chunk[-1].end + 0.35)
        else:
            end = min(clip_duration, chunk[-1].end + 0.45)
        if end <= start:
            end = start + 0.2

        if preset.karaoke:
            pieces = []
            for word in chunk:
                text = _escape(word.text)
                if preset.uppercase:
                    text = text.upper()
                centis = max(1, int(round((word.end - word.start) * 100)))
                pieces.append(f"{{\\k{centis}}}{text} ")
            body = "".join(pieces).strip()
        else:
            body = " ".join(_escape(w.text) for w in chunk)
            if preset.uppercase:
                body = body.upper()

        if not body:
            continue
        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Auto,,0,0,0,,{body}"
        )

    return "\n".join(header + events) + "\n"


def write_ass(
    path: str,
    words: Iterable[Word],
    clip_start: float,
    clip_end: float,
    preset_name: str = "pop",
    width: int = 1080,
    height: int = 1920,
) -> str:
    content = build_ass(words, clip_start, clip_end, preset_name, width, height)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return str(out)


def has_caption_events(ass_text: str) -> bool:
    return "Dialogue:" in ass_text


def active_preset(name: str) -> CaptionPreset:
    return PRESETS.get(name, PRESETS["pop"])


def preset_names() -> list[str]:
    return sorted(PRESETS)


def safe_preset(name: Optional[str]) -> str:
    return name if name in PRESETS else "pop"
