"""Apply db/migrations/*.sql in name order, each once, recorded in dbo.schema_migration.

  python3 db/migrate.py              list applied and pending migrations
  python3 db/migrate.py --apply 001  apply one pending migration (by number)

Each file runs in one transaction unless its first line is `-- migrate:no-transaction`.
Batches are split on lines holding only GO.
$(NAME) placeholders are filled from .env; only names listed in PLACEHOLDERS are allowed.
Connects as sa: this is an admin tool. The app never uses it.
"""
import argparse
import hashlib
import re
import secrets
import string
import sys
from pathlib import Path

from common import append_env, connect, setting

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
PLACEHOLDERS = {"APP_DB_PASSWORD"}
GO = re.compile(r"^\s*GO\s*;?\s*$", re.I | re.M)

TRACKING = """
IF OBJECT_ID(N'dbo.schema_migration') IS NULL
CREATE TABLE dbo.schema_migration (
    name       NVARCHAR(200) NOT NULL PRIMARY KEY,
    sha256     CHAR(64) NOT NULL,
    applied_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);"""



def file_digest(path):
    """SHA-256 of the file with Windows line endings (CRLF) read as LF, so a checkout that only
    converts line endings is not mistaken for an edit. Recorded digests were taken from LF files."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()

def new_app_password():
    """SQL Server policy: 8+ characters from at least three classes. No quotes."""
    alphabet = string.ascii_letters + string.digits + "-_."
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(28))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)):
            return pw


def fill(sql):
    def value(m):
        name = m[1]
        if name not in PLACEHOLDERS:
            sys.exit(f"Unknown placeholder $({name}).")
        v = setting(name)
        if not v and name == "APP_DB_PASSWORD":
            append_env("APP_DB_USER", "wh_app")
            append_env(name, new_app_password())
            print("Generated APP_DB_USER and APP_DB_PASSWORD in .env.")
            v = setting(name)
        if not v or "'" in v:
            sys.exit(f"{name} is missing from .env or contains a quote.")
        return v
    return re.sub(r"\$\((\w+)\)", value, sql)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--apply", metavar="NUMBER", help="apply this pending migration, e.g. 001")
    args = p.parse_args()

    files = sorted(MIGRATIONS.glob("*.sql"))
    conn = connect("admin")
    cur = conn.cursor()
    cur.execute(TRACKING)
    conn.commit()
    cur.execute("SELECT name, sha256 FROM dbo.schema_migration")
    applied = dict(cur.fetchall())

    for f in files:
        digest = file_digest(f)
        if f.name in applied and applied[f.name] != digest:
            sys.exit(f"{f.name} was changed after it was applied. Write a new migration instead.")
        print(f"{'applied' if f.name in applied else 'pending'}  {f.name}")

    if not args.apply:
        return
    match = [f for f in files if f.name.startswith(args.apply + "_")]
    if len(match) != 1:
        sys.exit(f"No single migration numbered {args.apply}.")
    f = match[0]
    if f.name in applied:
        sys.exit(f"{f.name} is already applied.")
    pending_before = [g.name for g in files if g.name < f.name and g.name not in applied]
    if pending_before:
        sys.exit(f"Apply these first: {pending_before}")

    raw = f.read_text(encoding="utf-8")
    one_transaction = not raw.lstrip().lower().startswith("-- migrate:no-transaction")
    batches = [b for b in GO.split(fill(raw)) if b.strip()]
    conn.autocommit(not one_transaction)
    try:
        for b in batches:
            cur.execute(b)
            while cur.nextset():
                pass
        conn.autocommit(False)
        cur.execute("INSERT dbo.schema_migration (name, sha256) VALUES (%s, %s)",
                    (f.name, file_digest(f)))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    print(f"Applied {f.name} ({len(batches)} batches).")


if __name__ == "__main__":
    main()
