"""Make logins from environment settings (.env locally, or the process environment). Nothing is
hard-coded: phones and passwords come only from these variables; the database stores PBKDF2 hashes.

  HEAD_OFFICE_PHONE=9XXXXXXXXX        head office login (created if missing)
  HEAD_OFFICE_NAME=Head Office        optional, used only when creating
  HEAD_OFFICE_PASSWORD=...            6 to 128 characters
  USER_PASSWORD_<phone digits>=...    password of one existing user, e.g. USER_PASSWORD_915000000012 (wins over the defaults)
  MANAGER_DEFAULT_PASSWORD=...        password for every active warehouse manager without its own USER_PASSWORD_
  OFFICER_DEFAULT_PASSWORD=...        same for every active, non-TEST field officer

  python3 db/sync_users.py            safe to re-run; prints only who was set, never a password
  docker compose --profile tools run --rm tools python db/sync_users.py
"""
import os
import re
import sys

from common import connect, hash_pin, normalize_phone, read_env


def main():
    env = {**read_env(), **os.environ}
    conn = connect("admin")
    cur = conn.cursor()
    done = skipped = 0

    def set_password(user_id, label, password):
        nonlocal done
        digest, salt, iterations = hash_pin(password)
        cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (user_id, digest, salt, iterations))
        print(f"password set: {label}")
        done += 1

    ho_phone = normalize_phone(env.get("HEAD_OFFICE_PHONE", ""))
    ho_password = env.get("HEAD_OFFICE_PASSWORD", "")
    if env.get("HEAD_OFFICE_PHONE") or ho_password:
        if not ho_phone or not (6 <= len(ho_password) <= 128):
            sys.exit("HEAD_OFFICE_PHONE must be a 10-digit mobile and HEAD_OFFICE_PASSWORD 6 to 128 characters. Nothing changed.")
        cur.execute("SELECT user_id, role FROM dbo.app_user WHERE phone = %s", (ho_phone,))
        row = cur.fetchone()
        if row and row[1] != "head_office":
            sys.exit(f"{ho_phone} already belongs to a {row[1].replace('_', ' ')}. Use another HEAD_OFFICE_PHONE. Nothing changed.")
        if row:
            uid = row[0]
        else:
            name = (env.get("HEAD_OFFICE_NAME") or "Head Office").strip()[:150]
            cur.execute("INSERT dbo.app_user (name, phone, role, is_test) OUTPUT inserted.user_id "
                        "VALUES (%s, %s, 'head_office', 0)", (name, ho_phone))
            uid = cur.fetchone()[0]
        set_password(uid, f"head office {ho_phone}", ho_password)

    for key, password in env.items():
        m = re.fullmatch(r"USER_PASSWORD_(\d+)", key)
        if not m:
            continue
        phone = normalize_phone(m.group(1))
        cur.execute("SELECT user_id, role FROM dbo.app_user WHERE phone = %s", (phone,)) if phone else None
        row = cur.fetchone() if phone else None
        if not row or not (6 <= len(password) <= 128):
            print(f"skipped {key}: no such user or password not 6 to 128 characters")
            skipped += 1
            continue
        set_password(row[0], f"{row[1].replace('_', ' ')} {phone}", password)

    own = {re.fullmatch(r"USER_PASSWORD_(\d+)", k).group(1) for k in env if re.fullmatch(r"USER_PASSWORD_(\d+)", k)}
    for role, key, extra in (("warehouse_manager", "MANAGER_DEFAULT_PASSWORD", ""),
                             ("field_officer", "OFFICER_DEFAULT_PASSWORD", " AND is_test = 0")):
        password = env.get(key, "")
        if not password:
            continue
        if not (6 <= len(password) <= 128):
            sys.exit(f"{key} must be 6 to 128 characters. Nothing changed.")
        cur.execute("SELECT user_id, phone FROM dbo.app_user WHERE role = %s AND is_active = 1" + extra, (role,))
        n = 0
        for uid, phone in cur.fetchall():
            if phone.lstrip("+") in own:
                continue
            digest, salt, iterations = hash_pin(password)
            cur.execute("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (uid, digest, salt, iterations))
            n += 1
        print(f"password set: {n} {role.replace('_', ' ')}(s) from {key}")
        done += n

    conn.commit()
    conn.close()
    print(f"{done} set, {skipped} skipped.")


if __name__ == "__main__":
    main()
