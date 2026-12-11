from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS render_jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    source_type TEXT NOT NULL,
    html_path TEXT,
    source_url TEXT,
    audio_path TEXT,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    fps INTEGER NOT NULL,
    duration_sec REAL NOT NULL,
    gpu_required INTEGER NOT NULL DEFAULT 0,
    audio_duck_db REAL NOT NULL DEFAULT -18.0,
    progress REAL NOT NULL DEFAULT 0.0,
    output_path TEXT,
    output_size INTEGER,
    error_message TEXT,
    worker_id TEXT,
    lease_expires_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    completed_at REAL,
    meta_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status_gpu ON render_jobs(status, gpu_required, created_at);
"""


class JobStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    def create_job(
        self,
        *,
        source_type: str,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        gpu_required: bool = False,
        html_path: str | None = None,
        source_url: str | None = None,
        audio_path: str | None = None,
        audio_duck_db: float = -18.0,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:16]
        now = time.time()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO render_jobs (
                    id, status, source_type, html_path, source_url, audio_path,
                    width, height, fps, duration_sec, gpu_required, audio_duck_db,
                    progress, created_at, updated_at, meta_json
                ) VALUES (?, 'QUEUED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?)
                """,
                (
                    job_id,
                    source_type,
                    html_path,
                    source_url,
                    audio_path,
                    width,
                    height,
                    fps,
                    duration_sec,
                    1 if gpu_required else 0,
                    audio_duck_db,
                    now,
                    now,
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
            return self.get_job(job_id)  # type: ignore[return-value]
        finally:
            conn.close()

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row) if row else None
        finally:
            conn.close()

    def list_jobs(self, limit: int = 30) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM render_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def requeue_expired_leases(self) -> int:
        now = time.time()
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                UPDATE render_jobs
                SET status = 'QUEUED', worker_id = NULL, lease_expires_at = NULL, updated_at = ?
                WHERE status IN ('CLAIMED', 'RENDERING') AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
                """,
                (now, now),
            )
            return cur.rowcount
        finally:
            conn.close()

    def claim_next_job(self, worker_id: str, *, can_gpu: bool, lease_sec: int = 180) -> dict[str, Any] | None:
        self.requeue_expired_leases()
        now = time.time()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if can_gpu:
                row = conn.execute(
                    "SELECT * FROM render_jobs WHERE status = 'QUEUED' ORDER BY gpu_required DESC, created_at ASC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM render_jobs WHERE status = 'QUEUED' AND gpu_required = 0 ORDER BY created_at ASC LIMIT 1"
                ).fetchone()
            if not row:
                conn.execute("COMMIT")
                return None
            job_id = row["id"]
            conn.execute(
                """
                UPDATE render_jobs
                SET status = 'CLAIMED', worker_id = ?, lease_expires_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (worker_id, now + lease_sec, now, job_id),
            )
            conn.execute("COMMIT")
            return self.get_job(job_id)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def update_progress(self, job_id: str, progress: float, *, status: str = "RENDERING", lease_sec: int = 180) -> None:
        now = time.time()
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE render_jobs
                SET status = ?, progress = ?, lease_expires_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, max(0.0, min(1.0, progress)), now + lease_sec, now, job_id),
            )
        finally:
            conn.close()

    def mark_done(self, job_id: str, output_path: str, output_size: int) -> None:
        now = time.time()
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE render_jobs
                SET status = 'DONE', progress = 1.0, output_path = ?, output_size = ?,
                    lease_expires_at = NULL, updated_at = ?, completed_at = ?
                WHERE id = ?
                """,
                (output_path, output_size, now, now, job_id),
            )
        finally:
            conn.close()

    def mark_failed(self, job_id: str, error_message: str) -> None:
        now = time.time()
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE render_jobs
                SET status = 'FAILED', error_message = ?, lease_expires_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (error_message[:1500], now, job_id),
            )
        finally:
            conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["gpu_required"] = bool(d["gpu_required"])
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except json.JSONDecodeError:
            d["meta"] = {}
        return d
