# Multi-arch (amd64 + arm64) Oracle VPS hardened image for Html2MP4
FROM python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    HTML2MP4_HOST=0.0.0.0 \
    HTML2MP4_PORT=8080 \
    HTML2MP4_DATA_DIR=/app/data \
    HTML2MP4_CHROMIUM_BIN=/usr/bin/chromium \
    HTML2MP4_FFMPEG_BIN=/usr/bin/ffmpeg

RUN apt-get update && apt-get install -y --no-install-recommends \
    tini \
    chromium \
    ffmpeg \
    fonts-noto-cjk \
    fonts-noto-color-emoji \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY html2mp4 ./html2mp4
COPY web ./web
COPY worker ./worker
COPY examples ./examples

RUN mkdir -p /app/data

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/health || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "html2mp4.app:app", "--host", "0.0.0.0", "--port", "8080"]
