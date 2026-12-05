"""Back up the inventory database and verify the backup, before a migration.

  python3 db/backup.py pre014

Writes backups/inventory_<label>_<UTC time>.bak (copied out of the container) after
RESTORE VERIFYONLY ... WITH CHECKSUM succeeds.
"""
import datetime as dt
import subprocess
import sys
from pathlib import Path

from common import connect

CONTAINER = "warehouse-sqlserver"
BACKUPS = Path(__file__).resolve().parent.parent / "backups"


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isalnum():
        sys.exit("Usage: backup.py LABEL (letters and digits)")
    name = f"inventory_{sys.argv[1]}_{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}.bak"
    inside = f"/var/opt/mssql/data/{name}"
    conn = connect(autocommit=True)
    cur = conn.cursor()
    cur.execute(f"BACKUP DATABASE inventory TO DISK = N'{inside}' WITH COPY_ONLY, INIT, CHECKSUM")
    while cur.nextset():
        pass
    cur.execute(f"RESTORE VERIFYONLY FROM DISK = N'{inside}' WITH CHECKSUM")
    while cur.nextset():
        pass
    conn.close()
    subprocess.run(["docker", "cp", f"{CONTAINER}:{inside}", str(BACKUPS / name)], check=True)
    subprocess.run(["docker", "exec", "-u", "0", CONTAINER, "rm", inside], check=True)
    print(f"Backup verified: backups/{name} ({(BACKUPS / name).stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
