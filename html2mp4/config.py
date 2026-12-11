from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


def _detect_chromium() -> str:
    env_bin = os.getenv("HTML2MP4_CHROMIUM_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    return "/usr/bin/chromium"


def _detect_ffmpeg() -> str:
    env_bin = os.getenv("HTML2MP4_FFMPEG_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    return shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


@dataclass(frozen=True)
class Settings:
    host: str = os.getenv("HTML2MP4_HOST", "0.0.0.0")
    port: int = int(os.getenv("HTML2MP4_PORT", "8080"))
    api_key: str = os.getenv("HTML2MP4_API_KEY", "")
    worker_token: str = os.getenv("HTML2MP4_WORKER_TOKEN", "")
    data_dir: Path = Path(os.getenv("HTML2MP4_DATA_DIR", "./data")).resolve()
    chromium_bin: str = _detect_chromium()
    ffmpeg_bin: str = _detect_ffmpeg()
    enable_local_worker: bool = os.getenv("HTML2MP4_LOCAL_WORKER", "1") == "1"
    local_worker_gpu: bool = os.getenv("HTML2MP4_LOCAL_GPU", "0") == "1"
    max_duration_sec: float = float(os.getenv("HTML2MP4_MAX_DURATION_SEC", "120"))
    max_width: int = int(os.getenv("HTML2MP4_MAX_WIDTH", "1920"))
    max_height: int = int(os.getenv("HTML2MP4_MAX_HEIGHT", "1920"))
    max_fps: int = int(os.getenv("HTML2MP4_MAX_FPS", "60"))
    frame_timeout_sec: float = float(os.getenv("HTML2MP4_FRAME_TIMEOUT_SEC", "8.0"))
    job_timeout_sec: float = float(os.getenv("HTML2MP4_JOB_TIMEOUT_SEC", "300.0"))
    lease_timeout_sec: int = int(os.getenv("HTML2MP4_LEASE_TIMEOUT_SEC", "180"))
    public_base_url: str = os.getenv("HTML2MP4_PUBLIC_BASE_URL", "")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "html2mp4.db"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"


def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    s.outputs_dir.mkdir(parents=True, exist_ok=True)
    return s
