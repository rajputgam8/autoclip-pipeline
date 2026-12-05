"""High-level publishing: map clips + metadata to Postiz posts."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import PublishingConfig
from .models import PlatformMetadata, PublishResult, RenderedClip
from .postiz import (
    PostizClient,
    PostizError,
    build_post_payload,
    next_schedule_time,
    platform_for_integration,
    select_integrations,
)

log = logging.getLogger("autoclip.publisher")


class Publisher:
    def __init__(self, config: PublishingConfig, data_dir: str = "data"):
        self.config = config
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.data_dir / "publish-manifest.jsonl"
        self._client: Optional[PostizClient] = None

    @property
    def dry_run(self) -> bool:
        return self.config.dry_run or not self.config.api_key

    @property
    def client(self) -> PostizClient:
        if self._client is None:
            self._client = PostizClient(
                self.config.base_url,
                self.config.api_key,
                max_retries=self.config.max_retries,
            )
        return self._client

    def integrations(self) -> list[dict[str, Any]]:
        return select_integrations(self.client.list_integrations(), self.config)

    def publish_clip(
        self,
        clip: RenderedClip,
        metadata: dict[str, PlatformMetadata],
        integrations: list[dict[str, Any]],
        schedule_index: int = 0,
    ) -> list[PublishResult]:
        if not integrations:
            return []

        when = next_schedule_time(schedule_index, self.config)

        if self.dry_run:
            return self._dry_run_publish(clip, metadata, integrations, when)

        media = self.client.upload_media(clip.path)
        media = self.client.wait_for_media(media)
        if media.get("status") == "failed" or not media.get("id"):
            raise PostizError(f"Media upload failed for {clip.path}: {media}")

        results: list[PublishResult] = []
        for offset, integration in enumerate(integrations):
            identifier = integration.get("identifier", "")
            platform = platform_for_integration(integration)
            meta = metadata.get(platform)
            if meta is None:
                log.warning("No metadata for platform %s (%s)", platform, identifier)
                continue

            post_date = when
            if self.config.post_type == "schedule":
                post_date = next_schedule_time(schedule_index, self.config)
            elif self.config.post_type == "now":
                post_date = datetime.now(timezone.utc)

            payload = build_post_payload(
                platforms_metadata=[
                    {
                        "integration_id": integration["id"],
                        "content": meta.caption,
                        "settings": meta.settings,
                        "platform": platform,
                    }
                ],
                media=media,
                post_type=self.config.post_type,
                date=post_date,
            )
            try:
                response = self.client.create_post(payload)
                post_id = str(
                    response.get("id")
                    or (response.get("posts") or [{}])[0].get("id")
                    or response.get("group")
                    or ""
                ) or None
                results.append(
                    PublishResult(
                        platform=platform,
                        integration_id=integration["id"],
                        status=self.config.post_type,
                        post_id=post_id,
                        scheduled_for=post_date.isoformat(),
                    )
                )
                log.info("Queued %s post for %s (%s)", self.config.post_type, platform, identifier)
            except Exception as exc:  # noqa: BLE001
                log.error("Publishing to %s failed: %s", identifier, exc)
                results.append(
                    PublishResult(
                        platform=platform,
                        integration_id=integration["id"],
                        status="error",
                        error=str(exc),
                        scheduled_for=post_date.isoformat(),
                    )
                )
        return results

    def _dry_run_publish(
        self,
        clip: RenderedClip,
        metadata: dict[str, PlatformMetadata],
        integrations: list[dict[str, Any]],
        when: datetime,
    ) -> list[PublishResult]:
        results = []
        payloads = []
        for integration in integrations:
            platform = platform_for_integration(integration)
            meta = metadata.get(platform)
            if meta is None:
                continue
            payload = build_post_payload(
                platforms_metadata=[
                    {
                        "integration_id": integration["id"],
                        "content": meta.caption,
                        "settings": meta.settings,
                        "platform": platform,
                    }
                ],
                media={"id": "DRY_RUN_MEDIA", "path": f"file://{Path(clip.path).resolve()}"},
                post_type=self.config.post_type,
                date=when,
            )
            payloads.append({"platform": platform, "integration": integration, "payload": payload})
            results.append(
                PublishResult(
                    platform=platform,
                    integration_id=integration["id"],
                    status="dry_run",
                    scheduled_for=when.isoformat(),
                )
            )

        entry = {
            "clip": clip.to_dict(),
            "metadata": {k: vars(v) for k, v in metadata.items()},
            "posts": payloads,
        }
        with self.manifest_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        log.info("Dry run: wrote %d post(s) to %s", len(payloads), self.manifest_path)
        return results
