#!/usr/bin/env bash
# Sicheres Backup der SQLite-Datenbank via 'sqlite3 .backup' (konsistent bei WAL) und der
# erzeugten Berichtsdateien (HTML/PDF). Letztere braucht die „Kontrolle“ der Kundenberichte:
# Die Prüfsumme der Datei kann nur mit der Originaldatei nachgerechnet werden.
set -euo pipefail

ENV_FILE="${NETPROBE_ENV_FILE:-/etc/netprobe/netprobe.env}"
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a

DATA_DIR="${NETPROBE_DATA_DIR:-/var/lib/netprobe}"
DB="${DATA_DIR}/db.sqlite"
REPORTS_DIR="${NETPROBE_REPORTS_DIR:-${DATA_DIR}/reports}"
BACKUP_DIR="${1:-${DATA_DIR}/backups}"
TS="$(date +%Y%m%d_%H%M%S)"
OUT="${BACKUP_DIR}/netprobe_${TS}.sqlite"

mkdir -p "$BACKUP_DIR"

if [ ! -f "$DB" ]; then
    echo "Datenbank nicht gefunden: $DB" >&2
    exit 1
fi

# .backup ist gegenüber einfachem Kopieren sicher, auch bei laufendem Dienst.
sqlite3 "$DB" ".backup '${OUT}'"
gzip -f "$OUT"
echo "Backup erstellt: ${OUT}.gz"

if [ -d "$REPORTS_DIR" ] && [ -n "$(ls -A "$REPORTS_DIR" 2>/dev/null)" ]; then
    ( umask 077; tar -czf "${BACKUP_DIR}/netprobe_${TS}_reports.tar.gz" -C "$REPORTS_DIR" . )
    echo "Berichte gesichert: ${BACKUP_DIR}/netprobe_${TS}_reports.tar.gz"
fi

# Alte Backups (>30 Tage) aufräumen
find "$BACKUP_DIR" \( -name 'netprobe_*.sqlite.gz' -o -name 'netprobe_*_reports.tar.gz' \) \
    -mtime +30 -delete 2>/dev/null || true
