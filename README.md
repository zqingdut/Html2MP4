# Html2MP4

Deterministic **HTML5 / Canvas / SVG / Three.js → MP4** rendering server, MCP tool, and pull-based GPU worker built for single-node **Oracle VPS** deployment (both `arm64` and `amd64`) with seamless scale-out to **Google Colab T4** or **8× RTX 4090** GPU workers.

## Why Native Chromium CDP + Virtual Clock?
- **Zero dropped frames**: Freezes `performance.now()`, `Date.now()`, `requestAnimationFrame`, and timers, stepping frame-by-frame (`1000 / fps`).
- **Two rendering modes**: Works automatically on standard `requestAnimationFrame` pages AND supports explicit `window.__HTML2MP4_SEEK__(timeSec)` hooks (HyperFrames-compatible).
- **Zero-disk streaming**: Streams Chromium CDP screenshots directly into `ffmpeg -f image2pipe` (`libx264`, `yuv420p`, `+faststart`) with optional voiceover/BGM audio muxing.
- **Built-in MCP (`/mcp`) + Web Studio (`/`) + REST API (`/api/v1/renders`)**.
- **Hardened for Oracle VPS**: Multi-arch Docker image with `tini`, `chromium`, `ffmpeg`, `fonts-noto-cjk`, SSRF IP/DNS blocking, and SQLite WAL persistence.

## Quick Start on Oracle VPS (Docker)

```bash
git clone https://github.com/zqingdut/Html2MP4.git
cd Html2MP4
cp .env.example .env
docker compose up -d --build
```

Open `http://<your-vps-ip>:8080/` for the Web Studio, or check `http://<your-vps-ip>:8080/health`.

## REST API Example

```bash
curl -X POST http://127.0.0.1:8080/api/v1/renders \
  -H "Content-Type: application/json" \
  -d '{
    "html": "<!doctype html><html><body style=\"background:#0b0c0f;color:#fff\"><h1>Hello</h1></body></html>",
    "width": 1280,
    "height": 720,
    "fps": 30,
    "duration_sec": 3.0
  }'
```

## MCP Endpoint (`POST /mcp`)

Exposes three JSON-RPC 2.0 MCP tools:
- `render_html_to_mp4`
- `get_render_job`
- `list_render_jobs`

## Connect a Remote GPU Worker (Colab T4 / 8×4090)

```bash
pip install -r requirements.txt
python3 worker/gpu_worker.py \
  --server https://your-oracle-vps \
  --token "$HTML2MP4_WORKER_TOKEN" \
  --gpu
```

## Run End-to-End Tests Locally

```bash
PYTHONPATH=. python3 tests/test_e2e.py
```
