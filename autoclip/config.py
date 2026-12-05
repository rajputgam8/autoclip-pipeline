"""Configuration loading: defaults <- YAML file <- environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

try:  # optional dependency
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - dotenv is tiny but optional at runtime

    def load_dotenv(*_a, **_k):  # type: ignore
        return False


def _coerce(value: str) -> Any:
    low = value.strip().lower()
    if low in {"true", "yes", "on"}:
        return True
    if low in {"false", "no", "off"}:
        return False
    if low in {"none", "null", ""}:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else bool(_coerce(raw))


@dataclass
class PathsConfig:
    data_dir: str = "data"
    work_dir: str = "work"
    state_file: str = "data/state.json"


@dataclass
class DownloadConfig:
    format: str = "bv*[height<=1080]+ba/b[height<=1080]/b"
    cookies_file: Optional[str] = None
    playlist_items: Optional[str] = None
    extra_args: list[str] = field(default_factory=list)
    write_subs: bool = False
    js_runtime: str = "deno"
    js_runtime_path: Optional[str] = None


@dataclass
class ClippingConfig:
    engine: str = "auto"  # auto | clipsai | whisper | fixed
    min_seconds: int = 20
    max_seconds: int = 90
    max_clips: int = 5
    language: str = "en"
    whisper_model: str = "base"
    compute_type: str = "int8"
    burn_captions: bool = True
    caption_preset: str = "pop"
    render_width: int = 1080
    render_height: int = 1920
    fit_mode: str = "crop"  # crop | blur | pad
    crop_margin: int = 20
    loudness_target: float = -16.0
    crf: int = 20
    preset: str = "veryfast"


@dataclass
class MetadataConfig:
    hashtag_count: int = 5
    custom_hashtags: list[str] = field(default_factory=list)
    max_title_chars: int = 90
    use_llm: bool = False
    llm_model: str = "gpt-4o-mini"


@dataclass
class PublishingConfig:
    provider: str = "postiz"
    base_url: str = "https://api.postiz.com"
    api_key: str = ""
    integration_ids: list[str] = field(default_factory=list)
    match_identifiers: list[str] = field(default_factory=list)
    platforms: list[str] = field(default_factory=lambda: ["youtube", "instagram", "tiktok"])
    post_type: str = "now"  # now | schedule | draft
    schedule_gap_minutes: int = 60
    start_at: Optional[str] = None
    timezone: str = "UTC"
    youtube_privacy: str = "public"
    youtube_made_for_kids: str = "no"
    tiktok_privacy: str = "PUBLIC_TO_EVERYONE"
    tiktok_content_posting_method: str = "DIRECT_POST"
    dry_run: bool = False
    strict_integrations: bool = True
    max_retries: int = 3


@dataclass
class Config:
    paths: PathsConfig = field(default_factory=PathsConfig)
    download: DownloadConfig = field(default_factory=DownloadConfig)
    clipping: ClippingConfig = field(default_factory=ClippingConfig)
    metadata: MetadataConfig = field(default_factory=MetadataConfig)
    publishing: PublishingConfig = field(default_factory=PublishingConfig)
    sources: list[str] = field(default_factory=list)
    source_file: Optional[str] = None

    def ensure_dirs(self) -> None:
        Path(self.paths.data_dir).mkdir(parents=True, exist_ok=True)
        Path(self.paths.work_dir).mkdir(parents=True, exist_ok=True)
        Path(self.paths.state_file).parent.mkdir(parents=True, exist_ok=True)

    def redacted(self) -> dict[str, Any]:
        data = asdict(self)
        if data["publishing"].get("api_key"):
            data["publishing"]["api_key"] = "***"
        return data


def _merge(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    for key, value in src.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _merge(dst[key], value)
        else:
            dst[key] = value
    return dst


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    import yaml

    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _defaults() -> dict[str, Any]:
    cfg = Config()
    return {
        "paths": asdict(cfg.paths),
        "download": asdict(cfg.download),
        "clipping": asdict(cfg.clipping),
        "metadata": asdict(cfg.metadata),
        "publishing": asdict(cfg.publishing),
        "sources": [],
        "source_file": None,
    }


def _apply_env(data: dict[str, Any]) -> None:
    """Apply the documented environment variables on top of the YAML config."""
    pub = data["publishing"]
    pub["base_url"] = os.environ.get("POSTIZ_BASE_URL", pub["base_url"])
    api_key = os.environ.get("POSTIZ_API_KEY")
    if api_key:
        pub["api_key"] = api_key
    if os.environ.get("POSTIZ_INTEGRATION_IDS"):
        pub["integration_ids"] = [
            x.strip()
            for x in os.environ["POSTIZ_INTEGRATION_IDS"].split(",")
            if x.strip()
        ]
    if os.environ.get("POSTIZ_PLATFORMS"):
        pub["platforms"] = [
            x.strip() for x in os.environ["POSTIZ_PLATFORMS"].split(",") if x.strip()
        ]
    if "POSTIZ_DRY_RUN" in os.environ:
        pub["dry_run"] = _env_bool("POSTIZ_DRY_RUN", pub["dry_run"])
    if "AUTOCLIP_POST_TYPE" in os.environ:
        pub["post_type"] = os.environ["AUTOCLIP_POST_TYPE"]

    clip = data["clipping"]
    for env_name, key in (
        ("CLIP_ENGINE", "engine"),
        ("CLIP_MODEL", "whisper_model"),
        ("CLIP_LANGUAGE", "language"),
        ("CAPTION_PRESET", "caption_preset"),
    ):
        if os.environ.get(env_name):
            clip[key] = os.environ[env_name]
    if "MIN_CLIP_SECONDS" in os.environ:
        clip["min_seconds"] = int(os.environ["MIN_CLIP_SECONDS"])
    if "MAX_CLIP_SECONDS" in os.environ:
        clip["max_seconds"] = int(os.environ["MAX_CLIP_SECONDS"])
    if "MAX_CLIPS_PER_VIDEO" in os.environ:
        clip["max_clips"] = int(os.environ["MAX_CLIPS_PER_VIDEO"])
    if "BURN_CAPTIONS" in os.environ:
        clip["burn_captions"] = _env_bool("BURN_CAPTIONS", clip["burn_captions"])

    if os.environ.get("AUTOCLIP_DATA_DIR"):
        data["paths"]["data_dir"] = os.environ["AUTOCLIP_DATA_DIR"]
    if os.environ.get("AUTOCLIP_WORK_DIR"):
        data["paths"]["work_dir"] = os.environ["AUTOCLIP_WORK_DIR"]
    if os.environ.get("AUTOCLIP_STATE_FILE"):
        data["paths"]["state_file"] = os.environ["AUTOCLIP_STATE_FILE"]
    if os.environ.get("AUTOCLIP_SOURCES"):
        data["sources"] = [
            x.strip() for x in os.environ["AUTOCLIP_SOURCES"].split(",") if x.strip()
        ]


def load_config(path: Optional[str] = None, *, dotenv: bool = True) -> Config:
    """Load configuration from ``path`` (or AUTOCLIP_CONFIG / config.yaml)."""
    if dotenv:
        load_dotenv()

    data = _defaults()
    candidate = path or os.environ.get("AUTOCLIP_CONFIG")
    config_path = Path(candidate) if candidate else Path("config.yaml")
    if config_path.exists():
        _merge(data, _load_yaml(config_path))
    _apply_env(data)

    return Config(
        paths=PathsConfig(**data["paths"]),
        download=DownloadConfig(**data["download"]),
        clipping=ClippingConfig(**data["clipping"]),
        metadata=MetadataConfig(**data["metadata"]),
        publishing=PublishingConfig(**data["publishing"]),
        sources=list(data.get("sources") or []),
        source_file=data.get("source_file"),
    )
