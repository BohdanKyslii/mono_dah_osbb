#!/bin/sh
# Consistent copy of the payment journal, also while the service is running.
# Узгоджена копія журналу платежів, також під час роботи сервісу.
# Usage / Запуск: backup.sh [database] [directory]
# Environment / Змінні:
#   BACKUP_STRICT=1  both the directory and BACKUP_MOUNT must be given
#   BACKUP_MOUNT     the disk (flash drive) that must be mounted; copies go inside it
#   KEEP_DAYS        how long copies are kept, default 30
set -eu
umask 077

DB=${1:-/opt/mob_gateway/data/payments.sqlite3}
DIR=${2:-/var/backups/mob_gateway}
KEEP_DAYS=${KEEP_DAYS:-30}

[ -f "$DB" ] || { echo "Бази немає: $DB" >&2; exit 1; }

if [ "${BACKUP_STRICT:-0}" = 1 ]; then
    [ -n "${2:-}" ] && [ -n "${BACKUP_MOUNT:-}" ] ||
        { echo "Не задано BACKUP_DIR або BACKUP_MOUNT." >&2; exit 1; }
fi
if [ -n "${BACKUP_MOUNT:-}" ]; then
    mountpoint -q "$BACKUP_MOUNT" ||
        { echo "$BACKUP_MOUNT не змонтовано: копію не зроблено." >&2; exit 1; }
    case "$DIR/" in
        "$BACKUP_MOUNT"/*) ;;
        *) echo "$DIR поза диском $BACKUP_MOUNT." >&2; exit 1 ;;
    esac
fi

mkdir -p "$DIR"
TARGET="$DIR/payments-$(date +%Y%m%d-%H%M%S).sqlite3"

python3 - "$DB" "$TARGET" <<'PY' || { rm -f "$TARGET"; echo "Копія не пройшла перевірку." >&2; exit 1; }
import sqlite3
import sys

source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
source.backup(target)
verdict = target.execute("PRAGMA integrity_check").fetchone()[0]
target.close()
source.close()
sys.exit(0 if verdict == "ok" else 1)
PY

# Only our own copies, and only older than KEEP_DAYS.
# Лише наші копії й лише старші за KEEP_DAYS.
find "$DIR" -maxdepth 1 -name 'payments-*.sqlite3' -mtime +"$KEEP_DAYS" -delete

echo "$TARGET"
