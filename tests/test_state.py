from autoclip.state import State, clip_key


def test_clip_key_is_stable():
    assert clip_key("abc", 1.234, 5.678) == clip_key("abc", 1.234, 5.678)
    assert clip_key("abc", 1.0, 2.0) != clip_key("abc", 1.0, 2.1)


def test_state_roundtrip(tmp_path):
    path = tmp_path / "state.json"
    state = State(str(path))
    state.mark_source("src1", status="clipped", title="Hello")
    key = clip_key("src1", 1.0, 9.0)
    state.mark_clip(key, status="published", path="/x.mp4")
    state.record_publish(key, {"platform": "youtube"})
    assert path.exists()

    reloaded = State(str(path))
    assert reloaded.source_done("src1") is True
    assert reloaded.clip_published(key) is True
    assert reloaded.data["published"][0]["platform"] == "youtube"


def test_corrupt_state_is_backed_up(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    state = State(str(path))
    assert state.data["version"] == 1
    assert (tmp_path / "state.json.corrupt").exists()
