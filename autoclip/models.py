"""Core data structures shared across the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


@dataclass
class Word:
    text: str
    start: float
    end: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Transcript:
    words: list[Word] = field(default_factory=list)
    language: str = "en"

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words).strip()

    def words_between(self, start: float, end: float) -> list[Word]:
        return [w for w in self.words if w.end > start and w.start < end]

    def text_between(self, start: float, end: float) -> str:
        return " ".join(w.text for w in self.words_between(start, end)).strip()


@dataclass
class ClipCandidate:
    start: float
    end: float
    text: str = ""
    score: float = 0.0
    reason: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class RenderedClip:
    source_id: str
    source_url: str
    source_title: str
    start: float
    end: float
    path: str
    thumbnail: Optional[str] = None
    transcript: str = ""
    engine: str = ""
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlatformMetadata:
    platform: str
    title: str
    caption: str
    hashtags: list[str] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass
class PublishResult:
    platform: str
    integration_id: str
    status: str
    post_id: Optional[str] = None
    url: Optional[str] = None
    error: Optional[str] = None
    scheduled_for: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SourceVideo:
    source_id: str
    url: str
    path: str
    title: str = ""
    duration: float = 0.0
    uploader: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
