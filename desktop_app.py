"""Inicializador desktop 1-clique para o MP3 Downloader (sem janela de terminal)."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
INSTANCE_FILE = DATA_DIR / "instance.json"
LOG_FILE = DATA_DIR / "desktop_app.log"
PROFILE_DIR = DATA_DIR / "browser_profile"

_DEVNULL_HANDLES: list[object] = []


def _ensure_std_streams() -> None:
    """Garante stdout/stderr válidos quando executado via pythonw.exe (sem console)."""
    if sys.stdout is None:
        handle = open(os.devnull, "w", encoding="utf-8")
        _DEVNULL_HANDLES.append(handle)
        sys.stdout = handle
    if sys.stderr is None:
        handle = open(os.devnull, "w", encoding="utf-8")
        _DEVNULL_HANDLES.append(handle)
        sys.stderr = handle


def _configure_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=str(LOG_FILE),
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        encoding="utf-8",
    )


def find_app_browser() -> str | None:
    """Procura Microsoft Edge ou Google Chrome nos caminhos padrão do Windows."""
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app_data = os.environ.get("LOCALAPPDATA", "")

    candidates = [
        Path(program_files_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(program_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    if local_app_data:
        candidates.append(
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe"
        )

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def find_free_port(preferred: int = 8000) -> int:
    """Retorna a porta preferida se estiver livre, ou aloca uma porta disponível."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", preferred))
            return int(sock.getsockname()[1])
        except OSError:
            pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _is_server_alive(port: int, timeout: float = 0.5) -> bool:
    """Verifica se o servidor local responde em /api/health."""
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _read_running_instance_port() -> int | None:
    if not INSTANCE_FILE.is_file():
        return None
    try:
        data = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
        port = int(data.get("port", 0))
    except Exception:
        return None
    if port > 0 and _is_server_alive(port):
        return port
    return None


def _launch_browser_window(browser_exe: str, url: str) -> subprocess.Popen[bytes]:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        browser_exe,
        f"--app={url}",
        f"--user-data-dir={PROFILE_DIR}",
        "--window-size=1120,800",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=msEdgeStartupBoost",
    ]
    return subprocess.Popen(args)


def _run_tkinter_fallback(url: str) -> None:
    webbrowser.open(url)
    import tkinter as tk

    root = tk.Tk()
    root.title("MP3 Downloader")
    root.geometry("360x140")
    root.resizable(False, False)

    label = tk.Label(
        root,
        text=f"MP3 Downloader ativo em:\n{url}\n\nFeche esta janela para encerrar o servidor.",
        justify="center",
        pady=14,
    )
    label.pack()

    btn = tk.Button(root, text="Encerrar servidor", command=root.destroy, width=20)
    btn.pack(pady=4)
    root.mainloop()


def _show_error_box(message: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, message, "MP3 Downloader - Erro", 0x10)
    except Exception:
        pass


def main() -> None:
    _ensure_std_streams()
    _configure_logging()

    try:
        existing_port = _read_running_instance_port()
        browser_exe = find_app_browser()

        if existing_port is not None:
            url = f"http://127.0.0.1:{existing_port}"
            logging.info("Instância existente encontrada na porta %s.", existing_port)
            if browser_exe:
                _launch_browser_window(browser_exe, url)
            else:
                webbrowser.open(url)
            return

        import uvicorn
        from app.main import app

        port = find_free_port(8000)
        url = f"http://127.0.0.1:{port}"
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None)
        server = uvicorn.Server(config)

        thread = threading.Thread(target=server.run, daemon=True, name="uvicorn-server")
        thread.start()

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if _is_server_alive(port):
                break
            if not thread.is_alive():
                raise RuntimeError("O servidor local encerrou inesperadamente ao iniciar.")
            time.sleep(0.15)
        else:
            server.should_exit = True
            raise RuntimeError("Tempo esgotado aguardando o servidor iniciar.")

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        INSTANCE_FILE.write_text(
            json.dumps({"port": port, "pid": os.getpid()}),
            encoding="utf-8",
        )
        logging.info("Servidor iniciado em %s (PID %s).", url, os.getpid())

        try:
            if browser_exe:
                proc = _launch_browser_window(browser_exe, url)
                proc.wait()
            else:
                _run_tkinter_fallback(url)
        finally:
            try:
                if INSTANCE_FILE.is_file():
                    info = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
                    if info.get("pid") == os.getpid():
                        INSTANCE_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            server.should_exit = True
            thread.join(timeout=3.0)
            logging.info("Servidor encerrado.")
    except Exception as exc:
        logging.exception("Falha ao iniciar o MP3 Downloader.")
        _show_error_box(
            f"Não foi possível iniciar o MP3 Downloader:\n\n{exc}\n\n"
            f"Detalhes registrados em:\n{LOG_FILE}"
        )


if __name__ == "__main__":
    main()
