"""Configurações da aplicação e utilitários de validação e descoberta do FFmpeg."""

from __future__ import annotations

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
MAX_WORKERS = 2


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
