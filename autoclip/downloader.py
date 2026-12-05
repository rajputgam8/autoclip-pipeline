"""yt-dlp adapter: turn URLs / playlists / local files into source videos."""

from __future__ import annotations

import glob
import logging
import re
import shutil
from pathlib import Path
from typing import Any, Optional

from .config import DownloadConfig
from .models import SourceVideo

log = logging.getLogger("autoclip.download")

_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".avi"}
_JS_RUNTIME_FALLBACKS = {
    "deno": ("/usr/local/bin/deno", "/usr/bin/deno", "/root/.deno/bin/deno"),
    "node": ("/usr/local/bin/node", "/usr/bin/node"),
    "bun": ("/usr/local/bin/bun", "/usr/bin/bun", "/root/.bun/bin/bun"),
}


def _resolve_js_runtime(name: str, configured: Optional[str]) -> Optional[str]:
    if configured:
        path = Path(configured).expanduser()
        if path.is_dir():
            path = path / name
        if path.exists():
            return str(path)
        log.warning("Configured JavaScript runtime path does not exist: %s", configured)
    found = shutil.which(name)
    if found:
        return found
    for candidate in _JS_RUNTIME_FALLBACKS.get(name, ()):
        if Path(candidate).exists():
            return candidate
    return None


class DownloadError(RuntimeError):
    pass


def _safe_id(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-")
    return value[:80] or "source"


def is_local_file(url: str) -> bool:
    return not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url) and Path(url).exists()


class _YdlLogger:
    def debug(self, msg: str) -> None:
        if msg.startswith("[debug]"):
            log.debug(msg)

    def info(self, msg: str) -> None:
        log.debug(msg)

    def warning(self, msg: str) -> None:
        log.warning(msg)

    def error(self, msg: str) -> None:
        log.error(msg)


class Downloader:
    def __init__(self, config: DownloadConfig, work_dir: str):
        self.config = config
        self.download_dir = Path(work_dir) / "downloads"
        self.download_dir.mkdir(parents=True, exist_ok=True)

    def _base_opts(self) -> dict[str, Any]:
        runtime = (self.config.js_runtime or "deno").strip().lower()
        runtime_path = _resolve_js_runtime(runtime, self.config.js_runtime_path)
        if runtime_path is None:
            log.warning(
                "JavaScript runtime %r was not found. YouTube extraction may fail; "
                "install Deno or set download.js_runtime_path.",
                runtime,
            )
        opts: dict[str, Any] = {
            "format": self.config.format,
            "outtmpl": str(self.download_dir / "%(id)s.%(ext)s"),
            "merge_output_format": "mp4",
            "noprogress": True,
            "quiet": True,
            "no_warnings": False,
            "logger": _YdlLogger(),
            "writeinfojson": True,
            "ignoreerrors": True,
            "retries": 3,
            "fragment_retries": 3,
            "concurrent_fragment_downloads": 4,
            "js_runtimes": {runtime: ({"path": runtime_path} if runtime_path else {})},
        }
        if self.config.cookies_file:
            opts["cookiefile"] = self.config.cookies_file
        if self.config.playlist_items:
            opts["playlist_items"] = self.config.playlist_items
        if self.config.extra_args:
            opts["postprocessor_args"] = self.config.extra_args
        return opts

    def download(self, url: str) -> list[SourceVideo]:
        """Download one URL (video or playlist) and return the resulting sources."""
        if is_local_file(url):
            return [self._from_local(url)]

        try:
            import yt_dlp
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise DownloadError(
                "yt-dlp is not installed. Run: pip install -r requirements.txt"
            ) from exc

        log.info("Downloading %s", url)
        with yt_dlp.YoutubeDL(self._base_opts()) as ydl:
            info = ydl.extract_info(url, download=True)

        if info is None:
            raise DownloadError(f"yt-dlp returned no data for {url}")

        if info.get("_type") == "playlist" or "entries" in info:
            results = []
            for entry in info.get("entries") or []:
                if not entry:
                    continue
                source = self._from_info(entry)
                if source:
                    results.append(source)
            log.info("Playlist yielded %d source(s)", len(results))
            return results

        source = self._from_info(info)
        if not source:
            raise DownloadError(f"Could not resolve a downloaded file for {url}")
        return [source]

    def _find_file(self, video_id: str) -> Optional[str]:
        matches = glob.glob(str(self.download_dir / f"{glob.escape(video_id)}.*"))
        for match in matches:
            if Path(match).suffix.lower() in _VIDEO_EXTS:
                return str(Path(match).resolve())
        return None

    def _from_info(self, info: dict[str, Any]) -> Optional[SourceVideo]:
        video_id = str(info.get("id") or "")
        path: Optional[str] = None
        for dl in info.get("requested_downloads") or []:
            filepath = dl.get("filepath") or dl.get("_filename")
            if filepath and Path(filepath).exists():
                path = str(Path(filepath).resolve())
                break
        if not path and video_id:
            path = self._find_file(video_id)
        if not path:
            log.warning("No output file found for %s", video_id or info.get("title"))
            return None

        return SourceVideo(
            source_id=_safe_id(video_id or Path(path).stem),
            url=info.get("webpage_url") or info.get("original_url") or path,
            path=path,
            title=(info.get("title") or Path(path).stem).strip(),
            duration=float(info.get("duration") or 0.0),
            uploader=info.get("uploader") or "",
        )

    def _from_local(self, path: str) -> SourceVideo:
        resolved = str(Path(path).resolve())
        return SourceVideo(
            source_id=_safe_id(Path(path).stem),
            url=resolved,
            path=resolved,
            title=Path(path).stem,
            duration=0.0,
        )
