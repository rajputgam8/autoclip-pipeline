"""End-to-end orchestration: download -> transcribe -> clip -> metadata -> publish."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .clipper import (
    Clipper,
    find_clips_clipsai,
    find_clips_fixed,
    find_clips_transcript,
    get_clipsai_crops,
    resolve_engine,
)
from .config import Config
from .downloader import Downloader
from .media import ffprobe, require_ffmpeg
from .metadata import MetadataGenerator
from .models import PublishResult, RenderedClip, SourceVideo
from .postiz import platform_for_integration
from .publisher import Publisher
from .state import State, clip_key
from .transcribe import get_transcript

log = logging.getLogger("autoclip.pipeline")


@dataclass
class PipelineStats:
    sources: int = 0
    downloaded: int = 0
    clips_rendered: int = 0
    clips_published: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"sources={self.sources} downloaded={self.downloaded} "
            f"rendered={self.clips_rendered} published={self.clips_published} "
            f"skipped={self.skipped} errors={len(self.errors)}"
        )


class Pipeline:
    def __init__(self, config: Config):
        self.config = config
        config.ensure_dirs()
        self.state = State(config.paths.state_file)
        self.downloader = Downloader(config.download, config.paths.work_dir)
        self.clipper = Clipper(config.clipping, config.paths.work_dir)
        self.metadata = MetadataGenerator(config.metadata, config.publishing)
        self.publisher = Publisher(config.publishing, config.paths.data_dir)
        self._integrations: Optional[list[dict]] = None

    # -- setup -----------------------------------------------------------
    def _sources(self, sources: Optional[list[str]], limit: Optional[int]) -> list[str]:
        if sources is None:
            sources = list(self.config.sources)
            if not sources and self.config.source_file:
                path = Path(self.config.source_file)
                if path.exists():
                    sources = [
                        line.strip()
                        for line in path.read_text(encoding="utf-8").splitlines()
                        if line.strip() and not line.strip().startswith("#")
                    ]
        if limit:
            sources = sources[:limit]
        return sources

    def _get_integrations(self) -> list[dict]:
        if self._integrations is not None:
            return self._integrations

        cfg = self.config.publishing
        if self.publisher.dry_run and not cfg.api_key:
            if cfg.integration_ids:
                self._integrations = [
                    {"id": i, "identifier": "dry-run", "name": "dry-run"} for i in cfg.integration_ids
                ]
            else:
                self._integrations = [
                    {"id": f"dry-run-{p}", "identifier": p, "name": f"dry-run {p}"}
                    for p in cfg.platforms
                ]
            return self._integrations

        try:
            self._integrations = self.publisher.integrations()
        except Exception as exc:  # noqa: BLE001
            if self.publisher.dry_run:
                log.warning("Could not list Postiz integrations (%s); using dry-run placeholders.", exc)
                self._integrations = [
                    {"id": f"dry-run-{p}", "identifier": p, "name": f"dry-run {p}"}
                    for p in cfg.platforms
                ]
            else:
                raise
        return self._integrations

    # -- run -------------------------------------------------------------
    def run(self, sources: Optional[list[str]] = None, limit: Optional[int] = None) -> PipelineStats:
        require_ffmpeg()
        stats = PipelineStats()
        source_urls = self._sources(sources, limit)
        if not source_urls:
            log.warning("No sources provided. Pass URLs or set sources in config.yaml.")
            return stats

        integrations = self._get_integrations()
        platforms = sorted({platform_for_integration(i) for i in integrations})
        log.info("Publishing to %d integration(s) across %s", len(integrations), platforms)

        rendered_total = 0
        for url in source_urls:
            if limit and rendered_total >= limit:
                break
            stats.sources += 1
            try:
                downloaded = self.downloader.download(url)
            except Exception as exc:  # noqa: BLE001
                log.error("Download failed for %s: %s", url, exc)
                stats.errors.append(f"download {url}: {exc}")
                continue

            for source in downloaded:
                if limit and rendered_total >= limit:
                    break
                stats.downloaded += 1
                if self.state.source_done(source.source_id):
                    log.info("Source %s already processed; skipping.", source.source_id)
                    stats.skipped += 1
                    continue
                try:
                    rendered_total += self._process_source(
                        source, integrations, platforms, stats
                    )
                except Exception as exc:  # noqa: BLE001
                    log.exception("Source %s failed", source.source_id)
                    stats.errors.append(f"source {source.source_id}: {exc}")
                    self.state.mark_source(source.source_id, status="error", error=str(exc))

        log.info("Pipeline finished: %s", stats.summary())
        return stats

    # -- per source ------------------------------------------------------
    def _process_source(
        self,
        source: SourceVideo,
        integrations: list[dict],
        platforms: list[str],
        stats: PipelineStats,
    ) -> int:
        engine = resolve_engine(self.config.clipping.engine)
        log.info("Processing source %s with engine=%s", source.source_id, engine)

        info = ffprobe(source.path)
        duration = source.duration or info.duration
        source.duration = duration
        self.state.mark_source(
            source.source_id,
            status="processing",
            url=source.url,
            title=source.title,
            duration=duration,
            engine=engine,
        )

        transcript = None
        native = None
        if engine in {"clipsai", "whisper"}:
            transcript, native = get_transcript(
                source.path,
                source.source_id,
                cache_dir=self.config.paths.work_dir,
                engine=engine,
                language=self.config.clipping.language,
                model_size=self.config.clipping.whisper_model,
                compute_type=self.config.clipping.compute_type,
            )

        if engine == "clipsai" and native is not None:
            candidates = find_clips_clipsai(native, self.config.clipping)
        elif engine in {"clipsai", "whisper"} and transcript and transcript.words:
            candidates = find_clips_transcript(transcript, self.config.clipping)
        else:
            candidates = find_clips_fixed(duration, self.config.clipping)

        log.info(
            "Found %d clip candidate(s) for %s (%s)",
            len(candidates), source.source_id, engine,
        )

        crops = []
        if engine == "clipsai":
            crops = get_clipsai_crops(
                source.path,
                aspect_ratio=(
                    self.config.clipping.render_width,
                    self.config.clipping.render_height,
                ),
            )

        rendered = 0
        for index, candidate in enumerate(candidates, start=1):
            if candidate.duration < self.config.clipping.min_seconds:
                continue
            key = clip_key(source.source_id, candidate.start, candidate.end)
            if self.state.clip_published(key):
                log.info("Clip %s already published; skipping.", key)
                stats.skipped += 1
                continue

            existing = self.state.data["clips"].get(key, {})
            existing_path = existing.get("path")
            if existing.get("status") in {"rendered", "published"} and existing_path and Path(existing_path).exists():
                clip = _clip_from_state(source, existing)
                log.info("Reusing rendered clip %s", existing_path)
            else:
                clip = self.clipper.render(
                    source_id=source.source_id,
                    source_url=source.url,
                    source_title=source.title,
                    source_path=source.path,
                    candidate=candidate,
                    index=index,
                    transcript=transcript,
                    crops=crops,
                    engine=engine,
                )
                stats.clips_rendered += 1
                self.state.mark_clip(
                    key,
                    status="rendered",
                    path=clip.path,
                    thumbnail=clip.thumbnail,
                    start=clip.start,
                    end=clip.end,
                    source_id=source.source_id,
                    score=clip.score,
                    engine=engine,
                )
            rendered += 1

            metadata = self.metadata.build(clip, platforms)
            try:
                results = self.publisher.publish_clip(
                    clip, metadata, integrations, schedule_index=rendered - 1
                )
                self._record_results(key, results, stats)
            except Exception as exc:  # noqa: BLE001
                log.error("Publish failed for clip %s: %s", key, exc)
                stats.errors.append(f"publish {key}: {exc}")

        self.state.mark_source(source.source_id, status="clipped", clips=len(candidates))
        return rendered

    def _record_results(
        self, key: str, results: list[PublishResult], stats: PipelineStats
    ) -> None:
        if not results:
            return
        real_ok = [r for r in results if r.status not in {"error", "dry_run"}]
        if real_ok:
            self.state.mark_clip(key, status="published")
            stats.clips_published += len(real_ok)
            self.state.record_publish(
                key, {"results": [r.to_dict() for r in results]}
            )
        for result in results:
            if result.status == "error":
                stats.errors.append(f"publish {key} {result.platform}: {result.error}")


def _clip_from_state(source: SourceVideo, info: dict) -> RenderedClip:
    return RenderedClip(
        source_id=source.source_id,
        source_url=source.url,
        source_title=source.title,
        start=float(info.get("start", 0.0)),
        end=float(info.get("end", 0.0)),
        path=info["path"],
        thumbnail=info.get("thumbnail"),
        transcript=info.get("transcript", ""),
        engine=info.get("engine", ""),
        score=float(info.get("score", 0.0)),
    )
