"""Configurações da aplicação e utilitários de validação e descoberta do FFmpeg."""

from __future__ import annotations

import base64
import binascii
import os
import shutil
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
DOWNLOADS_DIR = Path(os.environ.get("DOWNLOADS_DIR", str(BASE_DIR / "downloads"))).resolve()
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = DATA_DIR / "history.db"
STATIC_DIR = BASE_DIR / "static"

ALLOWED_BITRATES = ("128", "192", "256", "320")
DEFAULT_BITRATE = "192"
MAX_PLAYLIST_ITEMS = 50
IS_CLOUD_MODE = bool(os.environ.get("CLOUD_MODE") or os.environ.get("RENDER"))
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "1" if IS_CLOUD_MODE else "2"))
FILE_TTL_MINUTES = int(os.environ.get("FILE_TTL_MINUTES", "30" if IS_CLOUD_MODE else "0"))


def resolve_proxy_url() -> str | None:
    """Retorna a URL de proxy configurada em YTDLP_PROXY, se existir."""
    proxy = os.environ.get("YTDLP_PROXY", "").strip()
    return proxy or None


def resolve_cookies_file(data_dir: Path | None = None) -> str | None:
    """Resolve caminho de cookies.txt via YTDLP_COOKIES_FILE ou YTDLP_COOKIES_B64."""
    cookies_file = os.environ.get("YTDLP_COOKIES_FILE", "").strip()
    if cookies_file:
        path = Path(cookies_file)
        if path.is_file():
            return str(path)

    cookies_b64 = "".join(os.environ.get("YTDLP_COOKIES_B64", "").split())
    if cookies_b64:
        target_dir = Path(data_dir) if data_dir is not None else DATA_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / "cookies.txt"
        tmp_path = target_dir / "cookies.txt.tmp"
        try:
            decoded = base64.b64decode(cookies_b64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise ValueError("Variável YTDLP_COOKIES_B64 inválida (Base64 malformado).") from exc
        tmp_path.write_bytes(decoded)
        tmp_path.replace(target_path)
        return str(target_path)

    return None


def _has_ffmpeg_binaries(directory: Path) -> tuple[bool, bool]:
    """Retorna (tem_ffmpeg, tem_ffprobe) para um diretório."""
    ffmpeg_names = ("ffmpeg.exe", "ffmpeg")
    ffprobe_names = ("ffprobe.exe", "ffprobe")
    has_ffmpeg = any((directory / name).is_file() for name in ffmpeg_names)
    has_ffprobe = any((directory / name).is_file() for name in ffprobe_names)
    return has_ffmpeg, has_ffprobe


def find_ffmpeg_dir() -> str | None:
    """Localiza o diretório contendo ffmpeg (preferindo onde ffprobe também existe)."""
    candidates: list[Path] = []

    env_location = os.environ.get("FFMPEG_LOCATION", "").strip()
    if env_location:
        env_path = Path(env_location)
        candidates.append(env_path.parent if env_path.is_file() else env_path)

    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg:
        candidates.append(Path(which_ffmpeg).parent)

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        winget_links = Path(local_app_data) / "Microsoft" / "WinGet" / "Links"
        candidates.append(winget_links)

        winget_packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            for pkg_dir in winget_packages.glob("Gyan.FFmpeg*"):
                for exe in pkg_dir.rglob("ffmpeg.exe"):
                    candidates.append(exe.parent)

    fallback_dir: Path | None = None
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        has_ffmpeg, has_ffprobe = _has_ffmpeg_binaries(resolved)
        if has_ffmpeg and has_ffprobe:
            return str(resolved)
        if has_ffmpeg and fallback_dir is None:
            fallback_dir = resolved

    return str(fallback_dir) if fallback_dir is not None else None


def validate_http_url(url: str) -> str:
    """Valida se a string é uma URL http/https válida e segura."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("A URL não pode estar vazia.")
    if cleaned.startswith("-"):
        raise ValueError("URL inválida.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("A URL não pode conter espaços.")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("A URL deve usar o protocolo http:// ou https://.")
    if not parsed.netloc or "." not in parsed.netloc.split(":")[0] and parsed.hostname != "localhost":
        raise ValueError("A URL deve conter um domínio válido.")

    return cleaned
