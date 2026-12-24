#!/bin/sh
# Update the database tables, then serve the application behind the TLS proxy.
set -e
alembic upgrade head
exec gunicorn app.main:app --worker-class uvicorn_worker.UvicornWorker \
    --workers "${WEB_CONCURRENCY:-4}" --bind "${BIND:-0.0.0.0}:${PORT:-8000}" --timeout 120
