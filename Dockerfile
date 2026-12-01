FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg ca-certificates && \
    rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

RUN useradd -m -u 1000 user

USER user

ENV HOME=/home/user \
    PATH="/home/user/.local/bin:$PATH" \
    CLOUD_MODE=1 \
    DOWNLOADS_DIR=/tmp/mp3-downloader/downloads \
    DATA_DIR=/tmp/mp3-downloader/data \
    PORT=7860

WORKDIR /home/user/app

COPY --chown=user:user pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY --chown=user:user app ./app
COPY --chown=user:user static ./static

EXPOSE 7860

CMD ["sh", "-c", "uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
