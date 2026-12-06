#!/usr/bin/env bash
# Create/update the Secret Manager secrets from your LOCAL .env, on your own machine. Values are piped
# straight into gcloud and never printed, logged or put on a command line.
#
#   export PROJECT_ID=my-project
#   ./deploy/make_secrets.sh [path/to/.env]        (default: ./.env)
#
# Needs: gcloud (logged in; Secret Manager API enabled; you may create secrets), openssl, bash.
# Secrets: GEMINI_API_KEY, MSSQL_SA_PASSWORD, APP_DB_PASSWORD (from .env) and BACKUP_TOKEN (generated here,
# only if it does not exist yet). If RUNTIME_SA is set, it also grants that service account access to them.
set -euo pipefail
set +x
cd "$(dirname "$0")/.."
: "${PROJECT_ID:?set PROJECT_ID}"
ENV_FILE="${1:-.env}"
[ -f "$ENV_FILE" ] || { echo "$ENV_FILE not found" >&2; exit 1; }

# Read one key from the env file: strips CR, surrounding quotes. Prints the value (callers pipe it, never echo it).
env_value() {
  local line
  line="$(grep -E "^[[:space:]]*$1=" "$ENV_FILE" | tail -n 1 | tr -d '\r')" || return 1
  line="${line#*=}"
  line="${line%\"}"; line="${line#\"}"; line="${line%\'}"; line="${line#\'}"
  printf '%s' "$line"
}

put_secret() {  # name  (value on stdin)
  local name="$1" tmp
  tmp="$(mktemp)"; chmod 600 "$tmp"
  cat > "$tmp"
  if [ ! -s "$tmp" ]; then rm -f "$tmp"; echo "  $name: empty, skipped" >&2; return 1; fi
  if gcloud secrets describe "$name" --project "$PROJECT_ID" >/dev/null 2>&1; then
    gcloud secrets versions add "$name" --project "$PROJECT_ID" --data-file="$tmp" >/dev/null
    echo "  $name: new version added"
  else
    gcloud secrets create "$name" --project "$PROJECT_ID" --replication-policy=automatic --data-file="$tmp" >/dev/null
    echo "  $name: created"
  fi
  rm -f "$tmp"
}

echo "Project: $PROJECT_ID"
for key in GEMINI_API_KEY MSSQL_SA_PASSWORD APP_DB_PASSWORD; do
  if env_value "$key" | put_secret "$key"; then :; else echo "  WARNING: $key is missing or empty in $ENV_FILE" >&2; fi
done
if ! gcloud secrets describe BACKUP_TOKEN --project "$PROJECT_ID" >/dev/null 2>&1; then
  openssl rand -hex 32 | put_secret BACKUP_TOKEN
else
  echo "  BACKUP_TOKEN: exists, kept"
fi

if [ -n "${RUNTIME_SA:-}" ]; then
  for s in GEMINI_API_KEY MSSQL_SA_PASSWORD APP_DB_PASSWORD BACKUP_TOKEN; do
    gcloud secrets add-iam-policy-binding "$s" --project "$PROJECT_ID" \
      --member "serviceAccount:${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
      --role roles/secretmanager.secretAccessor >/dev/null
  done
  echo "Granted secretAccessor to ${RUNTIME_SA}"
fi
echo "Done. No value was printed."
