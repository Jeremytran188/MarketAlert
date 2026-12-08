#!/usr/bin/env bash
set -euo pipefail
umask 077

: "${BACKUP_DIRECTORY:?Set a destination directory for encrypted backups}"
: "${BACKUP_AGE_RECIPIENT:?Set the age public recipient}"
export COMPOSE_FILE="${COMPOSE_FILE:-compose.yaml:compose.oci.yaml}"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p -- "$BACKUP_DIRECTORY"
temporary="$(mktemp "$BACKUP_DIRECTORY/.marketalert.XXXXXXXX")"
trap 'rm -f -- "$temporary"' EXIT
docker compose exec -T db pg_dump -U alerts_admin -d alerts --format=custom |
  age --encrypt --recipient "$BACKUP_AGE_RECIPIENT" --output "$temporary"
mv -- "$temporary" "$BACKUP_DIRECTORY/marketalert-$stamp.dump.age"
