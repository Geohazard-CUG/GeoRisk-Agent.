# GeoRisk-Agent Portable Container (Node 22 + Python 3.12 + GDAL + LibreOffice + Poppler + Tesseract OCR)
FROM node:22-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    GEORISK_HOST=0.0.0.0 \
    GEORISK_WEB_PORT=18780 \
    GEORISK_TILE_PORT=18765

# System deps: Python 3, GDAL/PROJ (rasterio), LibreOffice (DOCX->PDF & legacy .doc/.ppt), Poppler & Tesseract (scanned PDF OCR)
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip curl ca-certificates git \
    gdal-bin libgdal-dev libproj-dev libgeos-dev \
    libreoffice-writer-nogui libreoffice-impress-nogui \
    fonts-noto-cjk poppler-utils \
    tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

# Install uv for fast reproducible Python dependency resolution
RUN curl -LsSf https://astral.sh/uv/install.sh | sh && mv /root/.local/bin/uv /usr/local/bin/uv

# Install dsh runtime & auth-gate plugin globally
RUN npm install -g @dsh/cli@0.2.1-rc.5 dsh-auth-gate@0.27.0 || npm install -g dsh-auth-gate@0.27.0

WORKDIR /app

# Copy Python & Node manifests first for optimal Docker layer caching
COPY pyproject.toml uv.lock* ./
COPY dsh-plugin-georisk/package.json ./dsh-plugin-georisk/
RUN uv sync --no-dev || uv sync

# Copy application source
COPY src ./src
COPY georisk_core ./georisk_core
COPY dsh-plugin-georisk ./dsh-plugin-georisk
COPY profiles ./profiles
COPY scripts ./scripts

RUN chmod +x scripts/*.sh 2>/dev/null || true && mkdir -p /app/data /app/.dsh

EXPOSE 18780

HEALTHCHECK --interval=20s --timeout=5s --start-period=25s --retries=3 \
  CMD curl -fsS http://127.0.0.1:${GEORISK_TILE_PORT}/api/health >/dev/null && \
      curl -fsS -o /dev/null http://127.0.0.1:${GEORISK_WEB_PORT}/auth/login

CMD ["bash", "-lc", "GEORISK_WEB_HOST=0.0.0.0 ./scripts/start-georisk.sh"]
