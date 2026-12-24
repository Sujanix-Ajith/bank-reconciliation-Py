#!/bin/sh
# Public demo: a new SQLite database with dummy data and a new key at every start.
set -e
folder=$(mktemp -d)
export APP_ENV=demo DATABASE_URL="sqlite:///$folder/demo.db" FILE_STORE="$folder/files"
ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
export ENCRYPTION_KEY
mkdir "$FILE_STORE"
alembic upgrade head
python -m app.cli demo
exec gunicorn app.main:app --worker-class uvicorn_worker.UvicornWorker \
    --workers 1 --bind "0.0.0.0:${PORT:-8000}" --timeout 120
