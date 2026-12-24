#!/bin/sh
# Daily backup of the database and the stored statements. Run from cron as the bankrecon user:
#   0 23 * * * /opt/bankrecon/deploy/backup.sh /backup/bankrecon
# The MySQL login comes from ~/.my.cnf. The encryption key in .env is NOT part of the backup:
# keep a copy of it elsewhere, because account numbers and files cannot be read without it.
set -eu
target="${1:?folder of the backups}"
stamp=$(date +%Y%m%d-%H%M)
umask 077
mkdir -p "$target"
mysqldump --single-transaction --no-tablespaces bankrecon > "$target/db-$stamp.sql"
gzip "$target/db-$stamp.sql"
tar -czf "$target/files-$stamp.tar.gz" -C "${FILE_STORE:-/data/bankrecon}" .
find "$target" -maxdepth 1 \( -name 'db-*.sql.gz' -o -name 'files-*.tar.gz' \) -mtime +30 -delete
