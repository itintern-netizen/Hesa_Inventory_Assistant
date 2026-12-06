#!/bin/bash
# Wait for SQL Server, restore "inventory" only if it does not exist, then recreate the wh_app login.
# Source of the backup: newest object under gs://$GCS_BACKUP_BUCKET/backups/ if the variable is set and
# one exists; otherwise the baked-in /opt/baked/inventory.bak. Never prints a password.
set -euo pipefail
SQLCMD=/opt/mssql-tools18/bin/sqlcmd
export SQLCMDPASSWORD="$MSSQL_SA_PASSWORD"
q() { "$SQLCMD" -S 127.0.0.1 -U sa -C -b -h -1 -W "$@"; }

echo "[restore] waiting for SQL Server..."
for i in $(seq 1 90); do q -Q "SELECT 1" >/dev/null 2>&1 && break; sleep 2; done
q -Q "SELECT 1" >/dev/null

exists=$(q -Q "SET NOCOUNT ON; SELECT COUNT(*) FROM sys.databases WHERE name = N'inventory'" | tr -d '[:space:]')
if [ "$exists" = "0" ]; then
  src=/opt/baked/inventory.bak
  if [ -n "${GCS_BACKUP_BUCKET:-}" ]; then
    if python3 /opt/wh/ops_server.py fetch-latest /var/opt/mssql/data/from_gcs.bak; then
      src=/var/opt/mssql/data/from_gcs.bak
    else
      echo "[restore] no usable backup in gs://$GCS_BACKUP_BUCKET; using the baked-in backup"
    fi
  fi
  echo "[restore] restoring inventory from $src"
  moves=""
  while IFS='|' read -r logical physical type _rest; do
    [ -z "$logical" ] && continue
    base=$(basename "${physical//\\//}")
    moves="$moves${moves:+, }MOVE N'$logical' TO N'/var/opt/mssql/data/$base'"
  done < <(q -s '|' -Q "SET NOCOUNT ON; RESTORE FILELISTONLY FROM DISK = N'$src'")
  q -Q "RESTORE DATABASE inventory FROM DISK = N'$src' WITH CHECKSUM, $moves, STATS = 20"
  [ "$src" = /var/opt/mssql/data/from_gcs.bak ] && rm -f "$src"
else
  echo "[restore] inventory already exists; not restoring"
fi

# The login lives in master, not in the backup: recreate it and re-link the orphaned database user.
case "$APP_DB_PASSWORD" in *"'"*) echo "[restore] APP_DB_PASSWORD must not contain a quote" >&2; exit 1;; esac
sqlfile=$(mktemp /dev/shm/applogin.XXXXXX); chmod 600 "$sqlfile"
cat > "$sqlfile" <<SQL
IF SUSER_ID(N'wh_app') IS NOT NULL DROP LOGIN wh_app;
CREATE LOGIN wh_app WITH PASSWORD = '$APP_DB_PASSWORD', DEFAULT_DATABASE = inventory, CHECK_POLICY = ON, CHECK_EXPIRATION = OFF;
GO
USE inventory;
IF USER_ID(N'wh_app') IS NULL CREATE USER wh_app FOR LOGIN wh_app WITH DEFAULT_SCHEMA = app;
ELSE ALTER USER wh_app WITH LOGIN = wh_app;
GO
SQL
q -i "$sqlfile" >/dev/null
rm -f "$sqlfile"
echo "[restore] database ready"
