"""Booking races and all-or-nothing splits, on two real connections. These need committed rows
(another connection can't see uncommitted ones), so every row created here is deleted again in
the fixture's cleanup, and conftest's nothing_saved check confirms the counts are back."""
import json
import threading
import uuid
from decimal import Decimal

import pymssql
import pytest

from common import connect
from conftest import HOME_1, Db

JHABUA, MAHISAGAR = 36, 16


class Committed:
    def __init__(self):
        self.conn = connect("admin", autocommit=True)
        self.db = Db(self.conn)
        self.products, self.users = [], []

    def officer(self, n):
        uid = self.db.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) OUTPUT inserted.user_id AS id "
                          "VALUES (%s, %s, 'field_officer', %s, 0)",
                          (f"Race test officer {n}", f"+9100000005{n:02d}", HOME_1))["id"]
        self.users.append(uid)
        return uid

    def product(self, tag):
        p = self.db.add_product(tag)
        self.products.append(p)
        return p

    def cleanup(self):
        q = self.db.q
        for p in self.products:
            lots = "SELECT lot_id FROM dbo.stock_lot WHERE product_id = %s"
            orders = "SELECT DISTINCT order_id FROM dbo.order_item WHERE product_id = %s"
            q(f"DELETE dbo.stock_movement WHERE lot_id IN ({lots})", (p,))
            q(f"DELETE dbo.order_allocation WHERE lot_id IN ({lots})", (p,))
            q(f"DELETE dbo.approval WHERE order_id IN ({orders})", (p,))
            q(f"SELECT order_id INTO #o FROM dbo.order_item WHERE product_id = %s", (p,))
            q("DELETE dbo.order_item WHERE order_id IN (SELECT order_id FROM #o)")
            q("DELETE dbo.sales_order WHERE order_id IN (SELECT order_id FROM #o)")
            q("DROP TABLE #o")
            q("DELETE dbo.unmet_demand WHERE product_id = %s", (p,))
            q("DELETE dbo.quote_line WHERE quote_id IN (SELECT quote_id FROM dbo.quote WHERE product_id = %s)", (p,))
            q("DELETE dbo.quote WHERE product_id = %s", (p,))
            q("DELETE dbo.stock_lot WHERE product_id = %s", (p,))
            q("DELETE dbo.stock_snapshot WHERE product_id = %s", (p,))
            q("DELETE dbo.product WHERE product_id = %s", (p,))
        for u in self.users:
            q("DELETE dbo.sales_order WHERE user_id = %s", (u,))
            q("DELETE dbo.app_user WHERE user_id = %s", (u,))
        self.conn.close()


@pytest.fixture
def com():
    c = Committed()
    try:
        yield c
    finally:
        c.cleanup()


def app_call(sql, params):
    conn = connect("app", autocommit=True)
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute(sql, params)
        rows = cur.fetchall()
        while cur.nextset():
            pass
        return rows
    finally:
        conn.close()


def quote(user, p, qty):
    rows = app_call("EXEC app.usp_quote_goods %s, %s, 'bx', 12, %s", (user, p, qty))
    return rows[0]


def place(user, quote_id, option_no=None, parts=None, key=None):
    return app_call("EXEC app.usp_order_place %s, %s, %s, %s, %s",
                    (user, key or str(uuid.uuid4()), quote_id, option_no, json.dumps(parts) if parts else None))[0]


def race(*calls):
    """Run the calls at the same moment on separate connections; return result or error code each."""
    barrier, out = threading.Barrier(len(calls)), [None] * len(calls)

    def run(i, fn):
        barrier.wait()
        try:
            out[i] = fn()
        except pymssql.Error as e:
            out[i] = e.args[0]
    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return out


def test_two_officers_cannot_get_the_same_stock(com):
    p = com.product("RACE-1")
    com.db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    a, b = com.officer(1), com.officer(2)
    qa, qb = quote(a, p, 3), quote(b, p, 3)                    # both quoted: quotes don't hold stock
    out = race(lambda: place(a, qa["quote_id"], 1), lambda: place(b, qb["quote_id"], 1))
    wins = [r for r in out if isinstance(r, dict)]
    assert len(wins) == 1 and [r for r in out if not isinstance(r, dict)] == [50714], out
    assert com.db.one("SELECT reserved_qty FROM dbo.stock_lot WHERE product_id = %s", (p,))["reserved_qty"] == 3


def test_the_same_yes_twice_at_once_books_one_order(com):
    p = com.product("RACE-2")
    com.db.add_stock(p, HOME_1, qty=9, value=Decimal("100.00"))
    a = com.officer(3)
    q = quote(a, p, 3)
    key = str(uuid.uuid4())
    out = race(lambda: place(a, q["quote_id"], 1, key=key), lambda: place(a, q["quote_id"], 1, key=key))
    assert all(isinstance(r, dict) for r in out), out
    assert out[0]["order_id"] == out[1]["order_id"] and sorted(r["already_booked"] for r in out) == [False, True]
    assert com.db.one("SELECT reserved_qty FROM dbo.stock_lot WHERE product_id = %s", (p,))["reserved_qty"] == 3


def test_split_is_all_or_nothing(com):
    p = com.product("RACE-3")
    for w, qty, value in ((HOME_1, 2, "40.00"), (JHABUA, 2, "45.00"), (MAHISAGAR, 4, "100.00")):
        com.db.add_stock(p, w, qty=qty, value=Decimal(value))
    a, b = com.officer(4), com.officer(5)
    q = quote(a, p, 5)
    assert q["status"] == "no_single_warehouse"
    conn = connect("app", autocommit=True)
    cur = conn.cursor(as_dict=True)
    cur.execute("EXEC app.usp_split_goods %s, %s, 'bx', 12, 5", (a, p))
    cur.nextset()
    parts = [{"warehouse_id": r["warehouse_id"], "qty": float(r["qty"]), "unit_price": float(r["unit_price"])}
             for r in cur.fetchall()]
    conn.close()
    assert [x["warehouse_id"] for x in parts] == [HOME_1, JHABUA, MAHISAGAR]
    # Another officer takes 4 of Mahisagar's 4 first, so the split's last part can't be filled.
    qb = quote(b, p, 4)
    assert place(b, qb["quote_id"], 1)["already_booked"] is False
    with pytest.raises(pymssql.Error) as e:
        place(a, q["quote_id"], parts=parts)
    assert e.value.args[0] == 50714
    reserved = {r["warehouse_id"]: r["reserved_qty"] for r in
                com.db.q("SELECT warehouse_id, reserved_qty FROM dbo.stock_lot WHERE product_id = %s", (p,))}
    assert reserved == {HOME_1: 0, JHABUA: 0, MAHISAGAR: 4}
    assert com.db.one("SELECT COUNT(*) AS n FROM dbo.sales_order WHERE quote_id = %s", (q["quote_id"],))["n"] == 0
