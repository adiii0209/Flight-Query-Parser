FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MALLOC_ARENA_MAX=2 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1

WORKDIR /app

COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends libpq-dev build-essential \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --upgrade pip \
    && pip install --default-timeout=100 --retries=5 -r requirements.txt

COPY . .

EXPOSE 8080

# One worker keeps memory down. Recycling (max-requests) is off because, with a single
# worker, each recycle would briefly take every site down.
CMD ["sh", "-c", "gunicorn ${APP_MODULE:-app:app} --bind 0.0.0.0:${PORT:-8080} --worker-class gthread --workers ${GUNICORN_WORKERS:-1} --threads ${GUNICORN_THREADS:-96} --timeout ${GUNICORN_TIMEOUT:-90} --graceful-timeout ${GUNICORN_GRACEFUL_TIMEOUT:-30} --keep-alive ${GUNICORN_KEEPALIVE:-10} --max-requests ${GUNICORN_MAX_REQUESTS:-0} --max-requests-jitter ${GUNICORN_MAX_REQUESTS_JITTER:-0}"]
