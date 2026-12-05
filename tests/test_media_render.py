from pathlib import Path

from autoclip.captions import write_ass
from autoclip.media import ffprobe, render_vertical_clip
from autoclip.models import Word


def test_render_vertical_clip(tiny_video, tmp_path):
    out = tmp_path / "out.mp4"
    render_vertical_clip(
        source=tiny_video,
        out_path=str(out),
        start=0.5,
        end=3.5,
        width=1080,
        height=1920,
        fit_mode="crop",
        captions_path=None,
    )
    assert out.exists()
    info = ffprobe(str(out))
    assert (info.width, info.height) == (1080, 1920)
    assert 2.5 <= info.duration <= 4.5
    assert info.has_audio


def test_render_with_burned_captions(tiny_video, tmp_path):
    ass = tmp_path / "c.ass"
    write_ass(
        str(ass),
        [Word("hello", 0.6, 1.2), Word("world", 1.2, 1.9)],
        0.5,
        3.5,
        preset_name="pop",
    )
    out = tmp_path / "captioned.mp4"
    render_vertical_clip(
        source=tiny_video,
        out_path=str(out),
        start=0.5,
        end=3.5,
        captions_path=str(ass),
    )
    assert out.exists()
    assert out.stat().st_size > 1000


def test_render_pad_mode(tiny_video, tmp_path):
    out = tmp_path / "pad.mp4"
    render_vertical_clip(
        source=tiny_video,
        out_path=str(out),
        start=0.0,
        end=2.0,
        fit_mode="pad",
    )
    info = ffprobe(str(out))
    assert (info.width, info.height) == (1080, 1920)
