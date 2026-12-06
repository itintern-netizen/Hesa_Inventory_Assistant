"""Small ops server inside the SQL Server container (port 8081).

  GET  /healthz  200 only if the inventory database is online (Cloud Run startup probe).
  POST /backup   header X-Backup-Token must equal BACKUP_TOKEN. BACKUP DATABASE, verify, upload to
                 gs://$GCS_BACKUP_BUCKET/backups/inventory_<UTC time>.bak, delete the local file.
Only Caddy's /_ops/backup route reaches /backup from outside; SQL Server itself is never exposed.

  python3 ops_server.py fetch-latest PATH   download the newest backups/*.bak to PATH (exit 1 if none).
"""
import datetime as dt
import hmac
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SQLCMD = "/opt/mssql-tools18/bin/sqlcmd"
BUCKET = os.environ.get("GCS_BACKUP_BUCKET", "").strip()
TOKEN = os.environ.get("BACKUP_TOKEN", "")
PREFIX = "backups/"
LOCK = threading.Lock()


def sql(query, timeout=600):
    env = dict(os.environ, SQLCMDPASSWORD=os.environ["MSSQL_SA_PASSWORD"])
    r = subprocess.run([SQLCMD, "-S", "127.0.0.1", "-U", "sa", "-C", "-b", "-h", "-1", "-W", "-Q", query],
                       env=env, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("sqlcmd failed: " + r.stdout.strip()[-300:])
    return r.stdout.strip()


def gcs_token():
    req = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)["access_token"]


def fetch_latest(dest):
    if not BUCKET:
        return 1
    try:
        auth = {"Authorization": "Bearer " + gcs_token()}
        names, page = [], ""
        while True:
            url = (f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o?prefix={PREFIX}"
                   f"&fields=items(name),nextPageToken" + (f"&pageToken={page}" if page else ""))
            with urllib.request.urlopen(urllib.request.Request(url, headers=auth), timeout=30) as r:
                data = json.load(r)
            names += [i["name"] for i in data.get("items", []) if i["name"].endswith(".bak")]
            page = data.get("nextPageToken")
            if not page:
                break
        if not names:
            return 1
        newest = sorted(names)[-1]          # names carry a UTC timestamp, so the last one is the newest
        url = f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o/{urllib.parse.quote(newest, safe='')}?alt=media"
        with urllib.request.urlopen(urllib.request.Request(url, headers=auth), timeout=600) as r, open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        print(f"[restore] downloaded gs://{BUCKET}/{newest}", flush=True)
        return 0
    except Exception as e:                  # any failure: fall back to the baked-in backup
        print(f"[restore] GCS restore skipped: {type(e).__name__}: {e}", flush=True)
        return 1


def backup():
    if not BUCKET:
        raise RuntimeError("GCS_BACKUP_BUCKET is not set")
    name = f"inventory_{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}.bak"
    path = f"/var/opt/mssql/data/{name}"
    try:
        sql(f"BACKUP DATABASE inventory TO DISK = N'{path}' WITH COPY_ONLY, INIT, CHECKSUM")
        sql(f"RESTORE VERIFYONLY FROM DISK = N'{path}' WITH CHECKSUM")
        url = (f"https://storage.googleapis.com/upload/storage/v1/b/{BUCKET}/o?uploadType=media"
               f"&name={urllib.parse.quote(PREFIX + name, safe='')}")
        with open(path, "rb") as f:
            req = urllib.request.Request(url, data=f, method="POST", headers={
                "Authorization": "Bearer " + gcs_token(), "Content-Type": "application/octet-stream",
                "Content-Length": str(os.path.getsize(path))})
            urllib.request.urlopen(req, timeout=900).read()
        return f"gs://{BUCKET}/{PREFIX}{name}", os.path.getsize(path)
    finally:
        if os.path.exists(path):
            os.remove(path)


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, text):
        body = (text + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/healthz":
            return self.reply(404, "not found")
        try:
            ok = sql("SET NOCOUNT ON; SELECT state_desc FROM sys.databases WHERE name = N'inventory'", 8) == "ONLINE"
        except Exception:
            ok = False
        self.reply(200 if ok else 503, "ok" if ok else "not ready")

    def do_POST(self):
        if self.path != "/backup":
            return self.reply(404, "not found")
        given = self.headers.get("X-Backup-Token", "")
        if not TOKEN or not hmac.compare_digest(given.encode(), TOKEN.encode()):
            time.sleep(1)                   # slow down guessing
            return self.reply(403, "forbidden")
        if not LOCK.acquire(blocking=False):
            return self.reply(409, "a backup is already running")
        try:
            where, size = backup()
            self.reply(200, f"backup verified and uploaded: {where} ({size:,} bytes)")
        except Exception as e:
            self.reply(500, f"backup failed: {type(e).__name__}")
            print(f"[backup] failed: {e}", flush=True)
        finally:
            LOCK.release()

    def log_message(self, fmt, *args):      # no request lines (they could hold tokens in other setups)
        pass


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "fetch-latest":
        sys.exit(fetch_latest(sys.argv[2]))
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
