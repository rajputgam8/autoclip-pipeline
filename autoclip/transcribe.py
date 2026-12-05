"""Transcription adapters (ClipsAI/WhisperX and faster-whisper) + disk cache."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from .models import Transcript, Word

log = logging.getLogger("autoclip.transcribe")


def _cache_path(cache_dir: str, source_id: str) -> Path:
    return Path(cache_dir) / "transcripts" / f"{source_id}.json"


def load_cached(cache_dir: str, source_id: str) -> Optional[Transcript]:
    path = _cache_path(cache_dir, source_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        words = [Word(**w) for w in data.get("words", [])]
        return Transcript(words=words, language=data.get("language", "en"))
    except (json.JSONDecodeError, TypeError, KeyError):
        return None


def save_cached(cache_dir: str, source_id: str, transcript: Transcript) -> None:
    path = _cache_path(cache_dir, source_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "language": transcript.language,
                "words": [w.to_dict() for w in transcript.words],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def from_clipsai(transcription: Any) -> Transcript:
    words = [
        Word(text=w.text, start=float(w.start_time), end=float(w.end_time))
        for w in transcription.words
    ]
    return Transcript(words=words, language=getattr(transcription, "language", "en") or "en")


def transcribe_clipsai(
    media_path: str,
    *,
    model_size: str = "base",
    language: Optional[str] = "en",
    device: Optional[str] = None,
) -> tuple[Transcript, Any]:
    """Transcribe with ClipsAI's WhisperX-backed Transcriber.

    Returns the normalized transcript plus the native ClipsAI Transcription so the
    ClipFinder can reuse its sentence/character boundaries.
    """
    from clipsai import Transcriber  # heavy optional import

    log.info("Transcribing with ClipsAI/WhisperX (model=%s)", model_size)
    transcriber = Transcriber(model_size=model_size, device=device)
    native = transcriber.transcribe(
        audio_file_path=media_path, iso6391_lang_code=language or None
    )
    return from_clipsai(native), native


def transcribe_faster_whisper(
    media_path: str,
    *,
    model_size: str = "base",
    language: Optional[str] = "en",
    compute_type: str = "int8",
) -> Transcript:
    from faster_whisper import WhisperModel  # optional import

    log.info("Transcribing with faster-whisper (model=%s, %s)", model_size, compute_type)
    model = WhisperModel(model_size, device="cpu", compute_type=compute_type)
    segments, info = model.transcribe(
        media_path,
        language=language or None,
        word_timestamps=True,
        vad_filter=True,
        beam_size=5,
    )

    words: list[Word] = []
    for segment in segments:
        for word in getattr(segment, "words", None) or []:
            text = (word.word or "").strip()
            if not text:
                continue
            words.append(
                Word(text=text, start=float(word.start or 0.0), end=float(word.end or 0.0))
            )
    lang = getattr(info, "language", None) or language or "en"
    return Transcript(words=words, language=lang)


def get_transcript(
    media_path: str,
    source_id: str,
    *,
    cache_dir: str,
    engine: str,
    language: Optional[str] = "en",
    model_size: str = "base",
    compute_type: str = "int8",
) -> tuple[Optional[Transcript], Any]:
    """Return (transcript, native_clipsai_transcription_if_any)."""
    cached = load_cached(cache_dir, source_id)
    if cached and cached.words:
        log.info("Using cached transcript for %s (%d words)", source_id, len(cached.words))
        return cached, None

    native = None
    transcript: Optional[Transcript] = None
    try:
        if engine == "clipsai":
            transcript, native = transcribe_clipsai(
                media_path, model_size=model_size, language=language
            )
        else:
            transcript = transcribe_faster_whisper(
                media_path,
                model_size=model_size,
                language=language,
                compute_type=compute_type,
            )
    except Exception as exc:  # noqa: BLE001 - degrade gracefully
        log.warning("Transcription failed (%s): %s", engine, exc)
        return None, None

    if transcript and transcript.words:
        save_cached(cache_dir, source_id, transcript)
    return transcript, native
