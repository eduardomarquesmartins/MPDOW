---
title: MP3 Downloader
emoji: 🎵
colorFrom: green
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# MP3 Downloader

Aplicação web local em Python (FastAPI) para extrair e converter áudio em MP3 de páginas de vídeo e áudio suportadas pelo `yt-dlp` (como YouTube, SoundCloud e dezenas de outros sites).

## Recursos

- Interface web moderna em português com acompanhamento em tempo real (SSE)
- Pré-visualização de título, canal/autor, duração, miniatura e faixas de playlist
- Seleção de qualidade do MP3 (`128`, `192`, `256` ou `320 kbps`)
- Suporte opcional a playlists (até 50 faixas por envio)
- Player `<audio>` integrado para ouvir no navegador e download direto do `.mp3`
- Histórico persistido em SQLite (`data/history.db`)

## Pré-requisitos

- [uv](https://docs.astral.sh/uv/) instalado
- **FFmpeg** (`ffmpeg.exe` e `ffprobe.exe`) instalado no sistema (ex.: `winget install --id Gyan.FFmpeg.Essentials -e`)

## Como executar

### Modo App (mais simples)
Dê **clique duplo no ícone `MP3 Downloader` na Área de Trabalho** (ou em `start.bat` dentro da pasta do projeto). O aplicativo abrirá em uma janela própria, sem terminal, e encerrará o servidor automaticamente quando você fechar a janela.

### Modo servidor via terminal (opcional)
Se preferir rodar manualmente via `uv`:

```powershell
uv run --python 3.13 uvicorn app.main:app --host 127.0.0.1 --port 8000
```

E abra `http://127.0.0.1:8000` no navegador.

## Onde os arquivos ficam salvos

- Os arquivos MP3 baixados ficam armazenados em `downloads/<id-do-job>/`.
- O histórico de downloads fica salvo em `data/history.db`.
- Você pode sobrescrever a pasta de downloads definindo a variável de ambiente `DOWNLOADS_DIR`.

## Como atualizar o yt-dlp

Sites de mídia mudam com frequência. Para atualizar o `yt-dlp` para a versão mais recente:

```powershell
uv lock --upgrade-package yt-dlp
uv sync --python 3.13
```

## Como subir o projeto online (Hugging Face Spaces — 16 GB RAM grátis)

Este projeto está configurado para rodar no **Hugging Face Spaces** com `sdk: docker`, porta `7860` e usuário não-root (`UID 1000`), oferecendo **2 vCPUs e 16 GB de RAM gratuitos** — bem mais folgado que os 512 MB do Render Free.

### Passo a passo no Hugging Face Spaces
1. Acesse [https://huggingface.co/new-space](https://huggingface.co/new-space) e faça login.
2. Em **Space name**, digite `mp3-downloader` (ou o nome que preferir).
3. Em **Select the Space SDK**, escolha **Docker** → **Blank**.
4. Em **Space hardware**, deixe **CPU basic · 2 vCPU · 16 GB (Free)**.
5. Clique em **Create Space**.
6. No seu computador (dentro de `C:\Users\Eduardo\Desktop\mp3-downloader`), adicione o repositório do Space e envie o código:
   ```powershell
   git remote add hf https://huggingface.co/spaces/SEU_USUARIO_HF/mp3-downloader
   git push hf main
   ```
   *(Ao pedir senha no `git push`, use um Access Token do Hugging Face com permissão **Write** criado em `Settings -> Access Tokens`.)*
7. Aguarde o build terminar — o app abrirá direto na página do Space.

---

## Como subir o projeto online (Render + Docker)

Este projeto já inclui [Dockerfile](Dockerfile) e [render.yaml](render.yaml) prontos para deploy.

> **Por que Render (Docker) e não Vercel puro?**
> A Vercel roda funções serverless com limite curto de tempo/tamanho e não inclui `FFmpeg` nem mantém conexões SSE/threads de conversão em background. O Render (ou Railway / Fly.io) executa o container Docker completo com `FFmpeg`, `yt-dlp` e SSE funcionando continuamente.

### Passo a passo no Render
1. Crie um repositório no GitHub e envie os arquivos da pasta `mp3-downloader` (o `.gitignore` já evita enviar `.venv`, `downloads/` e `data/`).
2. Acesse [https://dashboard.render.com](https://dashboard.render.com) e clique em **New +** -> **Blueprint** (ou **Web Service** com runtime **Docker**).
3. Conecte o repositório do GitHub. O Render detectará automaticamente o `render.yaml` e o `Dockerfile`.
4. Clique em **Deploy** e aguarde a URL pública `https://<seu-app>.onrender.com`.

> **Observações para servidor na nuvem:**
> - No modo nuvem (`CLOUD_MODE=1` ou `RENDER`), cada usuário externo recebe automaticamente um cookie de sessão anônimo (`mp3_session_id`), mantendo sua fila/histórico isolados dos demais usuários.
> - Os arquivos finalizados são limpos automaticamente após `FILE_TTL_MINUTES` (padrão `30` minutos na nuvem; `0` desativa no modo local).
> - Para liberar o YouTube em IPs de datacenter, configure `YTDLP_PROXY` (URL de proxy residencial HTTP/SOCKS5) ou `YTDLP_COOKIES_B64` (cookies em Base64) nas variáveis de ambiente do servidor.

## Testes

```powershell
uv run --python 3.13 pytest -v
```
