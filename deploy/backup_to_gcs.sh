#!/usr/bin/env bash
# Back up the RUNNING cloud database to the private bucket, on demand. The SQL Server container runs
# BACKUP DATABASE + RESTORE VERIFYONLY and uploads gs://$GCS_BACKUP_BUCKET/backups/inventory_<time>.bak.
# The next start (restart or redeploy) restores the newest file there instead of the baked-in snapshot.
#
#   export PROJECT_ID=my-project REGION=asia-south1
#   ./deploy/backup_to_gcs.sh
# Needs: gcloud (logged in, may read the BACKUP_TOKEN secret and describe the service), curl.
# The service must have been deployed with GCS_BACKUP_BUCKET set (see DEPLOY.md).
set -euo pipefail
set +x
: "${PROJECT_ID:?set PROJECT_ID}"
: "${REGION:?set REGION}"
SERVICE="${SERVICE:-warehouse-app}"
url="$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)')"
cfg="$(mktemp)"; reply="$(mktemp)"; chmod 600 "$cfg"; trap 'rm -f "$cfg" "$reply"' EXIT
# curl reads the token from a private file, so it is not on a command line.
printf 'header = "X-Backup-Token: %s"\n' "$(gcloud secrets versions access latest --secret BACKUP_TOKEN --project "$PROJECT_ID")" > "$cfg"
echo "Backing up $url ..."
code="$(curl -sS -o "$reply" -w '%{http_code}' --max-time 900 -X POST -K "$cfg" "$url/_ops/backup")"
cat "$reply"
[ "$code" = "200" ] || { echo "Backup failed (HTTP $code)" >&2; exit 1; }
