"""Policy settings for the agents (dbo.policy_rule). Admin tool: connects as sa.
Changes take effect on the next chat message; no code change or restart.

  python3 db/policy.py list                              every setting, "not configured" when unset
  python3 db/policy.py set max_delivery_km 250 --reason "accounts team, 2026-12-05"
  python3 db/policy.py set enabled_states GJ,MP,TG
  python3 db/policy.py set approval_limit_rs 50000
  python3 db/policy.py set allow_interstate_transfer false
  python3 db/policy.py set min_order_qty --unset         clear an optional setting
  python3 db/policy.py history [KEY]                     change history, newest first

Validation is done in the database (dbo.usp_policy_set), so it applies however the change is made.
The app login (wh_app) can read the settings but cannot change them.
"""
import argparse
import getpass
import sys

from common import connect


def show_list(cur):
    cur.execute("SELECT rule_key, rule_value, value_type, is_required, description, updated_at, updated_by "
                "FROM dbo.policy_rule ORDER BY is_required DESC, rule_key")
    rows = cur.fetchall()
    w = max(len(r["rule_key"]) for r in rows)
    for r in rows:
        value = r["rule_value"] if r["rule_value"] is not None else "not configured"
        req = "required" if r["is_required"] else "optional"
        print(f"{r['rule_key']:<{w}}  {value:<16} {r['value_type']:<10} {req:<8}  "
              f"changed {r['updated_at']:%Y-%m-%d %H:%M} UTC by {r['updated_by']}")
        print(f"{'':<{w}}  {r['description']}")
    cur.execute("SELECT state_code, state_name FROM dbo.state_code ORDER BY state_code")
    print("\nState codes: " + ", ".join(f"{r['state_code']} = {r['state_name']}" for r in cur.fetchall()))


def show_history(cur, key):
    sql = ("SELECT TOP (50) changed_at, rule_key, old_value, new_value, changed_by, reason "
           "FROM dbo.policy_rule_history" + (" WHERE rule_key = %s" if key else "") +
           " ORDER BY history_id DESC")
    cur.execute(sql, (key,) if key else ())
    for r in cur.fetchall():
        old = r["old_value"] if r["old_value"] is not None else "not configured"
        new = r["new_value"] if r["new_value"] is not None else "not configured"
        print(f"{r['changed_at']:%Y-%m-%d %H:%M} UTC  {r['rule_key']}: {old} -> {new}  by {r['changed_by']}"
              + (f"  ({r['reason']})" if r["reason"] else ""))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    h = sub.add_parser("history")
    h.add_argument("key", nargs="?")
    s = sub.add_parser("set")
    s.add_argument("key")
    s.add_argument("value", nargs="?")
    s.add_argument("--unset", action="store_true", help="clear an optional setting")
    s.add_argument("--reason")
    s.add_argument("--by", default=None, help="who is making the change (default: your OS user name)")
    args = p.parse_args()

    conn = connect("admin")
    cur = conn.cursor(as_dict=True)
    try:
        if args.cmd == "list":
            show_list(cur)
        elif args.cmd == "history":
            show_history(cur, args.key)
        else:
            if args.unset == (args.value is not None):
                sys.exit("Give a value, or --unset (not both).")
            by = args.by or getpass.getuser()
            try:
                cur.execute("EXEC dbo.usp_policy_set %s, %s, %s, %s",
                            (args.key, None if args.unset else args.value, by, args.reason))
                row = cur.fetchone()
                conn.commit()
            except Exception as e:      # validation errors from dbo.usp_policy_set
                conn.rollback()
                msg = e.args[1].decode(errors="replace").split("DB-Lib")[0].strip() if len(e.args) > 1 else str(e)
                sys.exit(f"Not changed: {msg}")
            old = row["old_value"] if row["old_value"] is not None else "not configured"
            new = row["new_value"] if row["new_value"] is not None else "not configured"
            print(f"{row['rule_key']}: {old} -> {new}" if row["changed"] else f"{row['rule_key']}: unchanged ({new})")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
