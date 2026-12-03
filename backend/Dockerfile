FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY server.py .
COPY farmhand ./farmhand
COPY scripts ./scripts

RUN useradd --create-home app && chown -R app /app
USER app

ENV PORT=8000 WEB_CONCURRENCY=2
EXPOSE 8000
CMD gunicorn server:app -k uvicorn.workers.UvicornWorker --workers ${WEB_CONCURRENCY} \
    --bind 0.0.0.0:${PORT} --timeout 90 --access-logfile -
