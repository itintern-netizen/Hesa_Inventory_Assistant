"""Step 1 check. Runs as the restricted app login, then reports coordinates as admin.

  python3 db/check_step1.py
"""
import re
import sys

import pymssql

from common import connect, read_env, verify_pin

TEST_PHONES = ["+910000000001", "+910000000002", "+910000000003"]
failures = []


def check(ok, message):
    print(("PASS " if ok else "FAIL ") + message)
    if not ok:
        failures.append(message)


def main():
    env = read_env()
    app = connect("app", autocommit=True)
    cur = app.cursor(as_dict=True)

    for phone in TEST_PHONES:
        cur.execute("EXEC app.usp_resolve_officer %s", (phone,))
        rows = cur.fetchall()
        check(len(rows) == 1 and rows[0]["home_warehouse_id"] is not None,
              f"{phone} resolves to a home warehouse")
        if rows:
            r = rows[0]
            print(f"     TEST officer: {r['name']} -> {r['home_warehouse']} ({r['state']}), "
                  f"coords {r['latitude']}, {r['longitude']} [{r['coord_source']}]")
            pin = env.get("TEST_PIN_" + re.sub(r"\D", "", phone))
            check(pin is not None and r["pin_hash"] is not None
                  and verify_pin(pin, r["pin_hash"], r["pin_salt"], r["pin_iterations"]),
                  f"{phone} PIN from .env matches the stored hash")

    cur.execute("EXEC app.usp_resolve_officer %s", ("+910000000099",))
    check(cur.fetchall() == [], "unknown phone returns no row")

    for sql, what in [("SELECT TOP 1 * FROM dbo.warehouse", "read a table"),
                      ("EXEC dbo.usp_set_officer_pin 1, 0x00, 0x00, 1", "run an admin procedure"),
                      ("UPDATE dbo.app_user SET is_active = 1 WHERE 1 = 0", "write a table")]:
        try:
            cur.execute(sql)
            denied = False
        except pymssql.Error as e:
            denied = "permission was denied" in str(e).lower()
        check(denied, f"app login cannot {what}")
    app.close()

    admin = connect("admin")
    cur = admin.cursor()
    cur.execute("SELECT COUNT(*), SUM(CASE WHEN latitude IS NULL THEN 1 ELSE 0 END) FROM dbo.warehouse")
    total, missing = cur.fetchone()
    print(f"     warehouses with coordinates: {total - missing} of {total}")
    cur.execute("SELECT name, state, pincode FROM dbo.warehouse WHERE latitude IS NULL ORDER BY state, name")
    for r in cur.fetchall():
        print("     not placed:", r)
    cur.execute("SELECT name, base_charge, per_km, road_factor FROM dbo.delivery_rate "
                "WHERE valid_to IS NULL")
    print("     current delivery rate:", cur.fetchall())
    admin.close()

    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
