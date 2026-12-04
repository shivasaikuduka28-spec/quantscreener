# QuantScreener: one container runs the refresh engine, the API and the dashboard.
#   docker build -t quantscreener .
#   docker run -d -p 8000:8000 -v qs-data:/app/data --env-file .env quantscreener
# Keep /app/data on a persistent volume: it holds the forecast log, alerts and reports.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DB_PATH=/app/data/quantscreener.db CACHE_DIR=/app/data/cache
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY quantscreener ./quantscreener
COPY web ./web

RUN useradd --create-home --uid 10001 qs && mkdir -p /app/data && chown qs /app/data
USER qs
VOLUME /app/data
EXPOSE 8000

# The first refresh downloads years of history, so allow 10 minutes before checks count.
HEALTHCHECK --interval=60s --timeout=5s --start-period=600s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/api/health', timeout=4)"

CMD ["python", "-m", "quantscreener", "serve"]
