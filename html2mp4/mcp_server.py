from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from . import __version__
from .config import Settings
from .database import JobStore
from .security import SSRFBlockedError, validate_public_url

MCP_TOOLS = [
    {
        "name": "render_html_to_mp4",
        "description": (
            "Render an inline HTML5/Canvas/Three.js document or public URL into a deterministic MP4 video "
            "using Html2MP4's virtual-clock Chromium CDP + FFmpeg pipeline."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "html": {"type": "string", "description": "Self-contained HTML content to render."},
                "url": {"type": "string", "description": "Public http(s) URL to render (mutually exclusive with html)."},
                "width": {"type": "integer", "default": 1280, "description": "Video width in pixels (even)."},
                "height": {"type": "integer", "default": 720, "description": "Video height in pixels (even)."},
                "fps": {"type": "integer", "default": 30, "description": "Frames per second (1-60)."},
                "duration_sec": {"type": "number", "default": 5.0, "description": "Duration in seconds."},
                "gpu_required": {"type": "boolean", "default": False, "description": "Route to GPU worker queue."},
                "wait": {"type": "boolean", "default": True, "description": "Wait for render completion before returning."},
            },
        },
    },
    {
        "name": "get_render_job",
        "description": "Get status, progress, and download URL for an Html2MP4 render job by job_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "list_render_jobs",
        "description": "List recent Html2MP4 render jobs.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20}},
        },
    },
]


def _rpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


async def handle_mcp_request(
    payload: dict[str, Any],
    *,
    store: JobStore,
    settings: Settings,
    base_url: str,
) -> dict[str, Any]:
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "initialize":
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "html2mp4-mcp", "version": __version__},
                "capabilities": {"tools": {}},
            },
        )

    if method == "notifications/initialized":
        return _rpc_ok(req_id, {})

    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": MCP_TOOLS})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}

        if name == "list_render_jobs":
            limit = int(args.get("limit", 20))
            jobs = store.list_jobs(limit=limit)
            return _rpc_ok(
                req_id,
                {"content": [{"type": "text", "text": json.dumps(jobs, ensure_ascii=False, indent=2)}]},
            )

        if name == "get_render_job":
            job_id = str(args.get("job_id", ""))
            job = store.get_job(job_id)
            if not job:
                return _rpc_ok(req_id, {"isError": True, "content": [{"type": "text", "text": f"Job not found: {job_id}"}]})
            if job["status"] == "DONE":
                job["download_url"] = f"{base_url.rstrip('/')}/api/v1/renders/{job_id}/download"
            return _rpc_ok(
                req_id,
                {"content": [{"type": "text", "text": json.dumps(job, ensure_ascii=False, indent=2)}]},
            )

        if name == "render_html_to_mp4":
            html = args.get("html")
            url = args.get("url")
            if not html and not url:
                return _rpc_ok(req_id, {"isError": True, "content": [{"type": "text", "text": "Provide either 'html' or 'url'."}]})
            if url:
                try:
                    validate_public_url(str(url))
                except SSRFBlockedError as exc:
                    return _rpc_ok(req_id, {"isError": True, "content": [{"type": "text", "text": str(exc)}]})

            width = max(128, min(settings.max_width, int(args.get("width", 1280))))
            height = max(128, min(settings.max_height, int(args.get("height", 720))))
            fps = max(1, min(settings.max_fps, int(args.get("fps", 30))))
            duration = max(0.5, min(settings.max_duration_sec, float(args.get("duration_sec", 5.0))))
            gpu_required = bool(args.get("gpu_required", False))
            wait = bool(args.get("wait", True))

            html_path_str: str | None = None
            source_type = "url"
            if html:
                source_type = "html"
                tmp_dir = settings.jobs_dir / f"mcp_{int(time.time() * 1000)}"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                p = tmp_dir / "index.html"
                p.write_text(str(html), encoding="utf-8")
                html_path_str = str(p)

            job = store.create_job(
                source_type=source_type,
                html_path=html_path_str,
                source_url=str(url) if url else None,
                width=width,
                height=height,
                fps=fps,
                duration_sec=duration,
                gpu_required=gpu_required,
                meta={"origin": "mcp"},
            )
            job_id = job["id"]

            if wait:
                deadline = time.monotonic() + settings.job_timeout_sec
                while time.monotonic() < deadline:
                    cur = store.get_job(job_id)
                    if cur and cur["status"] in ("DONE", "FAILED"):
                        job = cur
                        break
                    await asyncio.sleep(0.35)

            if job["status"] == "DONE":
                job["download_url"] = f"{base_url.rstrip('/')}/api/v1/renders/{job_id}/download"

            return _rpc_ok(
                req_id,
                {
                    "isError": job["status"] == "FAILED",
                    "content": [{"type": "text", "text": json.dumps(job, ensure_ascii=False, indent=2)}],
                },
            )

        return _rpc_err(req_id, -32601, f"Unknown tool: {name}")

    return _rpc_err(req_id, -32601, f"Method not found: {method}")
