"""Pull-based GPU Worker for Google Colab T4 or 8x RTX 4090 Linux servers.

Usage:
    python3 worker/gpu_worker.py --server https://your-oracle-vps --token YOUR_WORKER_TOKEN --gpu
"""
from __future__ import annotations

import argparse
import asyncio
import socket
import tempfile
from pathlib import Path

import httpx

from html2mp4.config import get_settings
from html2mp4.renderer import render_to_mp4


async def run_worker(server: str, token: str, worker_id: str, use_gpu: bool, poll_sec: float) -> None:
    settings = get_settings()
    base = server.rstrip("/")
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    print(f"[Html2MP4 Worker] Starting {worker_id} (gpu={use_gpu}) -> {base}")
    async with httpx.AsyncClient(timeout=120.0, headers=headers) as client:
        while True:
            try:
                resp = await client.post(
                    f"{base}/api/v1/worker/claim",
                    json={"worker_id": worker_id, "can_gpu": use_gpu},
                )
                resp.raise_for_status()
                job = resp.json().get("job")
            except Exception as exc:
                print(f"[Worker] Poll error: {exc}")
                await asyncio.sleep(poll_sec)
                continue

            if not job:
                await asyncio.sleep(poll_sec)
                continue

            job_id = job["id"]
            print(f"[Worker] Claimed job {job_id} ({job['width']}x{job['height']} @ {job['fps']}fps, {job['duration_sec']}s)")
            work_dir = Path(tempfile.mkdtemp(prefix=f"h2m_worker_{job_id}_"))
            tmp_mp4 = work_dir / f"{job_id}.mp4"
            html_path: Path | None = None

            try:
                if job.get("html_content"):
                    html_path = work_dir / "index.html"
                    html_path.write_text(job["html_content"], encoding="utf-8")

                loop = asyncio.get_running_loop()

                def on_prog(p: float) -> None:
                    loop.create_task(
                        client.post(f"{base}/api/v1/worker/heartbeat/{job_id}", json={"progress": p})
                    )

                stats = await render_to_mp4(
                    settings=settings,
                    output_mp4=tmp_mp4,
                    width=job["width"],
                    height=job["height"],
                    fps=job["fps"],
                    duration_sec=job["duration_sec"],
                    html_path=html_path,
                    source_url=job.get("source_url"),
                    use_gpu=use_gpu,
                    on_progress=on_prog,
                )

                with tmp_mp4.open("rb") as f:
                    up = await client.post(
                        f"{base}/api/v1/worker/upload/{job_id}",
                        files={"video": (f"{job_id}.mp4", f, "video/mp4")},
                    )
                    up.raise_for_status()
                print(f"[Worker] Completed {job_id}: {stats}")
            except Exception as exc:
                print(f"[Worker] Failed {job_id}: {exc}")
                try:
                    await client.post(f"{base}/api/v1/worker/fail/{job_id}", json={"error_message": str(exc)})
                except Exception:
                    pass
            finally:
                for p in work_dir.glob("*"):
                    p.unlink(missing_ok=True)
                work_dir.rmdir()


def main() -> None:
    parser = argparse.ArgumentParser(description="Html2MP4 Pull-based GPU Worker")
    parser.add_argument("--server", required=True, help="Control plane URL, e.g. https://html2mp4.example.com")
    parser.add_argument("--token", default="", help="HTML2MP4_WORKER_TOKEN")
    parser.add_argument("--worker-id", default=f"gpu-{socket.gethostname()}")
    parser.add_argument("--gpu", action="store_true", help="Enable EGL GPU hardware acceleration")
    parser.add_argument("--poll-sec", type=float, default=2.0)
    args = parser.parse_args()
    asyncio.run(run_worker(args.server, args.token, args.worker_id, args.gpu, args.poll_sec))


if __name__ == "__main__":
    main()
