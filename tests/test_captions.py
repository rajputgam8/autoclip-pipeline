from autoclip.captions import (
    PRESETS,
    build_ass,
    has_caption_events,
    preset_names,
    safe_preset,
    write_ass,
)
from autoclip.models import Word


def test_build_ass_contains_karaoke_events():
    words = [
        Word("hello", 0.0, 0.4),
        Word("world", 0.4, 0.9),
        Word("this", 1.2, 1.5),
        Word("is", 1.5, 1.7),
        Word("great", 1.7, 2.2),
    ]
    ass = build_ass(words, 0.0, 3.0, "pop", 1080, 1920)
    assert "[Script Info]" in ass
    assert "PlayResX: 1080" in ass
    assert "Dialogue:" in ass
    assert "\\k" in ass
    assert "HELLO" in ass
    assert has_caption_events(ass)


def test_words_outside_clip_are_excluded():
    words = [Word("before", 0.0, 0.5), Word("inside", 5.0, 5.5), Word("after", 20.0, 20.5)]
    ass = build_ass(words, 4.0, 10.0)
    assert "INSIDE" in ass
    assert "BEFORE" not in ass
    assert "AFTER" not in ass


def test_non_karaoke_preset():
    words = [Word("plain", 0.0, 1.0), Word("text", 1.0, 2.0)]
    ass = build_ass(words, 0.0, 2.0, "clean")
    assert "\\k" not in ass
    assert "plain text" in ass


def test_presets_and_safe_fallback():
    assert "pop" in preset_names()
    assert len(PRESETS) >= 10
    assert safe_preset("does-not-exist") == "pop"


def test_write_ass(tmp_path):
    out = tmp_path / "captions.ass"
    wrote = write_ass(str(out), [Word("hi", 0.0, 1.0)], 0.0, 1.0)
    assert out.exists()
    assert wrote == str(out)
    assert "Dialogue:" in out.read_text(encoding="utf-8")
