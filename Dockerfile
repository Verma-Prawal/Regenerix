# Dashboard + agent + Chromium in one image.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    REGENERIX_RUNS_DIR=/data/runs

WORKDIR /app
COPY requirements.txt .
# libatomic1: the Node.js driver bundled with Playwright links against
# libatomic.so.1, which the slim image lacks. Without it the driver cannot
# start (exit 127) before it gets to install Chromium's own dependencies.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && pip install --no-cache-dir -r requirements.txt \
 && python -m playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

COPY regenerix ./regenerix
COPY sut ./sut
COPY web ./web

RUN useradd --create-home --uid 10001 app && mkdir -p /data/runs && chown -R app:app /data /app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')" || exit 1
CMD ["sh", "-c", "uvicorn regenerix.api.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
