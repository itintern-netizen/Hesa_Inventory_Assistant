"""Create login users and set their PASSWORDS in one go (no hidden prompt per user).

  python3 db/seed_users.py --password 'Secret@123' --officer 6363278880 --officer 8618364380 --warehouse-id 12
  python3 db/seed_users.py --password 'Secret@123' --manager-warehouse 12      TEST manager of GJ-Dahod

Safe to re-run: users that exist are kept, only the password is (re)set. The password may also
come from the SEED_PASSWORD environment variable, or a hidden prompt if neither is given.
Needs 6 to 128 characters. Only its PBKDF2 hash is stored; it is never printed or logged.
Officers are real (non-TEST) field officers; --officer NAME=PHONE gives them a name.
"""
import argparse
import getpass
import os
import sys

from common import connect, hash_pin, normalize_phone


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--password")
    p.add_argument("--officer", action="append", default=[], metavar="[NAME=]PHONE")
    p.add_argument("--warehouse-id", type=int, default=12, help="home warehouse of new officers (12 = GJ-Dahod)")
    p.add_argument("--manager-warehouse", action="append", type=int, default=[],
                   help="set the password of this warehouse's manager login")
    args = p.parse_args()

    password = args.password or os.environ.get("SEED_PASSWORD") or getpass.getpass("Password: ")
    if not (6 <= len(password) <= 128):
        sys.exit("The password must be 6 to 128 characters. Nothing changed.")

    conn = connect("admin")
    cur = conn.cursor()
    targets = []   # (user_id, label)

    for item in args.officer:
        name, _, phone_text = item.rpartition("=")
        phone = normalize_phone(phone_text)
        if not phone:
            sys.exit(f"Not an Indian mobile number: {phone_text}")
        name = " ".join((name or f"Officer {phone[-10:]}").split())
        if name.upper().startswith("TEST"):
            sys.exit("A real officer's name must not start with TEST.")
        cur.execute("SELECT user_id, role FROM dbo.app_user WHERE phone = %s", (phone,))
        row = cur.fetchone()
        if row:
            if row[1] != "field_officer":
                sys.exit(f"{phone} already exists with role {row[1]}.")
            uid, state = row[0], "kept"
        else:
            cur.execute("SELECT 1 FROM dbo.warehouse WHERE warehouse_id = %s AND is_active = 1", (args.warehouse_id,))
            if not cur.fetchone():
                sys.exit(f"No active warehouse {args.warehouse_id}.")
            cur.execute("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) "
                        "OUTPUT inserted.user_id VALUES (%s, %s, 'field_officer', %s, 0)",
                        (name, phone, args.warehouse_id))
            uid, state = cur.fetchone()[0], f"created at warehouse {args.warehouse_id}"
        targets.append((uid, f"field officer {phone} ({state})"))

    for wid in args.manager_warehouse:
        cur.execute("SELECT u.user_id, u.phone FROM dbo.warehouse w JOIN dbo.app_user u "
                    "ON u.user_id = w.incharge_user_id WHERE w.warehouse_id = %s AND u.role = 'warehouse_manager'", (wid,))
        row = cur.fetchone()
        if not row:
            sys.exit(f"Warehouse {wid} has no manager login.")
        targets.append((row[0], f"warehouse manager {row[1]} (warehouse {wid})"))

    if not targets:
        sys.exit("Nothing to do: give --officer and/or --manager-warehouse.")
    for uid, label in targets:
        digest, salt, iterations = hash_pin(password)   # same PBKDF2 hash, now over any password
        cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (uid, digest, salt, iterations))
        print(f"password set: {label}")
    conn.commit()
    conn.close()


if __name__ == "__main__":
    main()
