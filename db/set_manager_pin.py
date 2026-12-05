"""Set the PIN of a TEST warehouse manager login (approval page). Hidden prompt; only the hash is
stored. Phones are +9150000NNNNN, NNNNN = warehouse id (GJ-Dahod = 12 -> 5000000012).

  python3 db/set_manager_pin.py --list                 managers, phones and whether a PIN is set
  python3 db/set_manager_pin.py --warehouse 12         set the PIN for GJ-Dahod's manager
  python3 db/set_manager_pin.py --phone 5000000012
"""
import argparse
import getpass
import sys

from common import connect, hash_pin, normalize_phone


def main():
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--phone")
    g.add_argument("--warehouse", type=int)
    g.add_argument("--list", action="store_true")
    args = p.parse_args()
    conn = connect("admin")
    cur = conn.cursor()
    if args.list:
        cur.execute("SELECT w.warehouse_id, w.name, u.name, u.phone, CASE WHEN u.pin_hash IS NULL THEN 'no' ELSE 'yes' END "
                    "FROM dbo.warehouse w JOIN dbo.app_user u ON u.user_id = w.incharge_user_id ORDER BY w.warehouse_id")
        for wid, wname, uname, phone, pin in cur.fetchall():
            print(f"{wid:>3}  {wname:<32} {phone}  PIN set: {pin:<3}  {uname}")
        return
    if args.warehouse:
        cur.execute("SELECT u.user_id, u.name, u.phone FROM dbo.warehouse w JOIN dbo.app_user u "
                    "ON u.user_id = w.incharge_user_id WHERE w.warehouse_id = %s AND u.role = 'warehouse_manager'",
                    (args.warehouse,))
    else:
        phone = normalize_phone(args.phone)
        if not phone:
            sys.exit("Not a 10-digit phone number.")
        cur.execute("SELECT user_id, name, phone FROM dbo.app_user WHERE phone = %s AND role = 'warehouse_manager'",
                    (phone,))
    row = cur.fetchone()
    if not row:
        sys.exit("No warehouse manager login found.")
    user_id, name, phone = row
    print(f"Setting the PIN for {name} ({phone}; sign in with {phone[3:]}). Use 6 digits.")
    pin = getpass.getpass("New PIN: ")
    if not (len(pin) == 6 and pin.isdigit()) or len(set(pin)) == 1 or pin in "0123456789" or pin in "9876543210":
        sys.exit("Use 6 digits, not all one digit or a simple sequence. Nothing changed.")
    if getpass.getpass("Repeat PIN: ") != pin:
        sys.exit("The PINs did not match. Nothing changed.")
    digest, salt, iterations = hash_pin(pin)
    del pin
    cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (user_id, digest, salt, iterations))
    conn.commit()
    print("PIN set.")


if __name__ == "__main__":
    main()
