import json
from datetime import datetime, timezone

import pytest

from autoclip.config import PublishingConfig
from autoclip.postiz import (
    PostizClient,
    PostizError,
    build_post_payload,
    integration_matches,
    select_integrations,
    platform_for_integration,
)


class FakeResp:
    def __init__(self, data, status=200):
        self.status_code = status
        self._data = data
        self.content = b"{}"
        self.text = json.dumps(data)

    def json(self):
        return self._data


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def request(self, method, url, timeout=None, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/public/v1/integrations"):
            return FakeResp([{"id": "i1", "identifier": "youtube"}])
        if url.endswith("/public/v1/upload"):
            return FakeResp({"id": "m1", "path": "https://cdn/x.mp4", "status": "ready"})
        if "/media/m2/status" in url:
            return FakeResp({"id": "m2", "path": "https://cdn/y.mp4", "status": "ready"})
        if url.endswith("/public/v1/posts"):
            return FakeResp({"id": "post1"})
        return FakeResp({})


def test_integration_matching():
    assert integration_matches("instagram-standalone", "instagram")
    assert integration_matches("youtube", "youtube")
    assert not integration_matches("tiktok", "youtube")
    assert platform_for_integration({"identifier": "instagram-standalone"}) == "instagram"


def test_select_integrations_by_platform_and_id():
    integrations = [
        {"id": "a", "identifier": "youtube"},
        {"id": "b", "identifier": "instagram-standalone"},
        {"id": "c", "identifier": "tiktok"},
    ]
    cfg = PublishingConfig(platforms=["youtube", "instagram"])
    selected = select_integrations(integrations, cfg)
    assert {i["id"] for i in selected} == {"a", "b"}

    cfg2 = PublishingConfig(integration_ids=["c"])
    assert select_integrations(integrations, cfg2)[0]["id"] == "c"


def test_select_integrations_strict_raises():
    cfg = PublishingConfig(platforms=["linkedin"], strict_integrations=True)
    with pytest.raises(PostizError):
        select_integrations([{"id": "a", "identifier": "youtube"}], cfg)


def test_build_post_payload_shape():
    payload = build_post_payload(
        platforms_metadata=[
            {
                "integration_id": "i1",
                "content": "hello #shorts",
                "settings": {"__type": "youtube", "title": "t", "type": "public"},
                "platform": "youtube",
            }
        ],
        media={"id": "m1", "path": "https://cdn/x.mp4"},
        post_type="schedule",
        date=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
    )
    assert payload["type"] == "schedule"
    assert payload["posts"][0]["integration"]["id"] == "i1"
    assert payload["posts"][0]["value"][0]["image"][0]["id"] == "m1"
    assert payload["date"].endswith("Z")


def test_client_upload_and_create(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"not-a-real-video")
    session = FakeSession()
    client = PostizClient("https://api.postiz.com", "key", session=session)

    media = client.upload_media(str(clip))
    assert media["id"] == "m1"
    ready = client.wait_for_media({"id": "m2", "status": "processing"})
    assert ready["status"] == "ready"

    response = client.create_post({"type": "now"})
    assert response["id"] == "post1"
    assert session.headers["Authorization"] == "key"
    assert any(call[1].endswith("/public/v1/upload") for call in session.calls)


def test_client_requires_api_key():
    with pytest.raises(PostizError):
        PostizClient("https://api.postiz.com", "")
