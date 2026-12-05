import os
from pathlib import Path

from autoclip.config import Config, load_config


def test_defaults():
    cfg = Config()
    assert cfg.clipping.engine == "auto"
    assert cfg.publishing.base_url == "https://api.postiz.com"
    assert cfg.publishing.dry_run is False


def test_yaml_and_env_override(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
clipping:
  engine: whisper
  max_clips: 3
publishing:
  platforms: ["youtube"]
  dry_run: true
sources:
  - https://example.com/v
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("POSTIZ_API_KEY", "secret-key")
    monkeypatch.setenv("MAX_CLIPS_PER_VIDEO", "7")
    monkeypatch.setenv("CLIP_ENGINE", "clipsai")
    cfg = load_config(str(cfg_file), dotenv=False)

    assert cfg.clipping.engine == "clipsai"
    assert cfg.clipping.max_clips == 7
    assert cfg.publishing.api_key == "secret-key"
    assert cfg.publishing.platforms == ["youtube"]
    assert cfg.publishing.dry_run is True
    assert cfg.sources == ["https://example.com/v"]


def test_redacted_hides_key(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("publishing:\n  api_key: topsecret\n", encoding="utf-8")
    cfg = load_config(str(cfg_file), dotenv=False)
    assert cfg.redacted()["publishing"]["api_key"] == "***"
