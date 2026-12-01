"""Gerenciador de fila de downloads e conversão para MP3 via yt-dlp + FFmpeg."""

from __future__ import annotations

import asyncio
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yt_dlp

from app.config import (
    ALLOWED_BITRATES,
    IS_CLOUD_MODE,
    MAX_PLAYLIST_ITEMS,
    MAX_WORKERS,
    find_ffmpeg_dir,
    resolve_cookies_file,
    resolve_proxy_url,
    validate_http_url,
)
from app.database import JobRepository


class DownloadCancelledError(Exception):
    """Exceção lançada quando um download em execução é cancelado pelo usuário."""


def _format_speed(speed_bytes: float | int | None) -> str | None:
    if not speed_bytes or speed_bytes <= 0:
        return None
    units = ("B/s", "KB/s", "MB/s", "GB/s")
    value = float(speed_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B/s" else f"{int(value)} {unit}"
        value /= 1024.0
    return None


def _format_eta(seconds: float | int | None) -> str | None:
    if seconds is None or seconds < 0:
        return None
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _sanitize_download_filename(title: str | None, fallback_name: str) -> str:
    base = (title or "").strip()
    if not base:
        return fallback_name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")
    if not cleaned:
        return fallback_name
    if len(cleaned) > 140:
        cleaned = cleaned[:140].rstrip(" .")
    if not cleaned.lower().endswith(".mp3"):
        cleaned = f"{cleaned}.mp3"
    return cleaned


def _extract_thumbnail(info: dict[str, Any]) -> str | None:
    thumb = info.get("thumbnail")
    if isinstance(thumb, str) and thumb:
        return thumb
    thumbnails = info.get("thumbnails")
    if isinstance(thumbnails, list) and thumbnails:
        for item in reversed(thumbnails):
            if isinstance(item, dict) and item.get("url"):
                return str(item["url"])
    return None


def _is_youtube_player_or_bot_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "failed to extract any player response",
            "sign in to confirm",
            "confirm you're not a bot",
            "confirm you’re not a bot",
        )
    )


def _clean_error_message(exc: Exception) -> str:
    msg = str(exc).strip()
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg)
    if msg.startswith("ERROR:"):
        msg = msg[len("ERROR:") :].strip()
    if _is_youtube_player_or_bot_error(exc):
        return (
            f"{msg} (O YouTube bloqueou a requisição vinda deste servidor; "
            "configure YTDLP_COOKIES_B64 nas variáveis de ambiente do servidor ou use o app desktop local.)"
        )
    return msg or "Falha inesperada ao processar o download."


def _common_ydl_opts(use_youtube_fallback: bool = False) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "geo_bypass": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    proxy_url = resolve_proxy_url()
    if proxy_url:
        opts["proxy"] = proxy_url
    cookies_path = resolve_cookies_file()
    if cookies_path:
        opts["cookiefile"] = cookies_path
    if use_youtube_fallback:
        opts["extractor_args"] = {
            "youtube": {
                # Retry with clients supported by current yt-dlp releases. Keep
                # tv_samsung first because recent releases use it by default.
                "player_client": ["tv_samsung", "web_embedded", "mweb"],
            }
        }
    return opts


