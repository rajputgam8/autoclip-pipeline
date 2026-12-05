"""Zero-key per-platform metadata generation, with optional LLM enhancement."""

from __future__ import annotations

import json
import logging
import os
import re
from collections import Counter
from typing import Any, Optional

import requests

from .config import MetadataConfig, PublishingConfig
from .models import PlatformMetadata, RenderedClip

log = logging.getLogger("autoclip.metadata")

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "if", "then", "so", "of", "to", "in",
    "on", "at", "for", "with", "about", "as", "by", "from", "is", "are", "was",
    "were", "be", "been", "being", "it", "this", "that", "these", "those", "i",
    "you", "he", "she", "we", "they", "me", "him", "her", "us", "them", "my",
    "your", "his", "its", "our", "their", "what", "which", "who", "when",
    "where", "why", "how", "do", "does", "did", "have", "has", "had", "not",
    "no", "yes", "will", "would", "can", "could", "should", "just", "very",
    "really", "like", "get", "got", "go", "going", "gonna", "there", "here",
}

PLATFORM_TAGS = {
    "youtube": ["shorts", "youtubeshorts"],
    "instagram": ["reels", "reelsinstagram", "explore"],
    "tiktok": ["fyp", "foryou", "viral"],
    "x": ["thread"],
    "linkedin": [],
    "facebook": ["facebookreels"],
    "threads": ["threads"],
}

BASE_HASHTAGS = ["viral", "trending", "clips"]


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _capitalize(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    return text[0].upper() + text[1:]


def extract_hook(text: str, max_chars: int = 90) -> str:
    sentences = _sentences(text)
    if not sentences:
        return "Watch this"
    scored = []
    for index, sentence in enumerate(sentences):
        low = sentence.lower()
        bonus = 0
        if "?" in sentence:
            bonus += 3
        if any(w in low.split() for w in ("how", "why", "secret", "never", "stop", "mistake", "truth")):
            bonus += 2
        if re.search(r"\d", sentence):
            bonus += 1
        scored.append((bonus - index * 0.1, sentence))
    hook = max(scored)[1]
    if len(hook) > max_chars:
        hook = hook[: max_chars - 1].rsplit(" ", 1)[0] + "…"
    return _capitalize(hook)


def keywords(text: str, limit: int = 8) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z'-]+", text.lower())
    counts = Counter(w for w in words if len(w) > 3 and w not in STOPWORDS)
    return [word for word, _ in counts.most_common(limit)]


def build_hashtags(
    text: str, platform: str, config: MetadataConfig
) -> list[str]:
    tags: list[str] = []
    tags.extend(config.custom_hashtags)
    tags.extend(PLATFORM_TAGS.get(platform, []))
    tags.extend(keywords(text, config.hashtag_count))
    tags.extend(BASE_HASHTAGS)
    seen: set[str] = set()
    result: list[str] = []
    for tag in tags:
        clean = re.sub(r"[^A-Za-z0-9_]", "", tag.lstrip("#"))
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append("#" + clean)
        if len(result) >= config.hashtag_count + len(PLATFORM_TAGS.get(platform, [])):
            break
    return result


def _maybe_llm(
    clip: RenderedClip, config: MetadataConfig, source_title: str
) -> Optional[dict[str, Any]]:
    if not config.use_llm:
        return None
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        log.warning("metadata.use_llm=true but OPENAI_API_KEY is not set; using heuristics.")
        return None
    prompt = (
        "Create social media metadata for a short vertical video clip. "
        "Return strict JSON with keys: title (<=70 chars), caption (<=200 chars), "
        "hashtags (array of 5 strings without #). Source: "
        f"{source_title}. Transcript: {clip.transcript[:1500]}"
    )
    try:
        resp = requests.post(
            os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
            + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": config.llm_model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "temperature": 0.7,
            },
            timeout=45,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        data = json.loads(content)
        if isinstance(data, dict) and data.get("title"):
            return data
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM metadata failed (%s); using heuristics.", exc)
    return None


def _youtube_settings(title: str, tags: list[str], pub: PublishingConfig) -> dict[str, Any]:
    clean_tags = [t.lstrip("#") for t in tags]
    settings = {
        "__type": "youtube",
        "title": title[:100],
        "type": pub.youtube_privacy,
        "selfDeclaredMadeForKids": pub.youtube_made_for_kids,
        "tags": [{"label": t, "value": t} for t in clean_tags],
    }
    total = sum(len(t) + (2 if " " in t else 0) for t in clean_tags)
    while total > 500 and settings["tags"]:
        removed = settings["tags"].pop()
        total -= len(removed["value"]) + (2 if " " in removed["value"] else 0)
    return settings


def _tiktok_settings(title: str, pub: PublishingConfig) -> dict[str, Any]:
    return {
        "__type": "tiktok",
        "title": title[:90],
        "privacy_level": pub.tiktok_privacy,
        "duet": True,
        "stitch": True,
        "comment": True,
        "autoAddMusic": "no",
        "brand_content_toggle": False,
        "brand_organic_toggle": False,
        "content_posting_method": pub.tiktok_content_posting_method,
    }


def generic_settings(identifier: str, title: str, pub: PublishingConfig) -> dict[str, Any]:
    if identifier.startswith("youtube"):
        return _youtube_settings(title, [], pub)
    if identifier.startswith("instagram"):
        return {"__type": identifier, "post_type": "post"}
    if identifier.startswith("tiktok"):
        settings = _tiktok_settings(title, pub)
        settings["__type"] = identifier
        return settings
    return {"__type": identifier}


class MetadataGenerator:
    def __init__(self, config: MetadataConfig, publishing: PublishingConfig):
        self.config = config
        self.publishing = publishing

    def for_platform(self, clip: RenderedClip, platform: str) -> PlatformMetadata:
        text = clip.transcript or clip.source_title
        hook = extract_hook(text, self.config.max_title_chars)
        llm = _maybe_llm(clip, self.config, clip.source_title)

        if llm:
            title = str(llm.get("title") or hook)[: self.config.max_title_chars]
            caption = str(llm.get("caption") or hook)
            raw_tags = llm.get("hashtags") or []
            tags = ["#" + re.sub(r"[^A-Za-z0-9_]", "", str(t)) for t in raw_tags]
            tags = [t for t in tags if len(t) > 1]
        else:
            title = hook
            caption = _capitalize(text.strip())[:280] if text else hook
            tags = build_hashtags(text, platform, self.config)

        if platform.startswith("youtube"):
            suffix = " #Shorts"
            if not title.lower().endswith("#shorts"):
                title = (title[: 100 - len(suffix)] + suffix).strip()
        elif platform.startswith("tiktok"):
            title = title[:90]

        if platform.startswith("instagram"):
            caption = caption.split("\n")[0] + "\n.\n.\n" + " ".join(tags)
        else:
            caption = caption.rstrip() + "\n\n" + " ".join(tags)

        settings = generic_settings(platform, title, self.publishing)
        if platform.startswith("youtube"):
            settings = _youtube_settings(title, tags, self.publishing)
        if platform.startswith("tiktok"):
            settings = _tiktok_settings(title, self.publishing)
            settings["__type"] = platform

        return PlatformMetadata(
            platform=platform,
            title=title,
            caption=caption.strip(),
            hashtags=tags,
            settings=settings,
        )

    def build(self, clip: RenderedClip, platforms: list[str]) -> dict[str, PlatformMetadata]:
        return {platform: self.for_platform(clip, platform) for platform in platforms}
