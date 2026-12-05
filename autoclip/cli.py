"""Command line interface for the AutoClip pipeline."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

from .captions import preset_names
from .config import Config, load_config
from .logging_utils import setup_logging
from .pipeline import Pipeline


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-c", "--config", help="Path to config.yaml")
    parser.add_argument("--log-level", default=None, help="DEBUG, INFO, WARNING, ERROR")
    parser.add_argument("--json-logs", action="store_true", help="Emit JSON logs")


def _apply_overrides(config: Config, args: argparse.Namespace) -> Config:
    if getattr(args, "dry_run", False):
        config.publishing.dry_run = True
    if getattr(args, "engine", None):
        config.clipping.engine = args.engine
    if getattr(args, "max_clips", None):
        config.clipping.max_clips = args.max_clips
    if getattr(args, "no_captions", False):
        config.clipping.burn_captions = False
    if getattr(args, "post_type", None):
        config.publishing.post_type = args.post_type
    if getattr(args, "platforms", None):
        config.publishing.platforms = [
            p.strip() for p in args.platforms.split(",") if p.strip()
        ]
    return config


def cmd_run(args: argparse.Namespace) -> int:
    config = _apply_overrides(load_config(args.config), args)
    pipeline = Pipeline(config)
    stats = pipeline.run(sources=args.source or None, limit=args.limit)
    if stats.errors:
        print(json.dumps({"stats": stats.__dict__}, indent=2), file=sys.stderr)
        return 1
    print(stats.summary())
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    config.ensure_dirs()
    from .downloader import Downloader

    downloader = Downloader(config.download, config.paths.work_dir)
    for url in args.source:
        for source in downloader.download(url):
            print(json.dumps(source.to_dict(), indent=2))
    return 0


def cmd_clip(args: argparse.Namespace) -> int:
    config = _apply_overrides(load_config(args.config), args)
    config.publishing.dry_run = True
    pipeline = Pipeline(config)
    stats = pipeline.run(sources=[args.source], limit=args.limit)
    print(stats.summary())
    return 0 if not stats.errors else 1


def cmd_publish(args: argparse.Namespace) -> int:
    """Publish an already-rendered clip file (re-renders metadata only)."""
    from .metadata import MetadataGenerator
    from .models import RenderedClip
    from .postiz import platform_for_integration
    from .publisher import Publisher

    config = _apply_overrides(load_config(args.config), args)
    path = Path(args.clip).resolve()
    if not path.exists():
        print(f"Clip not found: {path}", file=sys.stderr)
        return 2

    publisher = Publisher(config.publishing, config.paths.data_dir)
    integrations = publisher.integrations() if not publisher.dry_run else [
        {"id": f"dry-run-{p}", "identifier": p} for p in config.publishing.platforms
    ]
    platforms = sorted({platform_for_integration(i) for i in integrations})
    clip = RenderedClip(
        source_id=path.stem,
        source_url=str(path),
        source_title=args.title or path.stem,
        start=0.0,
        end=0.0,
        path=str(path),
        transcript=args.caption or "",
    )
    metadata = MetadataGenerator(config.metadata, config.publishing).build(clip, platforms)
    results = publisher.publish_clip(clip, metadata, integrations)
    print(json.dumps([r.to_dict() for r in results], indent=2))
    return 0 if all(r.status != "error" for r in results) else 1


def cmd_integrations(args: argparse.Namespace) -> int:
    from .postiz import PostizClient

    config = load_config(args.config)
    if not config.publishing.api_key:
        print("POSTIZ_API_KEY is not set.", file=sys.stderr)
        return 2
    client = PostizClient(config.publishing.base_url, config.publishing.api_key)
    print(json.dumps(client.list_integrations(), indent=2))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    checks: list[tuple[str, bool, str]] = []

    py = sys.version_info
    checks.append(("python>=3.10", py >= (3, 10), f"{py.major}.{py.minor}.{py.micro}"))
    checks.append(("ffmpeg", shutil.which("ffmpeg") is not None, shutil.which("ffmpeg") or "missing"))
    checks.append(("ffprobe", shutil.which("ffprobe") is not None, shutil.which("ffprobe") or "missing"))
    checks.append(("yt-dlp", importlib.util.find_spec("yt_dlp") is not None, "installed" if importlib.util.find_spec("yt_dlp") else "pip install yt-dlp"))
    checks.append(("yt-dlp-ejs", importlib.util.find_spec("yt_dlp_ejs") is not None, "installed" if importlib.util.find_spec("yt_dlp_ejs") else "pip install yt-dlp-ejs"))
    checks.append(("deno", shutil.which("deno") is not None, shutil.which("deno") or "install from https://deno.land"))
    checks.append(("clipsai", importlib.util.find_spec("clipsai") is not None, "installed" if importlib.util.find_spec("clipsai") else "optional: pip install -r requirements-clipsai.txt"))
    checks.append(("faster-whisper", importlib.util.find_spec("faster_whisper") is not None, "installed" if importlib.util.find_spec("faster_whisper") else "optional fallback"))
    checks.append(("PYANNOTE_AUTH_TOKEN", bool(os.environ.get("PYANNOTE_AUTH_TOKEN")), "set" if os.environ.get("PYANNOTE_AUTH_TOKEN") else "needed for ClipsAI speaker reframing"))
    checks.append(("POSTIZ_API_KEY", bool(config.publishing.api_key), "set" if config.publishing.api_key else "dry-run only"))
    checks.append(("ffmpeg libass", _has_libass(), "subtitle burning available" if _has_libass() else "captions may fail (install ffmpeg with libass)"))

    width = max(len(name) for name, _, _ in checks)
    for name, ok, detail in checks:
        mark = "ok " if ok else "!! "
        print(f"[{mark}] {name.ljust(width)}  {detail}")
    print(f"\nconfig: {json.dumps(config.redacted(), indent=2)}")
    return 0 if all(ok for name, ok, _ in checks if name in {"python>=3.10", "ffmpeg", "ffprobe"}) else 1


def _has_libass() -> bool:
    if not shutil.which("ffmpeg"):
        return False
    import subprocess

    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-filters"],
            capture_output=True, text=True, timeout=20,
        ).stdout
        return "subtitles" in out
    except Exception:  # noqa: BLE001
        return False


def cmd_presets(_args: argparse.Namespace) -> int:
    print("\n".join(preset_names()))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autoclip",
        description="Download with yt-dlp, clip with ClipsAI, publish with Postiz.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Run the full pipeline")
    _add_common(run)
    run.add_argument("-s", "--source", action="append", help="Source URL or local file (repeatable)")
    run.add_argument("--limit", type=int, help="Max source videos to process")
    run.add_argument("--dry-run", action="store_true", help="Render + build posts without publishing")
    run.add_argument("--engine", choices=["auto", "clipsai", "whisper", "fixed"])
    run.add_argument("--max-clips", type=int)
    run.add_argument("--no-captions", action="store_true")
    run.add_argument("--post-type", choices=["now", "schedule", "draft"])
    run.add_argument("--platforms", help="Comma separated, e.g. youtube,instagram,tiktok")
    run.set_defaults(func=cmd_run)

    download = sub.add_parser("download", help="Download source video(s) with yt-dlp")
    _add_common(download)
    download.add_argument("-s", "--source", action="append", required=True)
    download.set_defaults(func=cmd_download)

    clip = sub.add_parser("clip", help="Clip a local file without publishing")
    _add_common(clip)
    clip.add_argument("-s", "--source", required=True, help="Local video file or URL")
    clip.add_argument("--limit", type=int)
    clip.add_argument("--dry-run", action="store_true", default=True)
    clip.add_argument("--engine", choices=["auto", "clipsai", "whisper", "fixed"])
    clip.add_argument("--max-clips", type=int)
    clip.add_argument("--no-captions", action="store_true")
    clip.add_argument("--platforms")
    clip.add_argument("--post-type", choices=["now", "schedule", "draft"], default="draft")
    clip.set_defaults(func=cmd_clip)

    publish = sub.add_parser("publish", help="Publish an already-rendered clip")
    _add_common(publish)
    publish.add_argument("clip", help="Path to an mp4 clip")
    publish.add_argument("--title")
    publish.add_argument("--caption")
    publish.add_argument("--dry-run", action="store_true")
    publish.add_argument("--platforms")
    publish.add_argument("--post-type", choices=["now", "schedule", "draft"])
    publish.set_defaults(func=cmd_publish)

    integrations = sub.add_parser("integrations", help="List connected Postiz channels")
    _add_common(integrations)
    integrations.set_defaults(func=cmd_integrations)

    doctor = sub.add_parser("doctor", help="Check the local environment")
    _add_common(doctor)
    doctor.set_defaults(func=cmd_doctor)

    presets = sub.add_parser("presets", help="List caption presets")
    _add_common(presets)
    presets.set_defaults(func=cmd_presets)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.log_level, args.json_logs)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
