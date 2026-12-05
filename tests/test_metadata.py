from autoclip.config import MetadataConfig, PublishingConfig
from autoclip.metadata import MetadataGenerator, build_hashtags, extract_hook, keywords
from autoclip.models import RenderedClip


def make_clip(text: str) -> RenderedClip:
    return RenderedClip(
        source_id="s1",
        source_url="https://example.com",
        source_title="Source title",
        start=0,
        end=30,
        path="/tmp/clip.mp4",
        transcript=text,
    )


def test_extract_hook_prefers_question():
    hook = extract_hook("This is a normal sentence. How did nobody notice this? And more.")
    assert hook.startswith("How")


def test_keywords_ignore_stopwords():
    words = keywords("The secret to making money is to stop wasting money on the wrong things")
    assert "money" in words
    assert "the" not in words


def test_hashtags_are_clean_and_deduped():
    tags = build_hashtags("money money secret secret", "tiktok", MetadataConfig(hashtag_count=5))
    assert tags
    assert all(t.startswith("#") for t in tags)
    assert len(tags) == len(set(tags))
    assert "#fyp" in tags


def test_youtube_metadata_title_and_settings():
    gen = MetadataGenerator(MetadataConfig(), PublishingConfig())
    meta = gen.for_platform(make_clip("How I made $10,000 in one month. This is the secret."), "youtube")
    assert meta.title.endswith("#Shorts")
    assert len(meta.title) <= 100
    assert meta.settings["__type"] == "youtube"
    assert meta.settings["type"] == "public"
    assert meta.settings["selfDeclaredMadeForKids"] == "no"
    assert isinstance(meta.settings["tags"], list)
    assert meta.caption


def test_tiktok_metadata_required_fields():
    gen = MetadataGenerator(MetadataConfig(), PublishingConfig())
    meta = gen.for_platform(make_clip("Stop making this mistake with your money."), "tiktok")
    s = meta.settings
    for key in (
        "title", "privacy_level", "duet", "stitch", "comment",
        "autoAddMusic", "brand_content_toggle", "brand_organic_toggle",
        "content_posting_method",
    ):
        assert key in s
    assert s["content_posting_method"] == "DIRECT_POST"
    assert len(meta.title) <= 90


def test_instagram_metadata_uses_reels_caption():
    gen = MetadataGenerator(MetadataConfig(), PublishingConfig())
    meta = gen.for_platform(make_clip("A great tip for creators."), "instagram")
    assert meta.settings["__type"] == "instagram"
    assert meta.settings["post_type"] == "post"
    assert "\n.\n" in meta.caption
