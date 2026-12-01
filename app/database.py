"""Persistência SQLite para histórico e fila de downloads."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

JOB_COLUMNS = (
    "id",
    "session_id",
    "url",
    "title",
    "uploader",
    "thumbnail",
    "duration",
    "site",
    "bitrate",
    "status",
    "progress",
    "speed",
    "eta",
    "file_path",
    "download_filename",
    "file_size",
    "error",
    "created_at",
    "updated_at",
)


def utc_now_iso() -> str:
    """Retorna timestamp UTC em formato ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


class JobRepository:
    """Repositório thread-safe para armazenar e consultar jobs de download em SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        """Cria a tabela de jobs e migra colunas se necessário."""
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL DEFAULT 'local',
                    url TEXT NOT NULL,
                    title TEXT,
                    uploader TEXT,
                    thumbnail TEXT,
                    duration INTEGER,
                    site TEXT,
                    bitrate TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress REAL DEFAULT 0,
                    speed TEXT,
                    eta TEXT,
                    file_path TEXT,
                    download_filename TEXT,
                    file_size INTEGER,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "session_id" not in columns:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN session_id TEXT NOT NULL DEFAULT 'local'"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_session_created ON jobs (session_id, created_at DESC)"
            )
            conn.commit()

    def create_job(
        self,
        *,
        job_id: str,
        url: str,
        bitrate: str,
        status: str = "queued",
        session_id: str = "local",
        title: str | None = None,
        uploader: str | None = None,
        thumbnail: str | None = None,
        duration: int | None = None,
        site: str | None = None,
    ) -> dict[str, Any]:
        """Insere um novo job no banco e retorna o registro criado."""
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, session_id, url, title, uploader, thumbnail, duration, site,
                    bitrate, status, progress, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    session_id,
                    url,
                    title,
                    uploader,
                    thumbnail,
                    duration,
                    site,
                    bitrate,
                    status,
                    0.0,
                    now,
                    now,
                ),
            )
            conn.commit()
        return self.get_job(job_id)  # type: ignore[return-value]

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        """Atualiza campos permitidos de um job e retorna o estado atualizado."""
        if not fields:
            return self.get_job(job_id)

        invalid = set(fields) - set(JOB_COLUMNS)
        if invalid:
            raise ValueError(f"Campos inválidos para atualização: {sorted(invalid)}")

        fields["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{col} = ?" for col in fields)
        values = [*fields.values(), job_id]

        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ?",
                values,
            )
            conn.commit()
            if cursor.rowcount == 0:
                return None
        return self.get_job(job_id)

    def get_job(self, job_id: str, session_id: str | None = None) -> dict[str, Any] | None:
        """Busca um job pelo ID (opcionalmente restrito à sessão)."""
        with self._lock, self._connect() as conn:
            if session_id is not None:
                row = conn.execute(
                    "SELECT * FROM jobs WHERE id = ? AND session_id = ?",
                    (job_id, session_id),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row is not None else None

    def list_jobs(
        self,
        limit: int = 100,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lista os jobs ordenados do mais recente para o mais antigo."""
        with self._lock, self._connect() as conn:
            if session_id is not None:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(row) for row in rows]

    def delete_job(self, job_id: str, session_id: str | None = None) -> bool:
        """Remove um job do banco e retorna True se existia."""
        with self._lock, self._connect() as conn:
            if session_id is not None:
                cursor = conn.execute(
                    "DELETE FROM jobs WHERE id = ? AND session_id = ?",
                    (job_id, session_id),
                )
            else:
                cursor = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            conn.commit()
            return cursor.rowcount > 0

    def list_expired_jobs(self, cutoff_iso: str) -> list[dict[str, Any]]:
        """Lista jobs finalizados com atualização anterior ao corte especificado."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status IN ('completed', 'failed', 'cancelled')
                  AND updated_at < ?
                """,
                (cutoff_iso,),
            ).fetchall()
            return [dict(row) for row in rows]

    def mark_interrupted_jobs_failed(self) -> int:
        """Marca jobs que ficaram ativos de uma execução anterior como falhos."""
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    speed = NULL,
                    eta = NULL,
                    error = 'Download interrompido porque o servidor foi reiniciado.',
                    updated_at = ?
                WHERE status IN ('queued', 'downloading', 'converting')
                """,
                (now,),
            )
            conn.commit()
            return cursor.rowcount
