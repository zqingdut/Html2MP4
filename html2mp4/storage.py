from __future__ import annotations

import shutil
from abc import ABC, abstractmethod
from pathlib import Path


class StorageAdapter(ABC):
    @abstractmethod
    def save_output(self, job_id: str, local_mp4: Path) -> tuple[str, int]:
        """Persist rendered MP4 and return (stored_path_or_key, byte_size)."""

    @abstractmethod
    def get_local_path(self, stored_path: str) -> Path | None:
        """Return local filesystem path if stored on local disk."""


class LocalDiskStorage(StorageAdapter):
    def __init__(self, outputs_dir: Path):
        self.outputs_dir = outputs_dir
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

    def save_output(self, job_id: str, local_mp4: Path) -> tuple[str, int]:
        target = self.outputs_dir / f"{job_id}.mp4"
        if local_mp4.resolve() != target.resolve():
            shutil.copy2(local_mp4, target)
        return str(target), target.stat().st_size

    def get_local_path(self, stored_path: str) -> Path | None:
        p = Path(stored_path)
        return p if p.exists() else None
