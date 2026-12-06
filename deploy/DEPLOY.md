# Deploying to Google Cloud Run (one service, four containers)

```
Internet --HTTPS--> Cloud Run (ONE instance: min 1, max 1, gen2, about 2.6 vCPU and 5.8 GiB across the 4 containers, CPU always on)
                      ingress   Caddy :8080    /api /invoice /app.css -> backend ; everything else -> frontend
                      frontend  Next.js :3000  (sign-in, officer, manager, head-office pages)
                      backend   FastAPI :8000  (127.0.0.1 only), incl. the voice WebSocket /api/voice/ws
                      sqlserver SQL Server 2022 :1433 (127.0.0.1 only), database restored at start
```

**Why a fourth container (Caddy)?** Next.js `next start` can forward WebSockets for rewrites
(`web/node_modules/next/dist/server/lib/router-utils/proxy-request.js` sets `ws: true`), but it also sets
`changeOrigin: true`, so the backend sees `Host: 127.0.0.1:8000` while the browser's `Origin` is the public URL.
`origin_allowed()` in `app/voice_call.py` then fails its same-origin fallback. Next also applies a fixed 30 s
proxy timeout to normal requests (slow chat answers). Caddy keeps the real `Host`, upgrades WebSockets itself and
has no such timeout. It also guarantees the old FastAPI pages are never routed. I could not run any of this, so the
WebSocket path is **untested**: test a voice call by hand.

**Database:** the SQL Server image holds a verified backup (`backups/inventory_cloud_*.bak`, made with
`python3 db/backup.py cloud`). Cloud Run's disk is temporary, so on every restart or redeploy the database goes back
to that snapshot (or to the newest Cloud Storage backup, see step 8).

Set these in your shell once (your own values):
```bash
export PROJECT_ID=your-project-id
export REGION=asia-south1
export RUNTIME_SA=wh-runtime
export SERVICE=warehouse-app
```

## 0. Pre-flight (on your machine, local containers running): users, snapshot, proof it restores
Logins come from `.env` (never from code): `HEAD_OFFICE_PHONE/NAME/PASSWORD`, `MANAGER_DEFAULT_PASSWORD`,
`OFFICER_DEFAULT_PASSWORD`, and `USER_PASSWORD_<phone digits>` for one user. Only PBKDF2 hashes reach the database.
```bash
python3 db/sync_users.py                      # creates/updates the logins from .env (prints no password)
python3 db/table_counts.py > counts_local.txt # row count of every table, to compare after the restore test
python3 db/backup.py cloud                    # backups/inventory_cloud_<time>.bak (CHECKSUM + RESTORE VERIFYONLY); deploy.sh uses the newest
```
The cloud database IS this snapshot (users, warehouses, stock, orders, calls): anything not in the local database
when you run the backup is not in the cloud. Run `sync_users.py` BEFORE `backup.py`.

Prove the snapshot restores into the exact cloud image (optional, ~3 min; verified once: all 32 tables identical):
```bash
cp backups/$(ls backups | grep inventory_cloud_ | sort | tail -1) deploy/sqlserver/inventory.bak
docker build -t wh-sqlserver-verify deploy/sqlserver
docker run -d --name wh-verify -e MSSQL_SA_PASSWORD='Choose#Strong1' -e APP_DB_PASSWORD='ChooseStrong1x' -e BACKUP_TOKEN=$(openssl rand -hex 32) wh-sqlserver-verify
docker logs wh-verify 2>&1 | grep '\[restore\]'          # ... database ready
docker exec -e SQLCMDPASSWORD='Choose#Strong1' wh-verify /opt/mssql-tools18/bin/sqlcmd -S 127.0.0.1 -U sa -C -d inventory -h -1 -W -s ' ' \
  -Q "SET NOCOUNT ON; SELECT s.name+'.'+t.name, SUM(p.rows) FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.partitions p ON p.object_id=t.object_id AND p.index_id IN (0,1) GROUP BY s.name,t.name ORDER BY 1" \
  | awk '{printf "%-40s%s\n",$1,$2}' | diff counts_local.txt - && echo IDENTICAL
docker rm -f wh-verify; rm deploy/sqlserver/inventory.bak
```
Line endings: the deploy files must be LF (`.gitattributes` enforces it). A CRLF `restore.sh` stops the sqlserver container from starting.

## 1. Log in, project, APIs
```bash
gcloud auth login
gcloud config set project "$PROJECT_ID"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com storage.googleapis.com
```

## 2. Service accounts
```bash
gcloud iam service-accounts create "$RUNTIME_SA" --display-name "Warehouse app runtime"
# Cloud Build (new projects build as the default compute service account) must push images and write logs:
PN="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
for r in roles/artifactregistry.writer roles/logging.logWriter roles/storage.objectViewer; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member "serviceAccount:${PN}-compute@developer.gserviceaccount.com" --role "$r" >/dev/null
done
```

## 3. Secrets (reads your local .env on your machine; prints no values)
```bash
./deploy/make_secrets.sh          # GEMINI_API_KEY, MSSQL_SA_PASSWORD, APP_DB_PASSWORD from .env; BACKUP_TOKEN generated
```
Needs: gcloud logged in, `openssl`, and the three keys present in `.env`. With `RUNTIME_SA` exported (step above) it also
lets the runtime service account read the secrets. To rotate: edit `.env`, run it again, redeploy.

