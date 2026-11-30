#!/bin/sh
# Consistent copy of the payment journal, also while the service is running.
# Узгоджена копія журналу платежів, також під час роботи сервісу.
# Usage / Запуск: backup.sh [database] [directory]
set -eu
umask 077

DB=${1:-/opt/mob_gateway/data/payments.sqlite3}
DIR=${2:-/var/backups/mob_gateway}

[ -f "$DB" ] || { echo "Бази немає: $DB" >&2; exit 1; }
mkdir -p "$DIR"
TARGET="$DIR/payments-$(date +%Y%m%d-%H%M%S).sqlite3"

python3 - "$DB" "$TARGET" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
source.backup(target)
target.close()
source.close()
PY

echo "$TARGET"
