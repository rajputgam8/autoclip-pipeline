import json
from pathlib import Path

from autoclip.config import Config
from autoclip.media import ffprobe
from autoclip.pipeline import Pipeline


def build_config(tmp_path: Path) -> Config:
    cfg = Config()
    cfg.paths.data_dir = str(tmp_path / "data")
    cfg.paths.work_dir = str(tmp_path / "work")
    cfg.paths.state_file = str(tmp_path / "data" / "state.json")
    cfg.clipping.engine = "fixed"
    cfg.clipping.min_seconds = 2
    cfg.clipping.max_seconds = 4
    cfg.clipping.max_clips = 1
    cfg.clipping.burn_captions = False
    cfg.publishing.dry_run = True
    cfg.publishing.api_key = ""
    cfg.publishing.platforms = ["youtube", "instagram"]
    cfg.publishing.post_type = "now"
    return cfg


def test_pipeline_dry_run_local_file(tiny_video, tmp_path):
    cfg = build_config(tmp_path)
    pipeline = Pipeline(cfg)

    stats = pipeline.run(sources=[tiny_video])
    assert stats.errors == []
    assert stats.clips_rendered == 1
    assert stats.clips_published == 0

    manifest = tmp_path / "data" / "publish-manifest.jsonl"
    assert manifest.exists()
    entry = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    assert entry["clip"]["path"].endswith(".mp4")
    assert {p["platform"] for p in entry["posts"]} == {"youtube", "instagram"}
    assert entry["posts"][0]["payload"]["posts"][0]["value"][0]["image"][0]["id"] == "DRY_RUN_MEDIA"

    rendered = Path(entry["clip"]["path"])
    assert rendered.exists()
    info = ffprobe(str(rendered))
    assert (info.width, info.height) == (1080, 1920)

    second = pipeline.run(sources=[tiny_video])
    assert second.skipped >= 1
    assert second.clips_rendered == 0
