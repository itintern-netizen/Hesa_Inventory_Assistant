"""Set or change a real officer's PIN. The PIN is typed at a hidden prompt, never echoed,
printed, logged or saved anywhere; only its PBKDF2 hash goes to the database.

  python3 db/set_officer_pin.py --phone 98xxxxxxxx

TEST officers' PINs are managed by db/set_test_pins.py instead.
"""
import argparse
import getpass
import sys

from common import connect, hash_pin, normalize_phone


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phone", required=True)
    args = p.parse_args()
    phone = normalize_phone(args.phone)
    if not phone:
        sys.exit("Not an Indian mobile number.")

    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT user_id, name, is_test, is_active FROM dbo.app_user WHERE phone = %s", (phone,))
    row = cur.fetchone()
    if not row:
        sys.exit(f"No officer with phone {phone}.")
    user_id, name, is_test, is_active = row
    if is_test:
        sys.exit("This is a TEST officer; use db/set_test_pins.py.")
    if not is_active:
        sys.exit("This officer is not active.")

    print(f"Setting the PIN for {name} ({phone}). Use 6 digits.")
    pin = getpass.getpass("New PIN: ")
    if not (len(pin) == 6 and pin.isdigit()):
        sys.exit("The PIN must be exactly 6 digits. Nothing changed.")
    if len(set(pin)) == 1 or pin in "0123456789" or pin in "9876543210":
        sys.exit("Choose a PIN that is not all one digit or a simple sequence. Nothing changed.")
    if getpass.getpass("Repeat PIN: ") != pin:
        sys.exit("The PINs did not match. Nothing changed.")

    digest, salt, iterations = hash_pin(pin)
    del pin
    cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (user_id, digest, salt, iterations))
    conn.commit()
    conn.close()
    print("PIN set. Failed-attempt count and any lock were cleared.")


if __name__ == "__main__":
    main()