class DownloadManager:
    """Coordena inspeção de URLs, fila de downloads e eventos em tempo real (SSE)."""

    def __init__(
        self,
        repo: JobRepository,
        downloads_dir: Path,
        max_workers: int = MAX_WORKERS,
    ) -> None:
        self.repo = repo
        self.downloads_dir = Path(downloads_dir).resolve()
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="mp3-worker",
        )
        self._lock = threading.RLock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._subscribers: dict[asyncio.Queue[dict[str, Any]], str | None] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        """Define o event loop ativo para publicação thread-safe de eventos SSE."""
        with self._lock:
            self._loop = loop

    def subscribe(self, session_id: str | None = None) -> asyncio.Queue[dict[str, Any]]:
        """Registra um assinante SSE e retorna sua fila de eventos."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers[queue] = session_id
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove um assinante SSE."""
        with self._lock:
            self._subscribers.pop(queue, None)

    def _publish(
        self,
        event_type: str,
        payload: dict[str, Any],
        session_id: str | None = None,
    ) -> None:
        with self._lock:
            loop = self._loop
            subscribers = list(self._subscribers.items())

        if loop is None or loop.is_closed() or not subscribers:
            return

        target_session = session_id if session_id is not None else payload.get("session_id")
        message = {"event": event_type, "data": payload}

        def _dispatch() -> None:
            for queue, sub_session in subscribers:
                if sub_session is not None and target_session is not None and sub_session != target_session:
                    continue
                try:
                    queue.put_nowait(message)
                except asyncio.QueueFull:
                    pass

        try:
            loop.call_soon_threadsafe(_dispatch)
        except RuntimeError:
            pass

    def _update_and_publish(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        updated = self.repo.update_job(job_id, **fields)
        if updated is not None:
            self._publish("job_updated", updated, session_id=updated.get("session_id"))
        return updated

    def inspect_url(self, url: str) -> dict[str, Any]:
        """Extrai metadados de uma URL ou playlist sem baixar o arquivo."""
        valid_url = validate_http_url(url)
        base_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
        }

        try:
            with yt_dlp.YoutubeDL({**base_opts, **_common_ydl_opts(False)}) as ydl:
                info = ydl.extract_info(valid_url, download=False)
        except yt_dlp.utils.DownloadError as exc:
            if not _is_youtube_player_or_bot_error(exc):
                raise
            with yt_dlp.YoutubeDL({**base_opts, **_common_ydl_opts(True)}) as ydl:
                info = ydl.extract_info(valid_url, download=False)

        if not isinstance(info, dict):
            raise ValueError("Não foi possível obter informações dessa página.")

        raw_entries = info.get("entries")
        is_playlist = raw_entries is not None or info.get("_type") == "playlist"
        entries_summary: list[dict[str, Any]] = []
        total_entries = 0

        if raw_entries is not None:
            for idx, entry in enumerate(raw_entries):
                if not isinstance(entry, dict):
                    continue
                total_entries += 1
                if idx < MAX_PLAYLIST_ITEMS:
                    entry_url = entry.get("webpage_url") or entry.get("url") or valid_url
                    if isinstance(entry_url, str) and not entry_url.startswith(("http://", "https://")):
                        entry_url = valid_url
                    entries_summary.append(
                        {
                            "title": entry.get("title") or f"Faixa {idx + 1}",
                            "url": entry_url,
                            "duration": entry.get("duration"),
                            "uploader": entry.get("uploader") or entry.get("channel"),
                        }
                    )

        return {
            "url": valid_url,
            "title": info.get("title") or valid_url,
            "uploader": info.get("uploader") or info.get("channel") or info.get("playlist_uploader"),
            "thumbnail": _extract_thumbnail(info),
            "duration": info.get("duration"),
            "site": info.get("extractor_key") or info.get("extractor"),
            "is_playlist": is_playlist,
            "entry_count": total_entries if is_playlist else 1,
            "entries": entries_summary,
            "max_playlist_items": MAX_PLAYLIST_ITEMS,
        }

    def enqueue_urls(
        self,
        urls: list[str],
        bitrate: str = "192",
        allow_playlist: bool = False,
        session_id: str = "local",
    ) -> list[dict[str, Any]]:
        """Valida e enfileira uma ou mais URLs para extração em MP3."""
        if bitrate not in ALLOWED_BITRATES:
            raise ValueError(f"Bitrate inválido. Use um de: {', '.join(ALLOWED_BITRATES)}.")

        cleaned_urls = [validate_http_url(u) for u in urls if u and u.strip()]
        if not cleaned_urls:
            raise ValueError("Informe pelo menos uma URL válida.")

        items_to_queue: list[dict[str, Any]] = []
        for url in cleaned_urls:
            if allow_playlist:
                info = self.inspect_url(url)
                if info["is_playlist"] and info["entries"]:
                    for entry in info["entries"][:MAX_PLAYLIST_ITEMS]:
                        items_to_queue.append(
                            {
                                "url": entry["url"],
                                "title": entry.get("title"),
                                "uploader": entry.get("uploader") or info.get("uploader"),
                                "thumbnail": info.get("thumbnail"),
                                "duration": entry.get("duration"),
                                "site": info.get("site"),
                            }
                        )
                    continue
                items_to_queue.append(
                    {
                        "url": url,
                        "title": info.get("title"),
                        "uploader": info.get("uploader"),
                        "thumbnail": info.get("thumbnail"),
                        "duration": info.get("duration"),
                        "site": info.get("site"),
                    }
                )
            else:
                items_to_queue.append({"url": url})

        created_jobs: list[dict[str, Any]] = []
        for item in items_to_queue:
            job_id = uuid.uuid4().hex[:12]
            job = self.repo.create_job(
                job_id=job_id,
                url=item["url"],
                bitrate=bitrate,
                status="queued",
                session_id=session_id,
                title=item.get("title"),
                uploader=item.get("uploader"),
                thumbnail=item.get("thumbnail"),
                duration=item.get("duration"),
                site=item.get("site"),
            )
            with self._lock:
                self._cancel_events[job_id] = threading.Event()
            self._publish("job_updated", job, session_id=session_id)
            self._executor.submit(self._run_job, job_id)
            created_jobs.append(job)

        return created_jobs

    def retry_job(self, job_id: str, session_id: str | None = None) -> dict[str, Any] | None:
        """Reenfileira um job que falhou ou foi cancelado."""
        job = self.repo.get_job(job_id, session_id=session_id)
        if job is None:
            return None
        if job["status"] in {"queued", "downloading", "converting"}:
            raise ValueError("Este download já está em andamento.")

        job_dir = self.downloads_dir / job_id
        shutil.rmtree(job_dir, ignore_errors=True)

        with self._lock:
            self._cancel_events[job_id] = threading.Event()

        updated = self._update_and_publish(
            job_id,
            status="queued",
            progress=0.0,
            speed=None,
            eta=None,
            file_path=None,
            download_filename=None,
            file_size=None,
            error=None,
        )
        if updated is not None:
            self._executor.submit(self._run_job, job_id)
        return updated

    def delete_job(self, job_id: str, session_id: str | None = None) -> bool:
        """Cancela (se ativo) e remove o job do histórico e do disco."""
        job = self.repo.get_job(job_id, session_id=session_id)
        if job is None:
            return False

        with self._lock:
            cancel_event = self._cancel_events.get(job_id)
            if cancel_event is not None:
                cancel_event.set()

        job_dir = self.downloads_dir / job_id
        shutil.rmtree(job_dir, ignore_errors=True)

        deleted = self.repo.delete_job(job_id, session_id=session_id)
        with self._lock:
            self._cancel_events.pop(job_id, None)

        if deleted:
            self._publish("job_deleted", {"id": job_id}, session_id=job.get("session_id"))
        return deleted

    def cleanup_expired_jobs(self, ttl_minutes: int) -> int:
        """Remove downloads finalizados mais antigos que ttl_minutes."""
        if ttl_minutes <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=ttl_minutes)).isoformat()
        expired = self.repo.list_expired_jobs(cutoff)
        removed = 0
        for job in expired:
            job_id = job["id"]
            shutil.rmtree(self.downloads_dir / job_id, ignore_errors=True)
            if self.repo.delete_job(job_id):
                self._publish("job_deleted", {"id": job_id}, session_id=job.get("session_id"))
                removed += 1
        return removed

    def shutdown(self) -> None:
        """Sinaliza cancelamento para downloads ativos e encerra o executor."""
        with self._lock:
            for event in self._cancel_events.values():
                event.set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            cancel_event = self._cancel_events.get(job_id)
            if cancel_event is None:
                cancel_event = threading.Event()
                self._cancel_events[job_id] = cancel_event

        job = self.repo.get_job(job_id)
        if job is None or cancel_event.is_set():
            return

        ffmpeg_dir = find_ffmpeg_dir()
        if not ffmpeg_dir:
            self._update_and_publish(
                job_id,
                status="failed",
                speed=None,
                eta=None,
                error="FFmpeg não encontrado. Instale o FFmpeg (ex: Gyan.FFmpeg.Essentials) e reinicie o servidor.",
            )
            return

        job_dir = self.downloads_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        last_emit = 0.0
        metadata: dict[str, Any] = {}
        metadata_saved = False

        def save_metadata_from_info(info_dict: dict[str, Any] | None) -> None:
            nonlocal metadata, metadata_saved
            if metadata_saved or not isinstance(info_dict, dict):
                return
            metadata = {
                "title": info_dict.get("title") or job.get("title"),
                "uploader": info_dict.get("uploader") or info_dict.get("channel") or job.get("uploader"),
                "thumbnail": _extract_thumbnail(info_dict) or job.get("thumbnail"),
                "duration": info_dict.get("duration") or job.get("duration"),
                "site": info_dict.get("extractor_key") or info_dict.get("extractor") or job.get("site"),
            }
            metadata_saved = True
            self._update_and_publish(job_id, **metadata)

        def progress_hook(data: dict[str, Any]) -> None:
            nonlocal last_emit
            if cancel_event.is_set():
                raise DownloadCancelledError("Download cancelado pelo usuário.")

            save_metadata_from_info(data.get("info_dict"))

            status = data.get("status")
            now = time.monotonic()

            if status == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                downloaded = data.get("downloaded_bytes") or 0
                progress = min(98.0, (downloaded / total) * 98.0) if total > 0 else 0.0
                if now - last_emit >= 0.25:
                    last_emit = now
                    self._update_and_publish(
                        job_id,
                        status="downloading",
                        progress=round(progress, 1),
                        speed=_format_speed(data.get("speed")),
                        eta=_format_eta(data.get("eta")),
                    )
            elif status == "finished":
                self._update_and_publish(
                    job_id,
                    status="converting",
                    progress=99.0,
                    speed=None,
                    eta=None,
                )

        def postprocessor_hook(data: dict[str, Any]) -> None:
            if cancel_event.is_set():
                raise DownloadCancelledError("Download cancelado pelo usuário.")
            if data.get("status") == "started" and data.get("postprocessor") == "FFmpegExtractAudio":
                self._update_and_publish(
                    job_id,
                    status="converting",
                    progress=99.0,
                    speed=None,
                    eta=None,
                )

        def build_ydl_opts(use_youtube_fallback: bool) -> dict[str, Any]:
            opts: dict[str, Any] = {
                "format": "bestaudio/best",
                "noplaylist": True,
                "outtmpl": str(job_dir / "%(title).120B.%(ext)s"),
                "restrictfilenames": False,
                "windowsfilenames": True,
                "ffmpeg_location": ffmpeg_dir,
                "quiet": True,
                "no_warnings": True,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": job["bitrate"],
                    },
                    {
                        "key": "FFmpegMetadata",
                        "add_metadata": True,
                    },
                ],
                "progress_hooks": [progress_hook],
                "postprocessor_hooks": [postprocessor_hook],
                **_common_ydl_opts(use_youtube_fallback),
            }
            if IS_CLOUD_MODE:
                opts["postprocessor_args"] = {"ffmpeg": ["-threads", "1"]}
            return opts

        self._update_and_publish(job_id, status="downloading", progress=0.0, error=None)

        try:
            try:
                with yt_dlp.YoutubeDL(build_ydl_opts(False)) as ydl:
                    info = ydl.extract_info(job["url"], download=True)
                    save_metadata_from_info(info)
            except yt_dlp.utils.DownloadError as exc:
                if cancel_event.is_set() or not _is_youtube_player_or_bot_error(exc):
                    raise
                shutil.rmtree(job_dir, ignore_errors=True)
                job_dir.mkdir(parents=True, exist_ok=True)
                with yt_dlp.YoutubeDL(build_ydl_opts(True)) as ydl:
                    info = ydl.extract_info(job["url"], download=True)
                    save_metadata_from_info(info)

            if cancel_event.is_set():
                raise DownloadCancelledError("Download cancelado pelo usuário.")

            mp3_files = sorted(job_dir.glob("*.mp3"))
            if not mp3_files:
                raise RuntimeError("O arquivo MP3 final não foi gerado após a conversão.")

            mp3_path = mp3_files[0].resolve()
            file_size = mp3_path.stat().st_size
            download_filename = _sanitize_download_filename(
                metadata.get("title") or job.get("title"),
                mp3_path.name,
            )

            self._update_and_publish(
                job_id,
                status="completed",
                progress=100.0,
                speed=None,
                eta=None,
                file_path=str(mp3_path),
                download_filename=download_filename,
                file_size=file_size,
                error=None,
            )
        except DownloadCancelledError:
            shutil.rmtree(job_dir, ignore_errors=True)
            if self.repo.get_job(job_id) is not None:
                self._update_and_publish(
                    job_id,
                    status="cancelled",
                    speed=None,
                    eta=None,
                    error="Download cancelado.",
                )
        except Exception as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            if self.repo.get_job(job_id) is not None:
                self._update_and_publish(
                    job_id,
                    status="failed",
                    speed=None,
                    eta=None,
                    error=_clean_error_message(exc),
                )
        finally:
            with self._lock:
                self._cancel_events.pop(job_id, None)
