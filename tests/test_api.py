"""Testes automatizados da API do MP3 Downloader."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client_and_app(tmp_path: Path):
    db_path = tmp_path / "data" / "history.db"
    downloads_dir = tmp_path / "downloads"
    app = create_app(db_path=db_path, downloads_dir=downloads_dir, max_workers=1)
    with TestClient(app) as client:
        yield client, app


def test_health_endpoint(client_and_app):
    client, _ = client_and_app
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert isinstance(data["yt_dlp_version"], str) and len(data["yt_dlp_version"]) > 0
    assert "ffmpeg_available" in data
    assert "downloads_dir" in data
    assert isinstance(data["deno_available"], bool)
    assert isinstance(data["cookies_configured"], bool)
    assert isinstance(data["local_mode"], bool)


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "not-a-url",
        "-x --exec calc.exe",
        "ftp://example.com/audio.mp3",
        "https://no-dot-domain/track",
    ],
)
def test_invalid_urls_rejected(client_and_app, bad_url: str):
    client, _ = client_and_app
    inspect_res = client.post("/api/inspect", json={"url": bad_url})
    assert inspect_res.status_code in (400, 422)

    create_res = client.post(
        "/api/downloads",
        json={"urls": [bad_url], "bitrate": "192", "allow_playlist": False},
    )
    assert create_res.status_code in (400, 422)


def test_invalid_bitrate_rejected(client_and_app):
    client, _ = client_and_app
    response = client.post(
        "/api/downloads",
        json={"urls": ["https://example.com/watch?v=123"], "bitrate": "999"},
    )
    assert response.status_code == 422


def test_inspect_url_with_mocked_yt_dlp(client_and_app):
    client, _ = client_and_app

    class DummyYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> "DummyYDL":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            assert download is False
            return {
                "title": "Faixa de Teste",
                "uploader": "Canal Exemplo",
                "thumbnail": "https://img.example.com/thumb.jpg",
                "duration": 185,
                "extractor_key": "Youtube",
            }

    with patch("app.downloader.yt_dlp.YoutubeDL", DummyYDL):
        response = client.post(
            "/api/inspect",
            json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Faixa de Teste"
    assert data["uploader"] == "Canal Exemplo"
    assert data["duration"] == 185
    assert data["site"] == "Youtube"
    assert data["is_playlist"] is False
    assert data["entry_count"] == 1


def test_download_lifecycle_serve_and_delete(client_and_app):
    client, app = client_and_app
    manager = app.state.manager
    repo = app.state.repo

    with patch.object(manager._executor, "submit"):
        create_res = client.post(
            "/api/downloads",
            json={
                "urls": ["https://www.youtube.com/watch?v=abc123"],
                "bitrate": "320",
                "allow_playlist": False,
            },
        )

    assert create_res.status_code == 201
    jobs = create_res.json()
    assert len(jobs) == 1
    job_id = jobs[0]["id"]

    job_dir = manager.downloads_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = job_dir / "Musica Teste.mp3"
    mp3_bytes = b"ID3dummy-mp3-content"
    mp3_path.write_bytes(mp3_bytes)

    repo.update_job(
        job_id,
        title="Musica Teste",
        status="completed",
        progress=100.0,
        file_path=str(mp3_path),
        download_filename="Musica Teste.mp3",
        file_size=len(mp3_bytes),
    )

    attachment_res = client.get(f"/api/downloads/{job_id}/file")
    assert attachment_res.status_code == 200
    assert attachment_res.content == mp3_bytes
    assert attachment_res.headers["content-type"].startswith("audio/mpeg")
    assert "attachment" in attachment_res.headers.get("content-disposition", "")

    inline_res = client.get(f"/api/downloads/{job_id}/file?inline=1")
    assert inline_res.status_code == 200
    assert inline_res.content == mp3_bytes
    assert "attachment" not in inline_res.headers.get("content-disposition", "")

    delete_res = client.delete(f"/api/downloads/{job_id}")
    assert delete_res.status_code == 200
    assert delete_res.json() == {"deleted": True}
    assert not job_dir.exists()
    assert repo.get_job(job_id) is None


def test_file_endpoint_blocks_path_traversal(client_and_app, tmp_path: Path):
    client, app = client_and_app
    repo = app.state.repo

    outside_file = tmp_path / "secret.mp3"
    outside_file.write_bytes(b"secret-data")

    job = repo.create_job(
        job_id="traversal01",
        url="https://example.com/track",
        bitrate="192",
        status="queued",
    )
    repo.update_job(
        job["id"],
        status="completed",
        progress=100.0,
        file_path=str(outside_file),
        download_filename="secret.mp3",
    )

    res = client.get(f"/api/downloads/{job['id']}/file")
    assert res.status_code == 403


def test_open_downloads_endpoint(client_and_app):
    client, app = client_and_app
    with patch("app.main.os.startfile", create=True) as mocked_startfile:
        res = client.post("/api/open-downloads")

    assert res.status_code == 200
    data = res.json()
    assert data["opened"] is True
    assert data["path"] == str(app.state.manager.downloads_dir)
    mocked_startfile.assert_called_once_with(str(app.state.manager.downloads_dir))


def test_desktop_app_helpers(tmp_path: Path):
    import socket
    import desktop_app

    port = desktop_app.find_free_port(preferred=0)
    assert isinstance(port, int) and port > 0

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy_sock:
        busy_sock.bind(("127.0.0.1", 0))
        busy_port = busy_sock.getsockname()[1]
        fallback_port = desktop_app.find_free_port(preferred=busy_port)
        assert fallback_port != busy_port
        assert fallback_port > 0

    fake_prog_x86 = tmp_path / "pf86"
    fake_edge = fake_prog_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    fake_edge.parent.mkdir(parents=True, exist_ok=True)
    fake_edge.write_bytes(b"")

    with patch.dict(
        "os.environ",
        {
            "ProgramFiles(x86)": str(fake_prog_x86),
            "ProgramFiles": str(tmp_path / "pf"),
            "LOCALAPPDATA": str(tmp_path / "local"),
        },
        clear=False,
    ):
        found = desktop_app.find_app_browser()
        assert found == str(fake_edge)


def test_resolve_cookies_file_from_b64(tmp_path: Path):
    import base64
    from app.config import resolve_cookies_file

    sample = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tTEST\t1\n"
    encoded = base64.b64encode(sample.encode("utf-8")).decode("ascii")
    encoded_with_breaks = f"  {encoded[:12]}\n{encoded[12:24]}\r\n{encoded[24:]}  "

    with patch.dict(
        "os.environ",
        {"YTDLP_COOKIES_B64": encoded_with_breaks, "YTDLP_COOKIES_FILE": ""},
        clear=False,
    ):
        cookie_path = resolve_cookies_file(data_dir=tmp_path)

    assert cookie_path is not None
    assert Path(cookie_path).read_text(encoding="utf-8") == sample


def test_inspect_url_retries_with_youtube_fallback(client_and_app):
    import yt_dlp
    client, _ = client_and_app
    seen_opts: list[dict[str, Any]] = []

    class FallbackDummyYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            seen_opts.append(opts)

        def __enter__(self) -> "FallbackDummyYDL":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            if "extractor_args" not in self.opts:
                raise yt_dlp.utils.DownloadError("Failed to extract any player response")
            return {
                "title": "Video com Fallback",
                "uploader": "Canal",
                "duration": 90,
                "extractor_key": "Youtube",
            }

    with patch("app.downloader.yt_dlp.YoutubeDL", FallbackDummyYDL):
        res = client.post(
            "/api/inspect",
            json={"url": "https://www.youtube.com/watch?v=37ceCVo9vV8"},
        )

    assert res.status_code == 200
    assert res.json()["title"] == "Video com Fallback"
    assert len(seen_opts) == 2
    assert "youtube" in seen_opts[1]["extractor_args"]


def test_session_isolation_for_external_users(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "data" / "history.db",
        downloads_dir=tmp_path / "downloads",
        max_workers=1,
        isolate_sessions=True,
        file_ttl_minutes=0,
    )
    with TestClient(app) as client_a, TestClient(app) as client_b:
        manager = app.state.manager
        repo = app.state.repo

        with patch.object(manager._executor, "submit"):
            res_a = client_a.post(
                "/api/downloads",
                json={"urls": ["https://example.com/audio-a"], "bitrate": "192"},
            )
        assert res_a.status_code == 201
        job_id = res_a.json()[0]["id"]

        job_dir = manager.downloads_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        mp3_path = job_dir / "track.mp3"
        mp3_path.write_bytes(b"ID3test")
        repo.update_job(
            job_id,
            status="completed",
            progress=100.0,
            file_path=str(mp3_path),
            download_filename="track.mp3",
            file_size=7,
        )

        # Usuário A vê e baixa normalmente
        assert len(client_a.get("/api/downloads").json()) == 1
        assert client_a.get(f"/api/downloads/{job_id}/file").status_code == 200

        # Usuário B não vê e recebe 404 ao tentar acessar/baixar/reenviar/deletar
        assert client_b.get("/api/downloads").json() == []
        assert client_b.get(f"/api/downloads/{job_id}/file").status_code == 404
        assert client_b.post(f"/api/downloads/{job_id}/retry").status_code == 404
        assert client_b.delete(f"/api/downloads/{job_id}").status_code == 404

        # Usuário A consegue deletar
        assert client_a.delete(f"/api/downloads/{job_id}").status_code == 200
        assert not job_dir.exists()


def test_cleanup_expired_jobs_ttl(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    app = create_app(
        db_path=tmp_path / "data" / "history.db",
        downloads_dir=tmp_path / "downloads",
        max_workers=1,
        isolate_sessions=True,
        file_ttl_minutes=30,
    )
    with TestClient(app):
        repo = app.state.repo
        manager = app.state.manager

        old_dir = manager.downloads_dir / "oldjob1"
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "old.mp3").write_bytes(b"old")
        repo.create_job(
            job_id="oldjob1",
            url="https://example.com/old",
            bitrate="192",
            status="completed",
            session_id="sess_a",
        )
        old_time = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat()
        with repo._lock, repo._connect() as conn:
            conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (old_time, "oldjob1"))
            conn.commit()

        new_dir = manager.downloads_dir / "newjob1"
        new_dir.mkdir(parents=True, exist_ok=True)
        (new_dir / "new.mp3").write_bytes(b"new")
        repo.create_job(
            job_id="newjob1",
            url="https://example.com/new",
            bitrate="192",
            status="completed",
            session_id="sess_b",
        )

        removed = manager.cleanup_expired_jobs(30)
        assert removed == 1
        assert not old_dir.exists()
        assert repo.get_job("oldjob1") is None
        assert new_dir.exists()
        assert repo.get_job("newjob1") is not None


def test_proxy_config_and_health(client_and_app):
    from app.downloader import _common_ydl_opts

    client, _ = client_and_app
    proxy_url = "http://user:secret@proxy.example.com:8080"
    with patch.dict("os.environ", {"YTDLP_PROXY": proxy_url}, clear=False):
        opts = _common_ydl_opts()
        res = client.get("/api/health")

    assert opts["proxy"] == proxy_url
    assert res.status_code == 200
    data = res.json()
    assert data["proxy_configured"] is True
    assert "secret" not in str(data)
    assert "proxy.example.com" not in str(data)



