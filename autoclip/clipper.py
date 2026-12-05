"""Clip discovery (ClipsAI or faster-whisper) and 9:16 rendering."""

from __future__ import annotations

import importlib.util
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from .captions import has_caption_events, safe_preset, write_ass
from .config import ClippingConfig
from .media import extract_thumbnail, ffprobe, render_vertical_clip
from .models import ClipCandidate, RenderedClip, Transcript, Word

log = logging.getLogger("autoclip.clipper")

HOOK_WORDS = {
    "how", "why", "what", "secret", "never", "always", "best", "worst",
    "mistake", "money", "free", "you", "your", "stop", "truth", "actually",
    "nobody", "everyone", "biggest", "proven", "easy", "fast", "warning",
    "danger", "wrong", "crazy", "shocking", "hidden", "trick", "guide",
}


def available_engines() -> dict[str, bool]:
    return {
        "clipsai": importlib.util.find_spec("clipsai") is not None,
        "whisper": importlib.util.find_spec("faster_whisper") is not None,
        "fixed": True,
    }


def resolve_engine(requested: str) -> str:
    engines = available_engines()
    requested = (requested or "auto").lower()
    if requested == "auto":
        if engines["clipsai"]:
            return "clipsai"
        if engines["whisper"]:
            return "whisper"
        return "fixed"
    if requested not in engines:
        raise ValueError(f"Unknown clip engine '{requested}'. Use auto|clipsai|whisper|fixed.")
    if not engines[requested]:
        fallback = "whisper" if engines["whisper"] else "fixed"
        log.warning(
            "Requested engine '%s' is not installed; falling back to '%s'.", requested, fallback
        )
        return fallback
    return requested


def score_text(text: str) -> tuple[float, str]:
    words = re.findall(r"[\w']+", text.lower())
    if not words:
        return 0.0, "no speech"
    score = 25.0
    hooks = sum(1 for w in words if w in HOOK_WORDS)
    score += min(25.0, hooks * 6.0)
    if "?" in text:
        score += 12.0
    if "!" in text:
        score += 6.0
    if re.search(r"\d", text):
        score += 8.0
    if 15 <= len(words) <= 55:
        score += 12.0
    elif len(words) < 8:
        score -= 15.0
    score += min(12.0, len(set(words)) / max(1, len(words)) * 12.0)
    score = max(0.0, min(100.0, score))
    reason = f"{hooks} hook word(s), {len(words)} words"
    return round(score, 1), reason


def _sentence_units(words: list[Word]) -> list[tuple[float, float, str]]:
    units: list[tuple[float, float, str]] = []
    current: list[Word] = []
    for word in words:
        if current:
            gap = word.start - current[-1].end
            if gap > 0.7:
                units.append(_unit(current))
                current = []
        current.append(word)
        if re.search(r"[.!?]$", word.text):
            units.append(_unit(current))
            current = []
    if current:
        units.append(_unit(current))
    return units


def _unit(words: list[Word]) -> tuple[float, float, str]:
    return words[0].start, words[-1].end, " ".join(w.text for w in words).strip()


def find_clips_transcript(
    transcript: Transcript, config: ClippingConfig
) -> list[ClipCandidate]:
    units = _sentence_units(transcript.words)
    if not units:
        return []

    candidates: list[ClipCandidate] = []
    index = 0
    while index < len(units):
        start = units[index][0]
        end = units[index][1]
        text_parts = [units[index][2]]
        j = index + 1
        while j < len(units) and units[j][1] - start <= config.max_seconds:
            end = units[j][1]
            text_parts.append(units[j][2])
            j += 1
            if end - start >= config.min_seconds:
                break
        if end - start >= config.min_seconds:
            text = " ".join(text_parts)
            score, reason = score_text(text)
            candidates.append(
                ClipCandidate(start=round(start, 2), end=round(end, 2), text=text, score=score, reason=reason)
            )
        index = max(j, index + 1)

    return _select_top(candidates, config.max_clips)


def find_clips_clipsai(native_transcription: Any, config: ClippingConfig) -> list[ClipCandidate]:
    from clipsai import ClipFinder

    finder = ClipFinder(
        min_clip_duration=config.min_seconds,
        max_clip_duration=config.max_seconds,
    )
    clips = finder.find_clips(transcription=native_transcription)
    candidates: list[ClipCandidate] = []
    for clip in clips:
        text = ""
        try:
            text = native_transcription.text[int(clip.start_char): int(clip.end_char)]
        except Exception:  # noqa: BLE001
            text = ""
        score, reason = score_text(text)
        candidates.append(
            ClipCandidate(
                start=round(float(clip.start_time), 2),
                end=round(float(clip.end_time), 2),
                text=text.strip(),
                score=score,
                reason=reason,
            )
        )
    return _select_top(candidates, config.max_clips)


