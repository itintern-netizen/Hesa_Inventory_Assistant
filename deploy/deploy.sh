#!/usr/bin/env bash
# Build the four images with Cloud Build, push them to a PRIVATE Artifact Registry repo, deploy the Cloud Run service.
#
#   export PROJECT_ID=my-project REGION=asia-south1
#   ./deploy/deploy.sh            build + deploy        (same as: all)
#   ./deploy/deploy.sh build      build and push only
#   ./deploy/deploy.sh deploy     deploy the images of the last build again (e.g. after changing VOICE_ALLOWED_ORIGINS)
#
# Required variables (you set them): PROJECT_ID, REGION
# Optional: SERVICE (warehouse-app)  AR_REPO (warehouse)  RUNTIME_SA (wh-runtime, the service account name)
#           GCS_BACKUP_BUCKET (empty: no restore from Cloud Storage)  VOICE_ALLOWED_ORIGINS (empty until you know the URL)
#           ALLOW_PUBLIC (yes: anyone with the link can open the app; no: only IAM users with run.invoker)
#           INLINE_SECRETS (no: Secret Manager; yes: put the secrets in the service settings from your local .env - only when
#           the runtime account cannot read Secret Manager; anyone with view access to the project can then read them)
#           RUNTIME_SA_EMAIL (full service account e-mail; overrides RUNTIME_SA)
#           TAG (default: UTC timestamp)
set -euo pipefail
cd "$(dirname "$0")/.."

: "${PROJECT_ID:?set PROJECT_ID, e.g. export PROJECT_ID=my-project}"
: "${REGION:?set REGION, e.g. export REGION=asia-south1}"
SERVICE="${SERVICE:-warehouse-app}"
AR_REPO="${AR_REPO:-warehouse}"
RUNTIME_SA="${RUNTIME_SA:-wh-runtime}"
GCS_BACKUP_BUCKET="${GCS_BACKUP_BUCKET:-}"
VOICE_ALLOWED_ORIGINS="${VOICE_ALLOWED_ORIGINS:-}"
ALLOW_PUBLIC="${ALLOW_PUBLIC:-yes}"
REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"
SA="${RUNTIME_SA_EMAIL:-${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com}"   # RUNTIME_SA_EMAIL: full e-mail, e.g. the default compute account
STATE=deploy/.last_tag
mode="${1:-all}"

build() {
  # 1. Stage the newest verified "cloud" backup into the SQL Server image context.
  bak="$(ls -1 backups/inventory_cloud_*.bak 2>/dev/null | sort | tail -n 1 || true)"
  [ -n "$bak" ] || { echo "No backups/inventory_cloud_*.bak. Run: python3 db/backup.py cloud" >&2; exit 1; }
  cp "$bak" deploy/sqlserver/inventory.bak
  echo "Database snapshot baked into the image: $bak"

  # 2. Private Artifact Registry repository (created if missing; never opened to allUsers).
  if ! gcloud artifacts repositories describe "$AR_REPO" --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; then
    gcloud artifacts repositories create "$AR_REPO" --repository-format=docker --location "$REGION" \
      --project "$PROJECT_ID" --description "Warehouse app images (private; the sqlserver image contains data)"
  fi
  if gcloud artifacts repositories get-iam-policy "$AR_REPO" --location "$REGION" --project "$PROJECT_ID" 2>/dev/null \
      | grep -q -E "allUsers|allAuthenticatedUsers"; then
    echo "Refusing to continue: repository $AR_REPO is public. The sqlserver image contains your data." >&2
    exit 1
  fi

  # 3. Build and push the four images.
  TAG="${TAG:-$(date -u +%Y%m%d-%H%M%S)}"
  gcloud builds submit . --project "$PROJECT_ID" --region "$REGION" \
    --config deploy/cloudbuild.yaml --substitutions "_REPO=${REPO},_TAG=${TAG}"
  echo "$TAG" > "$STATE"
  rm -f deploy/sqlserver/inventory.bak
  echo "Built and pushed tag $TAG to $REPO"
}

deploy() {
  [ -f "$STATE" ] || { echo "No build yet. Run: ./deploy/deploy.sh build" >&2; exit 1; }
  TAG="$(cat "$STATE")"
  out="$(mktemp)"
  sed -e "s|__SERVICE__|${SERVICE}|g" -e "s|__REGION__|${REGION}|g" -e "s|__REPO__|${REPO}|g" \
      -e "s|__TAG__|${TAG}|g" -e "s|__SA__|${SA}|g" -e "s|__BUCKET__|${GCS_BACKUP_BUCKET}|g" \
      -e "s|__ORIGINS__|${VOICE_ALLOWED_ORIGINS}|g" deploy/cloudrun.yaml > "$out"
  if [ "${INLINE_SECRETS:-no}" = "yes" ]; then
    echo "INLINE_SECRETS=yes: secrets go into the service settings (rotate them once Secret Manager access works)." >&2
    BACKUP_TOKEN_VALUE="$(gcloud secrets versions access latest --secret BACKUP_TOKEN --project "$PROJECT_ID" 2>/dev/null || openssl rand -hex 32)" \
      python3 - "$out" <<'PY'
import json, os, re, sys
path = sys.argv[1]
env = {}
for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip("\"'")
env["BACKUP_TOKEN"] = os.environ["BACKUP_TOKEN_VALUE"].strip()
text = open(path, encoding="utf-8").read()
def sub(m):
    name = m.group(1)
    if not env.get(name):
        sys.exit(f"{name} is missing in .env")
    return f"- {{name: {name}, value: {json.dumps(env[name])}}}"
text = re.sub(r"- name: (\w+)\n\s+valueFrom: \{secretKeyRef: \{name: \w+, key: latest\}\}", sub, text)
open(path, "w", encoding="utf-8").write(text)
PY
  fi
  gcloud run services replace "$out" --project "$PROJECT_ID" --region "$REGION"
  rm -f "$out"
  if [ "$ALLOW_PUBLIC" = "yes" ]; then
    gcloud run services add-iam-policy-binding "$SERVICE" --project "$PROJECT_ID" --region "$REGION" \
      --member=allUsers --role=roles/run.invoker >/dev/null
  fi
  url="$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)')"
  echo "Deployed tag $TAG. URL: $url"
  if [ -z "$VOICE_ALLOWED_ORIGINS" ]; then
    echo "Next: export VOICE_ALLOWED_ORIGINS=$url   then   ./deploy/deploy.sh deploy"
  fi
}

case "$mode" in
  all) build; deploy ;;
  build) build ;;
  deploy) deploy ;;
  *) echo "Usage: $0 [all|build|deploy]" >&2; exit 2 ;;
esac
