# syntax=docker/dockerfile:1
# Stage 1: build the React web app into cognivault/static
FROM node:22-alpine AS ui
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: the Python app
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COGNIVAULT_DATA=/data \
    COGNIVAULT_SAMPLE_DIR=/app/sample_data \
    COGNIVAULT_ALLOWED_HOSTS=localhost,127.0.0.1
# Tesseract gives scanned PDFs a text layer (optional at runtime; doctor reports it)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY cognivault ./cognivault
COPY --from=ui /build/cognivault/static ./cognivault/static
RUN pip install --no-cache-dir . \
 && useradd --create-home --uid 10001 vault \
 && mkdir -p /data && chown vault /data
COPY sample_data ./sample_data
COPY scripts/docker-entrypoint.sh /usr/local/bin/cognivault-entrypoint
USER vault
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live')"
ENTRYPOINT ["cognivault-entrypoint"]
