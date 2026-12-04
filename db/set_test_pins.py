"""Give each TEST officer without a PIN a random 6-digit PIN.

The PIN is written to .env as TEST_PIN_<phone digits> and never printed.
Only the PBKDF2 hash goes to the database. Real officers are never touched.

  python3 db/set_test_pins.py
"""
import re
import secrets

from common import append_env, connect, hash_pin, read_env


def main():
    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT user_id, name, phone FROM dbo.app_user "
                "WHERE is_test = 1 AND pin_hash IS NULL ORDER BY user_id")
    officers = cur.fetchall()
    env = read_env()
    for user_id, name, phone in officers:
        key = "TEST_PIN_" + re.sub(r"\D", "", phone)
        pin = env.get(key) or f"{secrets.randbelow(10**6):06d}"
        digest, salt, iterations = hash_pin(pin)
        cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s",
                    (user_id, digest, salt, iterations))
        conn.commit()
        if key not in env:
            append_env(key, pin)
        print(f"PIN set for {name} (stored in .env as {key})")
    if not officers:
        print("Every TEST officer already has a PIN.")
    conn.close()


if __name__ == "__main__":
    main()
