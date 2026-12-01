$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "Iniciando MP3 Downloader em http://127.0.0.1:8000 ..." -ForegroundColor Cyan
Write-Host "Pressione Ctrl+C para encerrar." -ForegroundColor DarkGray

uv run --python 3.13 uvicorn app.main:app --host 127.0.0.1 --port 8000
