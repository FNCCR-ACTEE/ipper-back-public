#!/usr/bin/env bash

# Defaults (empty means "not provided")
BACKUP_FILE_PATH=""

usage() {
  cat <<'EOF'
Usage:
  restore-db.sh [--backup-file PATH]

Options:
  --backup-file PATH    (optional) backup file path
  -h, --help            show this help
EOF
}

# Die with message
die() { echo "Error: $*" >&2; usage; exit 1; }

# Normalize --opt=value into --opt value
normalize_arg() {
  case "$1" in
    --*=*) printf '%s\n%s\n' "${1%%=*}" "${1#*=}";;
    *)     printf '%s\n' "$1";;
  esac
}

# Expand any --opt=value into two args
normalized=()
while [ "$#" -gt 0 ]; do
  while IFS= read -r part; do
    normalized+=("$part")
  done < <(normalize_arg "$1")
  shift
done
set -- "${normalized[@]}"

# Parse
while [ "$#" -gt 0 ]; do
  case "$1" in
    --backup-file)
      shift || die "--backup-file requires a value"
      BACKUP_FILE_PATH="$1"
      ;;
    -h|--help)
      usage; exit 0
      ;;
    --) # end of options
      shift; break
      ;;
    -*)
      die "unknown option: $1"
      ;;
    *)
      # positional argument (if you don't expect any, treat as error)
      die "unexpected positional argument: $1"
      ;;
  esac
  shift
done


if [ "$ENVIRONMENT" = "ci" ]; then
  CMD_PREFIX=""
  PSQL_CONN_PARAMETERS="-d ${DATABASE_NAME} -h ${DATABASE_HOST} -U ${DATABASE_USER}"
  PGPASSWORD="${DATABASE_PASSWORD}"
  export PGPASSWORD
else
  CMD_PREFIX="docker compose exec -u postgres -T db "
  PSQL_CONN_PARAMETERS="-d gis"
fi

if [ -z ${BACKUP_FILE_PATH} ]; then
    echo "🔍 No FILE specified, using most recent backup..."
    BACKUP_FILE_PATH=$((ls app/db/backups/*.sql.gz 2>/dev/null || echo "") | sort -r | head -1 | xargs basename 2>/dev/null || echo "")
fi

if [ -z "${BACKUP_FILE_PATH}" ]; then
    echo "❌ No backup files found in /var/lib/postgresql/backups/"
    echo "💡 Create a backup first with: make backup-db"
    exit 1
fi

echo "Restoring: ${BACKUP_FILE_PATH}"

${CMD_PREFIX}psql ${PSQL_CONN_PARAMETERS} -c "DROP SCHEMA public CASCADE;"
gzip -dc app/db/backups/${BACKUP_FILE_PATH} | ${CMD_PREFIX}psql ${PSQL_CONN_PARAMETERS} -v ON_ERROR_STOP=1

# A dump carries no planner statistics and autovacuum only analyzes a table
# once it is written to: refresh them now, or the first heavy readers (DJU
# bootstrap, exports) run on default estimates and pick poor plans.
echo "Refreshing the planner statistics..."
${CMD_PREFIX}psql ${PSQL_CONN_PARAMETERS} -c "ANALYZE;"
