"""Aplicação FastAPI do MP3 Downloader."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import yt_dlp
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import (
    ALLOWED_BITRATES,
    DB_PATH,
    DEFAULT_BITRATE,
    DOWNLOADS_DIR,
    FILE_TTL_MINUTES,
    IS_CLOUD_MODE,
    MAX_WORKERS,
    STATIC_DIR,
    find_ffmpeg_dir,
    resolve_proxy_url,
    validate_http_url,
)
from app.database import JobRepository
from app.downloader import DownloadManager

SESSION_COOKIE_NAME = "mp3_session_id"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")


class InspectRequest(BaseModel):
    url: str = Field(..., min_length=1)


class CreateDownloadsRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1)
    bitrate: str = Field(default=DEFAULT_BITRATE)
    allow_playlist: bool = Field(default=False)


def create_app(
    *,
    db_path: Path = DB_PATH,
    downloads_dir: Path = DOWNLOADS_DIR,
    static_dir: Path = STATIC_DIR,
    max_workers: int = MAX_WORKERS,
    isolate_sessions: bool | None = None,
    file_ttl_minutes: int | None = None,
) -> FastAPI:
    """Fábrica da aplicação FastAPI (facilita testes isolados)."""
    repo = JobRepository(db_path)
    manager = DownloadManager(repo=repo, downloads_dir=downloads_dir, max_workers=max_workers)
    use_session_isolation = IS_CLOUD_MODE if isolate_sessions is None else isolate_sessions
    ttl_minutes = FILE_TTL_MINUTES if file_ttl_minutes is None else file_ttl_minutes

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        repo.init_db()
        repo.mark_interrupted_jobs_failed()
        manager.set_loop(asyncio.get_running_loop())
        app_instance.state.repo = repo
        app_instance.state.manager = manager

        cleanup_task: asyncio.Task[None] | None = None

        async def _periodic_cleanup() -> None:
            while True:
                await asyncio.sleep(300)
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(manager.cleanup_expired_jobs, ttl_minutes)

        if ttl_minutes > 0:
            cleanup_task = asyncio.create_task(_periodic_cleanup())

        try:
            yield
        finally:
            if cleanup_task is not None:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task
            manager.shutdown()
            manager.set_loop(None)

    app = FastAPI(title="MP3 Downloader", lifespan=lifespan)
    app.state.repo = repo
    app.state.manager = manager

    @app.middleware("http")
    async def session_middleware(request: Request, call_next):
        if not use_session_isolation:
            request.state.session_id = "local"
            return await call_next(request)

        raw_sid = request.cookies.get(SESSION_COOKIE_NAME, "")
        if _SESSION_ID_RE.match(raw_sid):
            sid = raw_sid
            should_set_cookie = False
        else:
            sid = secrets.token_urlsafe(18)
            should_set_cookie = True

        request.state.session_id = sid
        response = await call_next(request)
        if should_set_cookie:
            is_https = (
                request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto") == "https"
            )
            response.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=sid,
                httponly=True,
                samesite="lax",
                secure=is_https,
                max_age=60 * 60 * 24 * 30,
            )
        return response

    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> FileResponse:
        index_path = static_dir / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="Interface não encontrada.")
        return FileResponse(index_path)

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        ffmpeg_path = find_ffmpeg_dir()
        local_mode = os.name == "nt" and not bool(
            os.environ.get("CLOUD_MODE") or os.environ.get("RENDER")
        )
        cookies_configured = bool(
            os.environ.get("YTDLP_COOKIES_B64", "").strip()
            or os.environ.get("YTDLP_COOKIES_FILE", "").strip()
        )
        return {
            "status": "ok",
            "yt_dlp_version": yt_dlp.version.__version__,
            "ffmpeg_available": ffmpeg_path is not None,
            "ffmpeg_path": ffmpeg_path,
            "deno_available": shutil.which("deno") is not None,
            "cookies_configured": cookies_configured,
            "proxy_configured": bool(resolve_proxy_url()),
            "session_isolation": use_session_isolation,
            "file_ttl_minutes": ttl_minutes,
            "downloads_dir": str(manager.downloads_dir),
            "local_mode": local_mode,
        }

    @app.post("/api/open-downloads")
    async def open_downloads_folder() -> dict[str, object]:
        downloads_path = manager.downloads_dir
        downloads_path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(downloads_path))
        except AttributeError as exc:
            raise HTTPException(
                status_code=501,
                detail="Abertura de pasta suportada apenas no Windows.",
            ) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Não foi possível abrir a pasta de downloads: {exc}",
            ) from exc
        return {"opened": True, "path": str(downloads_path)}

    @app.post("/api/inspect")
    async def inspect(payload: InspectRequest) -> dict[str, object]:
        try:
            validate_http_url(payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            return await asyncio.to_thread(manager.inspect_url, payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Não foi possível analisar a página: {exc}",
            ) from exc

    @app.get("/api/downloads")
    async def list_downloads(request: Request) -> list[dict[str, object]]:
        return repo.list_jobs(session_id=request.state.session_id)

    @app.post("/api/downloads", status_code=201)
    async def create_downloads(
        request: Request,
        payload: CreateDownloadsRequest,
    ) -> list[dict[str, object]]:
        if payload.bitrate not in ALLOWED_BITRATES:
            raise HTTPException(
                status_code=422,
                detail=f"Bitrate inválido. Valores aceitos: {', '.join(ALLOWED_BITRATES)}.",
            )
        try:
            for url in payload.urls:
                if url.strip():
                    validate_http_url(url)
            return await asyncio.to_thread(
                manager.enqueue_urls,
                payload.urls,
                payload.bitrate,
                payload.allow_playlist,
                request.state.session_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Não foi possível iniciar o download: {exc}",
            ) from exc

    @app.get("/api/downloads/{job_id}/file")
    async def get_download_file(
        request: Request,
        job_id: str,
        inline: int = Query(default=0),
    ) -> FileResponse:
        job = repo.get_job(job_id, session_id=request.state.session_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Download não encontrado.")
        if job["status"] != "completed" or not job.get("file_path"):
            raise HTTPException(status_code=409, detail="O arquivo MP3 ainda não está pronto.")

        file_path = Path(job["file_path"]).resolve()
        allowed_root = manager.downloads_dir.resolve()
        if not file_path.is_relative_to(allowed_root):
            raise HTTPException(status_code=403, detail="Acesso negado ao caminho do arquivo.")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Arquivo MP3 não encontrado no disco.")

        filename = job.get("download_filename") or file_path.name
        disposition = "inline" if inline == 1 else "attachment"
        return FileResponse(
            path=file_path,
            media_type="audio/mpeg",
            filename=None if inline == 1 else filename,
            content_disposition_type=disposition,
        )

    @app.post("/api/downloads/{job_id}/retry")
    async def retry_download(request: Request, job_id: str) -> dict[str, object]:
        try:
            job = manager.retry_job(job_id, session_id=request.state.session_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if job is None:
            raise HTTPException(status_code=404, detail="Download não encontrado.")
        return job

    @app.delete("/api/downloads/{job_id}")
    async def delete_download(request: Request, job_id: str) -> dict[str, bool]:
        if not manager.delete_job(job_id, session_id=request.state.session_id):
            raise HTTPException(status_code=404, detail="Download não encontrado.")
        return {"deleted": True}

    @app.get("/api/events")
    async def stream_events(request: Request) -> StreamingResponse:
        queue = manager.subscribe(session_id=request.state.session_id)

        async def event_generator() -> AsyncIterator[str]:
            try:
                yield "event: connected\ndata: {}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                        event_name = msg["event"]
                        data_json = json.dumps(msg["data"], ensure_ascii=False)
                        yield f"event: {event_name}\ndata: {data_json}\n\n"
                    except asyncio.TimeoutError:
                        yield ": heartbeat\n\n"
            finally:
                manager.unsubscribe(queue)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()
