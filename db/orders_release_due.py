"""Release the stock of every order still waiting for approval past order_hold_hours.
Order actions in the app already do this first; this command does it on demand (or from a scheduler).

  python3 db/orders_release_due.py
"""
from common import connect

conn = connect("app", autocommit=True)
cur = conn.cursor()
cur.execute("EXEC app.usp_order_expire_due")
print(f"Orders expired and stock released: {cur.fetchone()[0]}")
conn.close()
