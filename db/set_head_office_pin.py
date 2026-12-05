"""Create a head office login, or set its PIN (web app /head-office). Hidden prompt; only the hash
is stored. Run it as an admin (connects as sa, like set_manager_pin.py).

  python3 db/set_head_office_pin.py --list
  python3 db/set_head_office_pin.py --phone 9XXXXXXXXX --name "Full name"   create the login, then set its PIN
  python3 db/set_head_office_pin.py --phone 9XXXXXXXXX                      set a new PIN for an existing login

Sign in on /head-office with the 10-digit phone and the PIN. A phone already used by an officer or
manager is refused: one phone, one login.
"""
import argparse
import getpass
import sys

from common import connect, hash_pin, normalize_phone


def ask_pin():
    pin = getpass.getpass("New PIN (6 digits): ")
    if not (len(pin) == 6 and pin.isdigit()) or len(set(pin)) == 1 or pin in "0123456789" or pin in "9876543210":
        sys.exit("Use 6 digits, not all one digit or a simple sequence. Nothing changed.")
    if getpass.getpass("Repeat PIN: ") != pin:
        sys.exit("The PINs did not match. Nothing changed.")
    return pin


def main():
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--phone")
    g.add_argument("--list", action="store_true")
    p.add_argument("--name", help="only when creating the login")
    args = p.parse_args()
    conn = connect("admin")
    cur = conn.cursor()
    if args.list:
        cur.execute("SELECT name, phone, CASE WHEN pin_hash IS NULL THEN 'no' ELSE 'yes' END, is_active "
                    "FROM dbo.app_user WHERE role = 'head_office' ORDER BY user_id")
        rows = cur.fetchall()
        for name, phone, pin, active in rows:
            print(f"{phone}  PIN set: {pin:<3}  {'active' if active else 'inactive'}  {name}")
        if not rows:
            print("No head office login yet.")
        return
    phone = normalize_phone(args.phone)
    if not phone:
        sys.exit("Not a 10-digit phone number.")
    cur.execute("SELECT user_id, name, role FROM dbo.app_user WHERE phone = %s", (phone,))
    row = cur.fetchone()
    if row and row[2] != "head_office":
        sys.exit(f"This phone already belongs to a {row[2].replace('_', ' ')} login. Use another phone. Nothing changed.")
    if not row and not (args.name and args.name.strip()):
        sys.exit("No head office login with this phone. Add --name \"Full name\" to create one.")
    name = row[1] if row else args.name.strip()[:150]
    print(f"{'Setting the PIN for' if row else 'Creating the head office login for'} {name} ({phone}; sign in with {phone[3:]}).")
    pin = ask_pin()
    digest, salt, iterations = hash_pin(pin)
    del pin
    if row:
        user_id = row[0]
    else:
        cur.execute("INSERT dbo.app_user (name, phone, role, is_test) OUTPUT inserted.user_id VALUES (%s, %s, 'head_office', 0)",
                    (name, phone))
        user_id = cur.fetchone()[0]
    cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (user_id, digest, salt, iterations))
    conn.commit()
    print("Done. Sign in at /head-office.")


if __name__ == "__main__":
    main()
