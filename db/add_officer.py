"""Create a real (non-TEST) field officer.

  python3 db/add_officer.py --name "Full Name" --phone 98xxxxxxxx --warehouse-id 12            preview
  python3 db/add_officer.py --name "Full Name" --phone 98xxxxxxxx --warehouse-id 12 --apply    create

The officer has no PIN until they run db/set_officer_pin.py themselves.
"""
import argparse
import sys

from common import connect, normalize_phone


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--name", required=True)
    p.add_argument("--phone", required=True)
    p.add_argument("--warehouse-id", required=True, type=int)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()

    name = " ".join(args.name.split())
    if not name or len(name) > 150:
        sys.exit("Name must be 1 to 150 characters.")
    if name.upper().startswith("TEST"):
        sys.exit("A real officer's name must not start with TEST.")
    phone = normalize_phone(args.phone)
    if not phone:
        sys.exit("Not an Indian mobile number.")

    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT name, district, state, is_active FROM dbo.warehouse WHERE warehouse_id = %s",
                (args.warehouse_id,))
    wh = cur.fetchone()
    if not wh or not wh[3]:
        sys.exit(f"No active warehouse {args.warehouse_id}.")
    cur.execute("SELECT user_id, name FROM dbo.app_user WHERE phone = %s", (phone,))
    if (existing := cur.fetchone()):
        sys.exit(f"Phone {phone} already belongs to user {existing[0]} ({existing[1]}).")

    print(f"Officer: {name}, {phone}, home warehouse {args.warehouse_id} {wh[0]} ({wh[1]}, {wh[2]}), not TEST")
    if not args.apply:
        conn.rollback()
        print("Preview only. Run again with --apply to create.")
        return
    cur.execute("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) "
                "OUTPUT inserted.user_id VALUES (%s, %s, 'field_officer', %s, 0)",
                (name, phone, args.warehouse_id))
    user_id = cur.fetchone()[0]
    conn.commit()
    conn.close()
    print(f"Created user {user_id}. Set the PIN with: python3 db/set_officer_pin.py --phone {phone}")


if __name__ == "__main__":
    main()