## 4. Build and deploy
```bash
./deploy/deploy.sh                # stages the snapshot, creates the PRIVATE Artifact Registry repo, builds 4 images, deploys
```
It prints the service URL. Images live only in the private repo (the script stops if the repo is ever public).
The service is publicly invokable (officers need it) unless you run with `ALLOW_PUBLIC=no`. If your organisation policy
forbids `allUsers`, the binding fails: ask an admin, or use `ALLOW_PUBLIC=no` and grant `roles/run.invoker` yourself.

## 5. Allow the voice WebSocket origin for the final URL, then redeploy
```bash
export VOICE_ALLOWED_ORIGINS="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
./deploy/deploy.sh deploy         # no rebuild: redeploys the last built images with the new variable
```
(Same-origin calls through Caddy are accepted anyway; this makes the setting explicit. Keep it exported for later deploys.)

## 6. Smoke checks and logins (read-only, create no order)
```bash
export SMOKE_PHONE=...  SMOKE_PASSWORD=...     # optional: a field officer, for the product-search check
./deploy/smoke_checks.sh
```
Then sign in once per page on the service URL: `/` (field officer), `/manager` (manager `500000NNNNN`, NNNNN = warehouse id), `/head-office`
(phone and passwords from your `.env`), and test the voice call by hand. The first start takes roughly 1-3 minutes (SQL Server restore).

## 7. Roll back
```bash
gcloud run revisions list --service "$SERVICE" --region "$REGION"
gcloud run services update-traffic "$SERVICE" --region "$REGION" --to-revisions REVISION_NAME=100
```
Old images stay in Artifact Registry. The instance of a rolled-back revision starts from the snapshot baked into **its**
image (or the newest Cloud Storage backup, if a bucket is set). To redeploy an older build:
`echo OLD_TAG > deploy/.last_tag && ./deploy/deploy.sh deploy`.

## 8. Keep orders across redeploys (optional)
```bash
export GCS_BACKUP_BUCKET="${PROJECT_ID}-warehouse-backups"
gcloud storage buckets create "gs://$GCS_BACKUP_BUCKET" --location "$REGION" \
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets add-iam-policy-binding "gs://$GCS_BACKUP_BUCKET" \
  --member "serviceAccount:${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role roles/storage.objectAdmin
./deploy/deploy.sh deploy         # now the service knows the bucket
./deploy/backup_to_gcs.sh         # back up the running database whenever you want (run it BEFORE any redeploy)
```
At every start the newest `backups/*.bak` in the bucket is restored if one exists, otherwise the baked-in snapshot.
Anything after your last backup is lost on restart. Keep `GCS_BACKUP_BUCKET` exported for later deploys, or the setting is cleared.

## 9. Stop the service
```bash
gcloud run services delete "$SERVICE" --region "$REGION"        # stops the instance charges; the database is gone
# or keep the service but let it scale to zero when idle (the next start still resets the database):
gcloud run services update "$SERVICE" --region "$REGION" --min-instances 0
```
A running instance (min 1, about 2.6 vCPU, 5.8 GiB, CPU always on) is billed all the time. Back up first (step 8) if you need the data.

## Security notes
- **PIN lockout is on**: 5 wrong passwords in a row lock a login for 15 minutes (`app.usp_record_pin_attempt`, migration 005, used by
  `_sign_in` in `app/service.py` for officers, managers and head office). It is stored in the database, so a restart clears lockouts too.
- **No debug endpoints**: FastAPI docs/OpenAPI/ReDoc are switched off (`app/main.py`); I found no debug route there.
- **Old port-8000 pages are not reachable**: the backend port 8000 is not exposed outside the instance (only Caddy's 8080 is), and Caddy forwards only `/api/*`, `/invoice/*`
  and `/app.css` to it, so the old static pages (`/planning`, `/manager.js`, `/app.js`) are never served from the backend.
  A chat link to `/planning` therefore shows the Next.js 404, as it already does locally.
- **SQL port never leaves the instance**: SQL Server listens on 127.0.0.1 (`MSSQL_IP_ADDRESS`), Cloud Run only exposes the ingress
  container's port 8080, and no VPC connector, Cloud SQL or published port is configured.
- **Floor price**: no data-returning code was changed; `app/cards.py` still blocks `floor_price`, and the smoke check looks for it in a reply.
- **Backup endpoint**: `POST /_ops/backup` is public but needs the 64-hex `BACKUP_TOKEN`; wrong tokens are delayed 1 s and refused.
- **Image contents**: the sqlserver image contains your inventory data (no passwords). Keep the repository private.
- SQL Server runs as the default (Developer) edition, like your local container; check Microsoft's licensing before production use.

## Limitations
- **The database resets to the image snapshot on every restart, redeploy, crash or revision change** unless you use `backup_to_gcs.sh`.
  Orders, approvals, PIN changes and lockouts made after the snapshot are lost. Sessions are in memory, so everyone is signed out too.
- Exactly one instance: no scaling, and a short outage while it restarts or redeploys.
- Not verified: Cloud Run accepting these per-container CPU/memory values and startup dependencies, the Caddy WebSocket path, the
  SQL Server restore on Cloud Run's in-memory disk, and the Cloud Build permissions in your project.