def find_clips_fixed(duration: float, config: ClippingConfig) -> list[ClipCandidate]:
    if duration <= 0:
        return []
    target = min(config.max_seconds, max(config.min_seconds, 45))
    count = max(1, int(duration // target))
    count = min(count, config.max_clips)
    candidates = []
    span = duration / max(1, count)
    for i in range(count):
        start = round(i * span, 2)
        end = round(min(duration, start + target), 2)
        if end - start < config.min_seconds:
            continue
        candidates.append(
            ClipCandidate(start=start, end=end, score=50.0, reason="fixed window (no transcript)")
        )
    return candidates


def _select_top(candidates: list[ClipCandidate], limit: int) -> list[ClipCandidate]:
    chosen: list[ClipCandidate] = []
    for candidate in sorted(candidates, key=lambda c: c.score, reverse=True):
        if any(
            candidate.start < other.end and candidate.end > other.start for other in chosen
        ):
            continue
        chosen.append(candidate)
        if len(chosen) >= limit:
            break
    return sorted(chosen, key=lambda c: c.start)


def get_clipsai_crops(
    video_path: str, aspect_ratio: tuple[int, int] = (9, 16)
) -> list[tuple[float, float, int, int, int, int]]:
    """Return [(start, end, x, y, w, h)] from ClipsAI's speaker-aware resize."""
    token = os.environ.get("PYANNOTE_AUTH_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN")
    if not token:
        log.warning(
            "PYANNOTE_AUTH_TOKEN not set; skipping speaker-aware reframing (center crop)."
        )
        return []
    try:
        from clipsai import resize

        log.info("Running ClipsAI resize/diarization (this can take a while)")
        crops = resize(
            video_file_path=video_path,
            pyannote_auth_token=token,
            aspect_ratio=aspect_ratio,
        )
        return [
            (
                float(seg.start_time),
                float(seg.end_time),
                int(seg.x),
                int(seg.y),
                int(crops.crop_width),
                int(crops.crop_height),
            )
            for seg in crops.segments
        ]
    except Exception as exc:  # noqa: BLE001
        log.warning("ClipsAI resize failed (%s); using center crop.", exc)
        return []


def crop_for_time(
    crops: list[tuple[float, float, int, int, int, int]], at: float
) -> Optional[tuple[int, int, int, int]]:
    for start, end, x, y, w, h in crops:
        if start <= at < end:
            return x, y, w, h
    if crops:
        # Closest segment by midpoint distance.
        best = min(crops, key=lambda c: abs(((c[0] + c[1]) / 2) - at))
        return best[2], best[3], best[4], best[5]
    return None


@dataclass
class Clipper:
    config: ClippingConfig
    work_dir: str

    def output_dir(self, source_id: str) -> Path:
        path = Path(self.work_dir) / "rendered" / source_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def render(
        self,
        source_id: str,
        source_url: str,
        source_title: str,
        source_path: str,
        candidate: ClipCandidate,
        index: int,
        transcript: Optional[Transcript],
        crops: Optional[list[tuple[float, float, int, int, int, int]]] = None,
        engine: str = "",
    ) -> RenderedClip:
        out_dir = self.output_dir(source_id)
        out_path = out_dir / f"{source_id}_clip{index:02d}.mp4"
        thumb_path = out_dir / f"{source_id}_clip{index:02d}.jpg"

        captions_path: Optional[str] = None
        if self.config.burn_captions and transcript and transcript.words:
            ass_path = out_dir / f"{source_id}_clip{index:02d}.ass"
            write_ass(
                str(ass_path),
                transcript.words,
                candidate.start,
                candidate.end,
                preset_name=safe_preset(self.config.caption_preset),
                width=self.config.render_width,
                height=self.config.render_height,
            )
            text = ass_path.read_text(encoding="utf-8")
            if has_caption_events(text):
                captions_path = str(ass_path)

        crop = None
        if crops:
            crop = crop_for_time(crops, (candidate.start + candidate.end) / 2)

        log.info(
            "Rendering %s [%.1f-%.1fs] -> %s (%s)",
            source_id, candidate.start, candidate.end, out_path.name, self.config.fit_mode,
        )
        render_vertical_clip(
            source=source_path,
            out_path=str(out_path),
            start=candidate.start,
            end=candidate.end,
            width=self.config.render_width,
            height=self.config.render_height,
            fit_mode=self.config.fit_mode,
            crop=crop,
            captions_path=captions_path,
            loudness_target=self.config.loudness_target,
            crf=self.config.crf,
            preset=self.config.preset,
        )
        try:
            extract_thumbnail(str(out_path), str(thumb_path), at=min(1.0, candidate.duration / 2))
        except Exception as exc:  # noqa: BLE001
            log.warning("Thumbnail generation failed for %s: %s", out_path.name, exc)
            thumb_path = None  # type: ignore[assignment]

        return RenderedClip(
            source_id=source_id,
            source_url=source_url,
            source_title=source_title,
            start=candidate.start,
            end=candidate.end,
            path=str(out_path),
            thumbnail=str(thumb_path) if thumb_path else None,
            transcript=candidate.text or (transcript.text_between(candidate.start, candidate.end) if transcript else ""),
            engine=engine,
            score=candidate.score,
        )
