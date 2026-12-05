"""Web interface for the AutoClip pipeline.

Run with:

    python -m autoclip.webapp           # http://127.0.0.1:8000
    autoclip-web --host 0.0.0.0 --port 8000

The web layer is a thin wrapper around :class:`autoclip.pipeline.Pipeline`.
Each job gets an isolated ``data/`` + ``work/`` directory so every run renders
cleanly instead of being skipped by the shared CLI ledger.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .captions import preset_names
from .clipper import available_engines
from .config import load_config
from .pipeline import Pipeline

log = logging.getLogger("autoclip.web")

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_DIR = WEB_DIR / "static"
BASE_DIR = Path(os.environ.get("AUTOCLIP_WEB_DATA", Path.cwd() / "webdata"))
UPLOAD_DIR = BASE_DIR / "uploads"

_ENGINES = {"auto", "clipsai", "whisper", "fixed"}
_FITS = {"crop", "blur", "pad"}
_POST_TYPES = {"now", "schedule", "draft"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", name or "upload").strip("-")
    return name[:120] or "upload"


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
class Job:
    def __init__(
        self,
        job_id: str,
        params: dict[str, Any],
        source: str,
        work_dir: Path,
        data_dir: Path,
    ) -> None:
        self.id = job_id
        self.params = params
        self.source = source
        self.work_dir = work_dir
        self.data_dir = data_dir
        self.status = "queued"
        self.stage = "queued"
        self.progress = 0
        self.total_clips = 0
        self.rendered = 0
        self.error: Optional[str] = None
        self.stats: Optional[dict[str, Any]] = None
        self.source_title = ""
        self.clips: list[dict[str, Any]] = []
        self.logs: list[dict[str, Any]] = []
        self.created_at = _now()
        self.updated_at = self.created_at
        self._seen_render: set[str] = set()

    # -- logging / progress ------------------------------------------------
    def add_log(self, message: str, level: str = "INFO") -> None:
        self.logs.append({"ts": _now(), "level": level, "message": message})
        if len(self.logs) > 800:
            self.logs = self.logs[-800:]
        self._advance(message)
        self.updated_at = _now()

    def _advance(self, message: str) -> None:
        low = message.lower()
        if "downloading" in low:
            self.stage, self.progress = "downloading", max(self.progress, 8)
        if "processing source" in low:
            self.stage, self.progress = "preparing", max(self.progress, 18)
        match = re.search(r"found (\d+) clip candidate", low)
        if match:
            self.total_clips = int(match.group(1))
            self.stage, self.progress = "clipping", max(self.progress, 28)
        if "rendering " in low and "->" in low:
            self.rendered += 1
            self.stage = "rendering"
            total = max(1, self.total_clips)
            self.progress = max(self.progress, 28 + int(62 * self.rendered / total))
        if "dry run: wrote" in low or "queued " in low or "publishing to" in low:
            self.stage, self.progress = "publishing", max(self.progress, 92)
        if "pipeline finished" in low:
            self.stage, self.progress = "finishing", max(self.progress, 98)

    def to_dict(self, *, include_logs: bool = True) -> dict[str, Any]:
        data = {
            "id": self.id,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "params": self.params,
            "source": self.source,
            "source_title": self.source_title,
            "error": self.error,
            "stats": self.stats,
            "total_clips": self.total_clips,
            "rendered": self.rendered,
            "clips": self.clips,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if include_logs:
            data["logs"] = self.logs
        return data


class _JobLogHandler(logging.Handler):
    def __init__(self, job: Job) -> None:
        super().__init__()
        self.job = job

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.job.add_log(record.getMessage(), record.levelname)
        except Exception:  # pragma: no cover - never break the pipeline
            pass


class JobManager:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.lock = threading.RLock()
        self._load_existing()

    # -- persistence -------------------------------------------------------
    def _persist(self, job: Job) -> None:
        try:
            path = job.data_dir.parent / "job.json"
            path.write_text(
                json.dumps(job.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as exc:  # pragma: no cover
            log.warning("Could not persist job %s: %s", job.id, exc)

    def _load_existing(self) -> None:
        for entry in sorted(self.base_dir.iterdir()):
            meta = entry / "job.json"
            if not meta.is_file():
                continue
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                job = Job(
                    data["id"],
                    data.get("params", {}),
                    data.get("source", ""),
                    entry / "work",
                    entry / "data",
                )
                job.status = data.get("status", "done")
                if job.status in {"queued", "running"}:
                    job.status = "error"
                    job.error = "Server restarted while this job was running."
                job.stage = data.get("stage", job.status)
                job.progress = data.get("progress", 100)
                job.total_clips = data.get("total_clips", 0)
                job.rendered = data.get("rendered", 0)
                job.error = data.get("error", job.error)
                job.stats = data.get("stats")
                job.source_title = data.get("source_title", "")
                job.clips = data.get("clips", [])
                job.logs = data.get("logs", [])
                job.created_at = data.get("created_at", job.created_at)
                job.updated_at = data.get("updated_at", job.updated_at)
                self.jobs[job.id] = job
            except (OSError, ValueError, KeyError):
                continue

    # -- public API --------------------------------------------------------
    def create(self, params: dict[str, Any], source: str) -> Job:
        job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        job_dir = self.base_dir / job_id
        data_dir = job_dir / "data"
        work_dir = job_dir / "work"
        data_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        job = Job(job_id, params, source, work_dir, data_dir)
        with self.lock:
            self.jobs[job_id] = job
            self._persist(job)

        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()
        return job

    def get(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def list(self) -> list[Job]:
        return sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)

    def delete(self, job_id: str) -> None:
        with self.lock:
            job = self.jobs.pop(job_id, None)
        if job is None:
            raise KeyError(job_id)
        shutil.rmtree(self.base_dir / job_id, ignore_errors=True)

    def resume(self, job_id: str) -> Job:
        """Re-run a finished/failed job, reusing its downloads and renders."""
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job.status == "running":
                return job
            local = self._local_download(job)
            if local:
                job.source = local
            job.status = "queued"
            job.stage = "queued"
            job.progress = 0
            job.rendered = 0
            job.total_clips = 0
            job.clips = []
            job.error = None
            job.updated_at = _now()
            self._persist(job)

        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()
        return job

    @staticmethod
    def _local_download(job: "Job") -> Optional[str]:
        downloads = job.work_dir / "downloads"
        if not downloads.is_dir():
            return None
        candidates = [
            p
            for p in downloads.iterdir()
            if p.is_file()
            and p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".avi"}
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda p: p.stat().st_size, reverse=True)
        return str(candidates[0].resolve())

    # -- execution ---------------------------------------------------------
    def _run(self, job: Job) -> None:
        handler = _JobLogHandler(job)
        handler.setFormatter(logging.Formatter("%(message)s"))
        root = logging.getLogger("autoclip")
        root.addHandler(handler)
        old_level = root.level
        root.setLevel(logging.INFO)

        try:
            job.status = "running"
            job.stage = "starting"
            job.progress = 3
            job.updated_at = _now()

            config = load_config()
            config.paths.data_dir = str(job.data_dir)
            config.paths.work_dir = str(job.work_dir)
            config.paths.state_file = str(job.data_dir / "state.json")

            p = job.params
            clip = config.clipping
            clip.engine = p.get("engine", "auto")
            clip.max_clips = int(p.get("max_clips", 3))
            clip.min_seconds = int(p.get("min_seconds", 20))
            clip.max_seconds = int(p.get("max_seconds", 90))
            clip.caption_preset = p.get("caption_preset", "pop")
            clip.fit_mode = p.get("fit_mode", "crop")
            clip.burn_captions = bool(p.get("burn_captions", True))

            pub = config.publishing
            pub.dry_run = bool(p.get("dry_run", True))
            platforms = p.get("platforms") or ["youtube"]
            pub.platforms = [str(x) for x in platforms]
            post_type = p.get("post_type", "draft")
            pub.post_type = post_type if post_type in _POST_TYPES else "draft"

            pipeline = Pipeline(config)
            stats = pipeline.run(sources=[job.source], limit=1)
            job.stats = {
                "sources": stats.sources,
                "downloaded": stats.downloaded,
                "rendered": stats.clips_rendered,
                "published": stats.clips_published,
                "skipped": stats.skipped,
                "errors": stats.errors,
            }
            job.clips = self._collect_clips(job)
            job.status = "error" if stats.errors else "done"
            if stats.errors:
                job.error = "; ".join(stats.errors)
            job.stage = job.status
            job.progress = 100
        except Exception as exc:  # noqa: BLE001
            log.exception("Job %s failed", job.id)
            job.status = "error"
            job.stage = "error"
            job.error = str(exc)
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
            job.updated_at = _now()
            self._persist(job)

    def _collect_clips(self, job: Job) -> list[dict[str, Any]]:
        state_path = job.data_dir / "state.json"
        clips: list[dict[str, Any]] = []
        if not state_path.exists():
            return clips
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return clips

        for source in (state.get("sources") or {}).values():
            if source.get("title"):
                job.source_title = source["title"]
                break

        for key, info in (state.get("clips") or {}).items():
            path = info.get("path")
            if not path:
                continue
            abs_path = Path(path)
            if not abs_path.is_absolute():
                abs_path = (Path.cwd() / abs_path).resolve()
            if not abs_path.exists():
                continue
            try:
                rel = abs_path.resolve().relative_to(job.work_dir.resolve())
            except ValueError:
                rel = Path(abs_path.name)
            thumb_rel = None
            thumb = info.get("thumbnail")
            if thumb:
                thumb_abs = Path(thumb)
                if not thumb_abs.is_absolute():
                    thumb_abs = (Path.cwd() / thumb_abs).resolve()
                if thumb_abs.exists():
                    try:
                        thumb_rel = str(thumb_abs.resolve().relative_to(job.work_dir.resolve()))
                    except ValueError:
                        thumb_rel = None
            base = f"/api/jobs/{job.id}/files"
            clips.append(
                {
                    "id": key,
                    "name": abs_path.name,
                    "status": info.get("status"),
                    "start": info.get("start"),
                    "end": info.get("end"),
                    "score": info.get("score"),
                    "engine": info.get("engine"),
                    "transcript": info.get("transcript", ""),
                    "size": abs_path.stat().st_size,
                    "video_url": f"{base}/{rel.as_posix()}",
                    "thumbnail_url": f"{base}/{thumb_rel}" if thumb_rel else None,
                }
            )
        return sorted(clips, key=lambda c: (c.get("start") or 0))


MANAGER = JobManager(BASE_DIR)


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
class JobCreate(BaseModel):
    source: str = Field(..., description="Video URL or server-local file path")
    engine: str = "auto"
    max_clips: int = 3
    min_seconds: int = 20
    max_seconds: int = 90
    caption_preset: str = "pop"
    fit_mode: str = "crop"
    burn_captions: bool = True
    dry_run: bool = True
    platforms: list[str] = Field(default_factory=lambda: ["youtube"])
    post_type: str = "draft"


app = FastAPI(title="AutoClip Web", version="0.1.0")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
def health() -> dict[str, Any]:
    config = load_config()
    return {
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "engines": available_engines(),
        "presets": preset_names(),
        "postiz_configured": bool(config.publishing.api_key),
        "default_platforms": config.publishing.platforms,
        "default_preset": config.clipping.caption_preset,
        "default_min_seconds": config.clipping.min_seconds,
        "default_max_seconds": config.clipping.max_seconds,
        "default_max_clips": config.clipping.max_clips,
        "jobs": len(MANAGER.jobs),
    }


@app.get("/api/jobs")
def list_jobs() -> list[dict[str, Any]]:
    return [job.to_dict(include_logs=False) for job in MANAGER.list()]


@app.post("/api/jobs", status_code=201)
def create_job(payload: JobCreate) -> dict[str, Any]:
    source = payload.source.strip()
    if not source:
        raise HTTPException(400, "source is required")
    if payload.engine not in _ENGINES:
        raise HTTPException(400, f"engine must be one of {sorted(_ENGINES)}")
    if payload.fit_mode not in _FITS:
        raise HTTPException(400, f"fit_mode must be one of {sorted(_FITS)}")
    if payload.caption_preset not in preset_names():
        raise HTTPException(400, "unknown caption_preset")
    if not (1 <= payload.min_seconds <= payload.max_seconds <= 600):
        raise HTTPException(400, "require 1 <= min_seconds <= max_seconds <= 600")
    if not (1 <= payload.max_clips <= 20):
        raise HTTPException(400, "max_clips must be between 1 and 20")

    params = payload.model_dump()
    params.pop("source", None)
    job = MANAGER.create(params, source)
    return job.to_dict()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    try:
        return MANAGER.get(job_id).to_dict()
    except KeyError:
        raise HTTPException(404, "job not found")


@app.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str) -> dict[str, Any]:
    try:
        return MANAGER.resume(job_id).to_dict()
    except KeyError:
        raise HTTPException(404, "job not found")


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> None:
    try:
        MANAGER.delete(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")


@app.post("/api/upload", status_code=201)
async def upload(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(400, "no file provided")
    safe = _safe_name(file.filename)
    dest = UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{safe}"
    size = 0
    with dest.open("wb") as fh:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            fh.write(chunk)
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "empty file")
    return {"path": str(dest.resolve()), "name": safe, "size": size}


@app.get("/api/jobs/{job_id}/files/{rel_path:path}")
def job_file(job_id: str, rel_path: str) -> FileResponse:
    try:
        job = MANAGER.get(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")
    root = job.work_dir.resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(str(target))


@app.exception_handler(Exception)
async def unhandled(_request, exc: Exception) -> JSONResponse:  # pragma: no cover
    log.exception("Unhandled web error")
    return JSONResponse({"detail": str(exc)}, status_code=500)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="autoclip-web", description="AutoClip web UI")
    parser.add_argument("--host", default=os.environ.get("AUTOCLIP_WEB_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("AUTOCLIP_WEB_PORT", "8000"))
    )
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes")
    args = parser.parse_args(argv)

    import uvicorn

    if args.reload:
        uvicorn.run("autoclip.webapp:app", host=args.host, port=args.port, reload=True)
    else:
        uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
