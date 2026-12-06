#!/bin/bash
# Start SQL Server (listening on 127.0.0.1 only), restore the database if it is missing, then start the
# ops server (GET /healthz, POST /backup) on port 8081. Passwords are only read from the environment.
set -euo pipefail
: "${MSSQL_SA_PASSWORD:?MSSQL_SA_PASSWORD is not set}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD is not set}"

/opt/mssql/bin/sqlservr &
SQL_PID=$!
trap 'kill -TERM "$SQL_PID" 2>/dev/null || true; wait "$SQL_PID" || true' TERM INT

/opt/wh/restore.sh

export SQL_PID
python3 /opt/wh/ops_server.py &
OPS_PID=$!
# If either dies, exit so Cloud Run restarts the container.
wait -n "$SQL_PID" "$OPS_PID"
