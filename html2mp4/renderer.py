from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from urllib.request import urlopen

import websockets

from .config import Settings
from .security import validate_public_url

VIRTUAL_CLOCK_JS = (Path(__file__).parent / "virtual_clock.js").read_text(encoding="utf-8")


class RenderError(RuntimeError):
    """Raised when Chromium CDP or FFmpeg fails during rendering."""


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def probe_audio_duration(ffmpeg_bin: str, audio_path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe") or str(Path(ffmpeg_bin).with_name("ffprobe"))
    try:
        out = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        ).strip()
        val = float(out)
        return val if val > 0 else None
    except Exception:
        return None


class CDPClient:
    """Minimal, zero-overhead async Chrome DevTools Protocol client over WebSocket."""

    def __init__(self, ws: Any):
        self.ws = ws
        self._seq = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RenderError(f"CDP error: {msg['error']}"))
                        else:
                            fut.set_result(msg.get("result", {}))
                else:
                    await self._events.put(msg)
        except Exception as exc:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(exc)
            self._pending.clear()

    async def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        self._seq += 1
        req_id = self._seq
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        payload = {"id": req_id, "method": method, "params": params or {}}
        await self.ws.send(json.dumps(payload))
        return await asyncio.wait_for(fut, timeout=timeout)

    async def wait_event(self, method: str, timeout: float = 20.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise asyncio.TimeoutError(f"Timed out waiting for CDP event {method}")
            evt = await asyncio.wait_for(self._events.get(), timeout=rem)
            if evt.get("method") == method:
                return evt.get("params", {})

    async def close(self) -> None:
        self._reader_task.cancel()
        try:
            await self._reader_task
        except BaseException:
            pass


async def _wait_for_cdp_ws_url(port: int, timeout: float = 15.0) -> str:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/json"
    last_err = ""
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=1.5) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            for t in targets:
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return str(t["webSocketDebuggerUrl"])
        except Exception as exc:
            last_err = str(exc)
        await asyncio.sleep(0.15)
    raise RenderError(f"Chromium CDP did not start on port {port}: {last_err}")


async def render_to_mp4(
    *,
    settings: Settings,
    output_mp4: Path,
    width: int,
    height: int,
    fps: int,
    duration_sec: float,
    html_path: Path | None = None,
    source_url: str | None = None,
    audio_path: Path | None = None,
    use_gpu: bool = False,
    on_progress: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Deterministically render an HTML file or public URL into an H.264 MP4 via Chromium CDP + FFmpeg."""
    if not html_path and not source_url:
        raise RenderError("Either html_path or source_url must be provided")
    if source_url:
        validate_public_url(source_url)
        target_url = source_url
    else:
        assert html_path is not None
        target_url = html_path.resolve().as_uri()

    # Ensure even dimensions for H.264 yuv420p
    width = width if width % 2 == 0 else width + 1
    height = height if height % 2 == 0 else height + 1
    total_frames = max(1, int(round(duration_sec * fps)))

    port = _find_free_port()
    user_data_dir = Path(tempfile.mkdtemp(prefix="html2mp4_chrome_"))

    chrome_args = [
        settings.chromium_bin,
        "--headless=new",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        f"--window-size={width},{height}",
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--hide-scrollbars",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--autoplay-policy=no-user-gesture-required",
        "--force-device-scale-factor=1",
    ]
    if use_gpu:
        chrome_args.extend(["--use-gl=egl", "--enable-webgl", "--ignore-gpu-blocklist"])
    else:
        chrome_args.extend(["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    chrome_args.append("about:blank")

    chrome_proc = subprocess.Popen(
        chrome_args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    ffmpeg_cmd = [
        settings.ffmpeg_bin,
        "-y",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-r",
        str(fps),
        "-i",
        "-",
    ]
    if audio_path and audio_path.exists():
        ffmpeg_cmd.extend(["-i", str(audio_path)])

    ffmpeg_cmd.extend([
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
    ])
    if audio_path and audio_path.exists():
        ffmpeg_cmd.extend(["-c:a", "aac", "-b:a", "192k", "-shortest"])
    else:
        ffmpeg_cmd.extend(["-an"])
    ffmpeg_cmd.append(str(output_mp4))

    ffmpeg_proc: subprocess.Popen[bytes] | None = None
    cdp: CDPClient | None = None
    t0 = time.monotonic()

    try:
        ws_url = await _wait_for_cdp_ws_url(port, timeout=18.0)
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            await cdp.send(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": width,
                    "height": height,
                    "deviceScaleFactor": 1,
                    "mobile": False,
                },
            )
            await cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": VIRTUAL_CLOCK_JS})

            await cdp.send("Page.navigate", {"url": target_url})
            try:
                await cdp.wait_event("Page.loadEventFired", timeout=25.0)
            except asyncio.TimeoutError:
                pass

            # Wait briefly for fonts and images to settle
            await cdp.send(
                "Runtime.evaluate",
                {
                    "expression": (
                        "Promise.race(["
                        "  (document.fonts ? document.fonts.ready : Promise.resolve()),"
                        "  new Promise(r => setTimeout(r, 1500))"
                        "]).then(() => true)"
                    ),
                    "awaitPromise": True,
                },
                timeout=8.0,
            )

            ffmpeg_proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            assert ffmpeg_proc.stdin is not None

            for frame_idx in range(total_frames):
                if time.monotonic() - t0 > settings.job_timeout_sec:
                    raise RenderError(f"Job exceeded hard timeout ({settings.job_timeout_sec}s)")

                time_ms = (frame_idx * 1000.0) / fps
                await cdp.send(
                    "Runtime.evaluate",
                    {"expression": f"window.__HTML2MP4_STEP__({time_ms:.4f})"},
                    timeout=settings.frame_timeout_sec,
                )
                shot = await cdp.send(
                    "Page.captureScreenshot",
                    {"format": "jpeg", "quality": 92, "fromSurface": True},
                    timeout=settings.frame_timeout_sec,
                )
                jpg_bytes = base64.b64decode(shot["data"])
                ffmpeg_proc.stdin.write(jpg_bytes)

                if on_progress and (frame_idx % max(1, fps // 3) == 0 or frame_idx == total_frames - 1):
                    on_progress((frame_idx + 1) / total_frames)

            ffmpeg_proc.stdin.close()
            assert ffmpeg_proc.stderr is not None
            ff_err = await asyncio.to_thread(ffmpeg_proc.stderr.read)
            await asyncio.to_thread(ffmpeg_proc.wait)
            if ffmpeg_proc.returncode != 0:
                raise RenderError(f"FFmpeg failed ({ffmpeg_proc.returncode}): {ff_err.decode(errors='ignore')[-500:]}")

        elapsed = round(time.monotonic() - t0, 2)
        return {
            "frames": total_frames,
            "width": width,
            "height": height,
            "fps": fps,
            "duration_sec": round(total_frames / fps, 3),
            "render_time_sec": elapsed,
            "size_bytes": output_mp4.stat().st_size,
        }
    finally:
        if cdp is not None:
            await cdp.close()
        if ffmpeg_proc is not None and ffmpeg_proc.poll() is None:
            try:
                ffmpeg_proc.kill()
            except Exception:
                pass
        if chrome_proc.poll() is None:
            try:
                chrome_proc.terminate()
                chrome_proc.wait(timeout=3)
            except Exception:
                try:
                    chrome_proc.kill()
                except Exception:
                    pass
        shutil.rmtree(user_data_dir, ignore_errors=True)
