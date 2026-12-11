"""End-to-end verification for Html2MP4: SSRF guard, SQLite queue, MCP JSON-RPC, and real Chromium CDP -> FFmpeg MP4."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from html2mp4.app import create_app
from html2mp4.config import Settings
from html2mp4.security import SSRFBlockedError, validate_public_url


def test_ssrf_guard() -> None:
    blocked = [
        "http://127.0.0.1:8080/secret",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "file:///etc/passwd",
    ]
    for u in blocked:
        try:
            validate_public_url(u)
            raise AssertionError(f"Expected SSRF block for {u}")
        except SSRFBlockedError:
            pass
    print("[PASS] SSRF guard blocked all internal/metadata/file URLs")


def test_full_pipeline() -> Path:
    tmp_data = Path(tempfile.mkdtemp(prefix="html2mp4_e2e_"))
    settings = Settings(
        data_dir=tmp_data,
        enable_local_worker=True,
        local_worker_gpu=False,
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    app = create_app(settings)
    demo_html = (ROOT / "examples" / "demo_orbit_3d.html").read_text(encoding="utf-8")

    with TestClient(app) as client:
        # 1. Health check
        h = client.get("/health")
        assert h.status_code == 200 and h.json()["status"] == "ok", h.text
        print("[PASS] /health:", h.json())

        # 2. MCP initialize & tools/list
        r_init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert r_init.status_code == 200
        assert r_init.json()["result"]["serverInfo"]["name"] == "html2mp4-mcp"

        r_tools = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in r_tools.json()["result"]["tools"]]
        assert "render_html_to_mp4" in tool_names
        print("[PASS] /mcp tools/list:", tool_names)

        # 3. SSRF rejected on REST API
        r_ssrf = client.post("/api/v1/renders", json={"url": "http://169.254.169.254/latest/meta-data/"})
        assert r_ssrf.status_code == 400
        print("[PASS] REST SSRF rejection (HTTP 400)")

        # 4. Real Chromium CDP -> FFmpeg MP4 render via MCP tools/call
        t0 = time.monotonic()
        r_call = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "render_html_to_mp4",
                    "arguments": {
                        "html": demo_html,
                        "width": 640,
                        "height": 360,
                        "fps": 24,
                        "duration_sec": 2.0,
                        "wait": True,
                    },
                },
            },
        )
        assert r_call.status_code == 200, r_call.text
        mcp_res = r_call.json()["result"]
        assert not mcp_res.get("isError"), mcp_res
        job = json.loads(mcp_res["content"][0]["text"])
        assert job["status"] == "DONE", job
        print(f"[PASS] Real Chromium CDP render DONE in {time.monotonic() - t0:.2f}s (job={job['id']}, bytes={job['output_size']})")

        # 5. Download MP4 & probe with ffprobe
        dl = client.get(f"/api/v1/renders/{job['id']}/download")
        assert dl.status_code == 200 and dl.headers["content-type"] == "video/mp4"
        out_mp4 = tmp_data / "verified_e2e.mp4"
        out_mp4.write_bytes(dl.content)

        probe = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration,size",
                "-show_entries", "stream=codec_name,width,height,r_frame_rate",
                "-of", "default=noprint_wrappers=1",
                str(out_mp4),
            ],
            text=True,
        )
        assert "codec_name=h264" in probe and "width=640" in probe and "height=360" in probe, probe
        print("[PASS] ffprobe verified MP4:\n" + probe.strip())
        return out_mp4


if __name__ == "__main__":
    test_ssrf_guard()
    test_full_pipeline()
    print("\nALL HTML2MP4 E2E TESTS PASSED!")
