#!/usr/bin/env bash
# Stellt die SQLite-Datenbank aus einem Backup wieder her – und die Berichtsdateien, wenn
# daneben das passende netprobe_<zeit>_reports.tar.gz von backup.sh liegt.
# Verwendung: restore.sh <backup.sqlite[.gz]>
set -euo pipefail

ENV_FILE="${NETPROBE_ENV_FILE:-/etc/netprobe/netprobe.env}"
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a

DATA_DIR="${NETPROBE_DATA_DIR:-/var/lib/netprobe}"
DB="${DATA_DIR}/db.sqlite"
REPORTS_DIR="${NETPROBE_REPORTS_DIR:-${DATA_DIR}/reports}"
SRC="${1:?Bitte Backup-Datei angeben}"

if [ ! -f "$SRC" ]; then
    echo "Backup nicht gefunden: $SRC" >&2
    exit 1
fi

echo "Stoppe netprobe-Dienst…"
systemctl stop netprobe || true

TMP="$(mktemp)"
if [[ "$SRC" == *.gz ]]; then
    gunzip -c "$SRC" > "$TMP"
else
    cp "$SRC" "$TMP"
fi

# Integritätsprüfung vor dem Überschreiben
if ! sqlite3 "$TMP" "PRAGMA integrity_check;" | grep -q "ok"; then
    echo "Integritätsprüfung fehlgeschlagen – Abbruch." >&2
    rm -f "$TMP"
    exit 1
fi

# Bestehende DB sichern
[ -f "$DB" ] && cp "$DB" "${DB}.pre-restore.$(date +%s)"
mv "$TMP" "$DB"
chown netprobe:netprobe "$DB"

# Zugehörige Berichtsdateien (gleicher Zeitstempel) wiederherstellen; vorhandene Dateien
# werden ergänzt bzw. überschrieben, nicht gelöscht.
REPORTS_TAR="${SRC%.gz}"
REPORTS_TAR="${REPORTS_TAR%.sqlite}_reports.tar.gz"
if [ -f "$REPORTS_TAR" ]; then
    mkdir -p "$REPORTS_DIR"
    tar -xzf "$REPORTS_TAR" -C "$REPORTS_DIR" --no-same-owner
    chown -R netprobe:netprobe "$REPORTS_DIR"
    echo "Berichtsdateien wiederhergestellt: ${REPORTS_DIR}"
fi

echo "Starte netprobe-Dienst…"
systemctl start netprobe
echo "Wiederherstellung abgeschlossen."
