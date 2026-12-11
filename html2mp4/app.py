from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import __version__
from .config import Settings, get_settings
from .database import JobStore
from .mcp_server import handle_mcp_request
from .renderer import probe_audio_duration, render_to_mp4
from .security import SSRFBlockedError, validate_public_url
from .storage import LocalDiskStorage

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class RenderRequest(BaseModel):
    html: str | None = None
    url: str | None = None
    width: int = Field(default=1280, ge=128, le=1920)
    height: int = Field(default=720, ge=128, le=1920)
    fps: int = Field(default=30, ge=1, le=60)
    duration_sec: float = Field(default=5.0, ge=0.5, le=120.0)
    gpu_required: bool = False


class WorkerClaimRequest(BaseModel):
    worker_id: str
    can_gpu: bool = True


class WorkerHeartbeatRequest(BaseModel):
    progress: float = Field(default=0.0, ge=0.0, le=1.0)


class WorkerFailRequest(BaseModel):
    error_message: str


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    store = JobStore(settings.db_path)
    storage = LocalDiskStorage(settings.outputs_dir)
    worker_stop = asyncio.Event()
    worker_task_holder: dict[str, asyncio.Task[None] | None] = {"task": None}

    async def local_worker_loop() -> None:
        worker_id = f"local-{'gpu' if settings.local_worker_gpu else 'cpu'}"
        while not worker_stop.is_set():
            job = store.claim_next_job(
                worker_id,
                can_gpu=settings.local_worker_gpu,
                lease_sec=settings.lease_timeout_sec,
            )
            if not job:
                try:
                    await asyncio.wait_for(worker_stop.wait(), timeout=0.4)
                except asyncio.TimeoutError:
                    continue
                break

            job_id = job["id"]
            tmp_mp4 = Path(tempfile.gettempdir()) / f"html2mp4_{job_id}.mp4"
            try:
                store.update_progress(job_id, 0.02, status="RENDERING", lease_sec=settings.lease_timeout_sec)
                stats = await render_to_mp4(
                    settings=settings,
                    output_mp4=tmp_mp4,
                    width=job["width"],
                    height=job["height"],
                    fps=job["fps"],
                    duration_sec=job["duration_sec"],
                    html_path=Path(job["html_path"]) if job.get("html_path") else None,
                    source_url=job.get("source_url"),
                    audio_path=Path(job["audio_path"]) if job.get("audio_path") else None,
                    use_gpu=settings.local_worker_gpu,
                    on_progress=lambda p: store.update_progress(job_id, p, status="RENDERING", lease_sec=settings.lease_timeout_sec),
                )
                stored_path, size_bytes = storage.save_output(job_id, tmp_mp4)
                store.mark_done(job_id, stored_path, size_bytes)
            except Exception as exc:
                store.mark_failed(job_id, str(exc))
            finally:
                if tmp_mp4.exists():
                    try:
                        tmp_mp4.unlink()
                    except Exception:
                        pass

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if settings.enable_local_worker:
            worker_task_holder["task"] = asyncio.create_task(local_worker_loop())
        try:
            yield
        finally:
            worker_stop.set()
            task = worker_task_holder.get("task")
            if task:
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass

    app = FastAPI(title="Html2MP4", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.store = store
    app.state.storage = storage

    def verify_api_key(authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)) -> None:
        if not settings.api_key:
            return
        token = x_api_key or (authorization[7:] if authorization and authorization.startswith("Bearer ") else "")
        if token != settings.api_key:
            raise HTTPException(status_code=401, detail="Invalid API key")

    def verify_worker(authorization: str | None = Header(default=None)) -> None:
        if not settings.worker_token:
            return
        token = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        if token != settings.worker_token:
            raise HTTPException(status_code=401, detail="Invalid worker token")

    def _base_url(req: Request) -> str:
        return settings.public_base_url or str(req.base_url).rstrip("/")

    def _enrich_job(job: dict[str, Any], req: Request) -> dict[str, Any]:
        out = dict(job)
        if out.get("status") == "DONE":
            out["download_url"] = f"{_base_url(req)}/api/v1/renders/{out['id']}/download"
        return out

    @app.get("/", response_class=HTMLResponse)
    async def playground() -> HTMLResponse:
        index_html = WEB_DIR / "index.html"
        if not index_html.exists():
            return HTMLResponse("<h1>Html2MP4 API Ready</h1>")
        return HTMLResponse(index_html.read_text(encoding="utf-8"))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "chromium": settings.chromium_bin,
            "chromium_exists": Path(settings.chromium_bin).exists(),
            "ffmpeg": settings.ffmpeg_bin,
            "ffmpeg_exists": Path(settings.ffmpeg_bin).exists(),
            "local_worker": settings.enable_local_worker,
        }

    @app.post("/api/v1/renders", dependencies=[Depends(verify_api_key)])
    async def create_render(body: RenderRequest, req: Request) -> dict[str, Any]:
        if not body.html and not body.url:
            raise HTTPException(status_code=400, detail="Provide either 'html' or 'url'")
        if body.duration_sec > settings.max_duration_sec:
            raise HTTPException(status_code=400, detail=f"duration_sec exceeds limit ({settings.max_duration_sec}s)")
        if body.url:
            try:
                validate_public_url(body.url)
            except SSRFBlockedError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        html_path_str: str | None = None
        source_type = "url"
        if body.html:
            source_type = "html"
            job_dir = settings.jobs_dir / uuid.uuid4().hex[:12]
            job_dir.mkdir(parents=True, exist_ok=True)
            hp = job_dir / "index.html"
            hp.write_text(body.html, encoding="utf-8")
            html_path_str = str(hp)

        job = store.create_job(
            source_type=source_type,
            html_path=html_path_str,
            source_url=body.url,
            width=min(body.width, settings.max_width),
            height=min(body.height, settings.max_height),
            fps=min(body.fps, settings.max_fps),
            duration_sec=body.duration_sec,
            gpu_required=body.gpu_required,
        )
        return _enrich_job(job, req)

    @app.post("/api/v1/renders/upload", dependencies=[Depends(verify_api_key)])
    async def create_render_upload(
        req: Request,
        html_file: UploadFile = File(...),
        audio_file: UploadFile | None = File(default=None),
        width: int = Form(default=1280),
        height: int = Form(default=720),
        fps: int = Form(default=30),
        duration_sec: float = Form(default=0.0),
        gpu_required: bool = Form(default=False),
    ) -> dict[str, Any]:
        job_dir = settings.jobs_dir / uuid.uuid4().hex[:12]
        job_dir.mkdir(parents=True, exist_ok=True)

        hp = job_dir / "index.html"
        hp.write_bytes(await html_file.read())

        audio_path_str: str | None = None
        resolved_dur = duration_sec
        if audio_file is not None and audio_file.filename:
            suffix = Path(audio_file.filename).suffix or ".wav"
            ap = job_dir / f"audio{suffix}"
            ap.write_bytes(await audio_file.read())
            audio_path_str = str(ap)
            if resolved_dur <= 0:
                probed = probe_audio_duration(settings.ffmpeg_bin, ap)
                if probed:
                    resolved_dur = probed

        if resolved_dur <= 0:
            resolved_dur = 5.0
        resolved_dur = max(0.5, min(settings.max_duration_sec, resolved_dur))

        job = store.create_job(
            source_type="html",
            html_path=str(hp),
            audio_path=audio_path_str,
            width=max(128, min(settings.max_width, width)),
            height=max(128, min(settings.max_height, height)),
            fps=max(1, min(settings.max_fps, fps)),
            duration_sec=resolved_dur,
            gpu_required=gpu_required,
        )
        return _enrich_job(job, req)

    @app.get("/api/v1/renders", dependencies=[Depends(verify_api_key)])
    async def list_renders(req: Request, limit: int = 30) -> list[dict[str, Any]]:
        return [_enrich_job(j, req) for j in store.list_jobs(limit=limit)]

    @app.get("/api/v1/renders/{job_id}", dependencies=[Depends(verify_api_key)])
    async def get_render(job_id: str, req: Request) -> dict[str, Any]:
        job = store.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return _enrich_job(job, req)

    @app.get("/api/v1/renders/{job_id}/download")
    async def download_render(job_id: str) -> FileResponse:
        job = store.get_job(job_id)
        if not job or job["status"] != "DONE" or not job.get("output_path"):
            raise HTTPException(status_code=404, detail="Rendered MP4 not available")
        local_path = storage.get_local_path(job["output_path"])
        if not local_path:
            raise HTTPException(status_code=404, detail="Output file missing on storage")
        return FileResponse(path=str(local_path), media_type="video/mp4", filename=f"html2mp4-{job_id}.mp4")

    # ---- Pull-based Remote GPU Worker Endpoints (Colab T4 / 8x4090) ----
    @app.post("/api/v1/worker/claim", dependencies=[Depends(verify_worker)])
    async def worker_claim(body: WorkerClaimRequest) -> dict[str, Any]:
        job = store.claim_next_job(body.worker_id, can_gpu=body.can_gpu, lease_sec=settings.lease_timeout_sec)
        if not job:
            return {"job": None}
        payload = dict(job)
        if job.get("html_path") and Path(job["html_path"]).exists():
            payload["html_content"] = Path(job["html_path"]).read_text(encoding="utf-8", errors="replace")
        return {"job": payload}

    @app.post("/api/v1/worker/heartbeat/{job_id}", dependencies=[Depends(verify_worker)])
    async def worker_heartbeat(job_id: str, body: WorkerHeartbeatRequest) -> dict[str, Any]:
        store.update_progress(job_id, body.progress, status="RENDERING", lease_sec=settings.lease_timeout_sec)
        return {"ok": True}

    @app.post("/api/v1/worker/upload/{job_id}", dependencies=[Depends(verify_worker)])
    async def worker_upload(job_id: str, video: UploadFile = File(...)) -> dict[str, Any]:
        tmp = Path(tempfile.gettempdir()) / f"worker_up_{job_id}.mp4"
        with tmp.open("wb") as f:
            shutil.copyfileobj(video.file, f)
        stored_path, size_bytes = storage.save_output(job_id, tmp)
        tmp.unlink(missing_ok=True)
        store.mark_done(job_id, stored_path, size_bytes)
        return {"ok": True, "size_bytes": size_bytes}

    @app.post("/api/v1/worker/fail/{job_id}", dependencies=[Depends(verify_worker)])
    async def worker_fail(job_id: str, body: WorkerFailRequest) -> dict[str, Any]:
        store.mark_failed(job_id, body.error_message)
        return {"ok": True}

    # ---- Streamable HTTP MCP Endpoint ----
    @app.post("/mcp", dependencies=[Depends(verify_api_key)])
    async def mcp_endpoint(req: Request) -> JSONResponse:
        payload = await req.json()
        resp = await handle_mcp_request(payload, store=store, settings=settings, base_url=_base_url(req))
        return JSONResponse(resp)

    return app


app = create_app()
