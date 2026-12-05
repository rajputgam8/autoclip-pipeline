"""Minimal Postiz public API client (https://docs.postiz.com/public-api)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

from .config import PublishingConfig

log = logging.getLogger("autoclip.postiz")


class PostizError(RuntimeError):
    pass


class PostizClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: int = 60,
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
    ):
        if not api_key:
            raise PostizError("POSTIZ_API_KEY is empty; set it in .env or the environment.")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": api_key})

    # -- http ------------------------------------------------------------
    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        last_error: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.request(
                    method, url, timeout=self.timeout, **kwargs
                )
            except requests.RequestException as exc:
                last_error = exc
                log.warning("Postiz %s %s failed (%s), attempt %d", method, path, exc, attempt)
            else:
                if resp.status_code in {429, 500, 502, 503, 504}:
                    last_error = PostizError(
                        f"{resp.status_code} from {path}: {resp.text[:300]}"
                    )
                    log.warning("Postiz %s %s retry %d: %s", method, path, attempt, resp.status_code)
                elif resp.status_code >= 400:
                    raise PostizError(
                        f"Postiz {method} {path} -> {resp.status_code}: {resp.text[:500]}"
                    )
                else:
                    if not resp.content:
                        return {}
                    try:
                        return resp.json()
                    except ValueError:
                        return {"raw": resp.text}
            time.sleep(min(30, 2 ** attempt))
        raise PostizError(f"Postiz {method} {path} failed after retries: {last_error}")

    # -- endpoints -------------------------------------------------------
    def me(self) -> dict[str, Any]:
        return self._request("GET", "/public/v1/me")

    def list_integrations(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/public/v1/integrations")
        return data if isinstance(data, list) else data.get("integrations", [])

    def list_groups(self) -> list[dict[str, Any]]:
        return self._request("GET", "/public/v1/groups")

    def upload_media(self, path: str, adjust: bool = False) -> dict[str, Any]:
        with open(path, "rb") as fh:
            files = {"file": (path.rsplit("/", 1)[-1], fh, "video/mp4")}
            data = {"adjust": "true" if adjust else "false"}
            return self._request("POST", "/public/v1/upload", files=files, data=data)

    def upload_from_url(self, url: str, adjust: bool = False) -> dict[str, Any]:
        return self._request(
            "POST",
            "/public/v1/upload-from-url",
            json={"url": url, "adjust": adjust},
        )

    def wait_for_media(
        self, media: dict[str, Any], timeout: int = 300, interval: int = 5
    ) -> dict[str, Any]:
        media_id = media.get("id")
        status = media.get("status")
        if not media_id or status in {None, "ready"}:
            return media
        deadline = time.time() + timeout
        while time.time() < deadline:
            if status in {"ready"}:
                return media
            if status == "failed":
                raise PostizError(f"Media {media_id} processing failed: {media.get('error')}")
            time.sleep(interval)
            media = self._request("GET", f"/public/v1/media/{media_id}/status")
            status = media.get("status")
        raise PostizError(f"Media {media_id} was not ready within {timeout}s")
        return media

    def create_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/public/v1/posts", json=payload)

    def get_posts(self, **params: Any) -> dict[str, Any]:
        return self._request("GET", "/public/v1/posts", params=params)

    def delete_post(self, post_id: str) -> Any:
        return self._request("DELETE", f"/public/v1/posts/{post_id}")

    def find_slot(self, integration_id: str) -> dict[str, Any]:
        return self._request("GET", f"/public/v1/find-slot/{integration_id}")


def integration_matches(identifier: str, wanted: str) -> bool:
    identifier = (identifier or "").lower()
    wanted = wanted.lower()
    return identifier == wanted or identifier.startswith(wanted + "-") or wanted.startswith(
        identifier + "-"
    )


def select_integrations(
    integrations: list[dict[str, Any]], config: PublishingConfig
) -> list[dict[str, Any]]:
    """Pick integrations by explicit id, else by platform identifier."""
    by_id = {i.get("id"): i for i in integrations}
    if config.integration_ids:
        selected = [by_id[i] for i in config.integration_ids if i in by_id]
        missing = [i for i in config.integration_ids if i not in by_id]
        if missing:
            raise PostizError(f"Integration id(s) not found in Postiz: {missing}")
        return selected

    selected = [
        i
        for i in integrations
        if any(integration_matches(i.get("identifier", ""), p) for p in config.platforms)
    ]
    if not selected and config.strict_integrations:
        available = sorted({i.get("identifier", "") for i in integrations})
        raise PostizError(
            f"No Postiz integrations match platforms {config.platforms}. "
            f"Available: {available}. Connect channels in Postiz or set "
            "POSTIZ_INTEGRATION_IDS."
        )
    return selected


def platform_for_integration(integration: dict[str, Any]) -> str:
    identifier = (integration.get("identifier") or "").lower()
    for known in ("youtube", "instagram", "tiktok", "x", "linkedin", "facebook", "threads"):
        if identifier.startswith(known):
            return known
    return identifier or "generic"


def next_schedule_time(
    index: int, config: PublishingConfig, base: Optional[datetime] = None
) -> datetime:
    if config.start_at:
        start = datetime.fromisoformat(config.start_at.replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
    else:
        start = base or datetime.now(timezone.utc) + timedelta(minutes=10)
    return start + timedelta(minutes=config.schedule_gap_minutes * index)


def build_post_payload(
    *,
    platforms_metadata: list[dict[str, Any]],
    media: dict[str, Any],
    post_type: str,
    date: datetime,
) -> dict[str, Any]:
    """Construct a Postiz /public/v1/posts request body.

    ``platforms_metadata`` is a list of dicts with ``integration_id``, ``content``,
    ``settings`` and ``platform``.
    """
    posts = []
    for item in platforms_metadata:
        posts.append(
            {
                "integration": {"id": item["integration_id"]},
                "value": [
                    {
                        "content": item["content"],
                        "image": [
                            {
                                "id": media["id"],
                                "path": media["path"],
                            }
                        ],
                    }
                ],
                "settings": item["settings"],
            }
        )
    return {
        "type": post_type,
        "shortLink": False,
        "date": date.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "tags": [],
        "posts": posts,
    }
