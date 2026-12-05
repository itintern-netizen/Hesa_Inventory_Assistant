"""Migration 015: booking, approval, release, dispatch. Each test runs in one rolled-back
transaction (conftest.py); procedures run as the app user. Officers are created and rolled back.
Managers are the TEST manager logins of the real warehouses (warehouse.incharge_user_id)."""
import json
import uuid
from decimal import Decimal

import pymssql
import pytest

from conftest import HOME_1

FORBIDDEN = {"floor_price", "delivery_charge", "road_km", "option_total"}
JHABUA, MAHISAGAR = 36, 16


def officer(db, n=1, home=HOME_1):
    return db.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) OUTPUT inserted.user_id AS id "
                  "VALUES (%s, %s, 'field_officer', %s, 0)", (f"Rolled-back officer {n}", f"+9100000006{n:02d}", home))["id"]


def manager(db, warehouse_id):
    return db.one("SELECT incharge_user_id AS id FROM dbo.warehouse WHERE warehouse_id = %s", (warehouse_id,))["id"]


def quote(db, user, p, qty):
    h, lines = db.as_app("EXEC app.usp_quote_goods %s, %s, 'bx', 12, %s", (user, p, qty))
    return h[0], lines


def place(db, user, quote_id, option_no=None, parts=None, key=None):
    r = db.as_app("EXEC app.usp_order_place %s, %s, %s, %s, %s",
                  (user, key or str(uuid.uuid4()), quote_id, option_no, json.dumps(parts) if parts else None))[0][0]
    return r["order_id"], r["already_booked"]


def get(db, order_id, user):
    h, parts = db.as_app("EXEC app.usp_order_get %s, %s", (order_id, user))
    for row in h + parts:
        assert not FORBIDDEN & set(row), set(row)
    return (h[0] if h else None), parts


def lot(db, p, w):
    return db.one("SELECT lot_id, on_hand_qty, reserved_qty FROM dbo.stock_lot WHERE product_id = %s AND warehouse_id = %s",
                  (p, w))


def sellable(db, p, w):
    return db.one("SELECT sellable_qty FROM dbo.fn_sellable_lots() WHERE product_id = %s AND warehouse_id = %s",
                  (p, w))["sellable_qty"]


def split_setup(db, tag):
    u = officer(db)
    p = db.add_product(tag)
    db.add_stock(p, HOME_1, qty=2, value=Decimal("40.00"))
    db.add_stock(p, JHABUA, qty=2, value=Decimal("45.00"))
    db.add_stock(p, MAHISAGAR, qty=4, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 5)
    assert h["status"] == "no_single_warehouse"
    s, parts = db.as_app("EXEC app.usp_split_goods %s, %s, 'bx', 12, 5", (u, p))
    payload = [{"warehouse_id": x["warehouse_id"], "qty": float(x["qty"]), "unit_price": float(x["unit_price"])}
               for x in parts]
    return u, p, h, payload


def test_booking_reserves_and_waits_for_approval(db):
    u = officer(db)
    p = db.add_product("O-BOOK")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, lines = quote(db, u, p, 3)
    order_id, again = place(db, u, h["quote_id"], option_no=1)
    assert again is False
    o, parts = get(db, order_id, u)
    assert o["status"] == "pending_approval" and o["invoice_no"] == f"PF-{order_id:06d}"
    assert o["goods_total"] == Decimal("60.00") and len(parts) == 1 and parts[0]["decision"] == "pending"
    assert lot(db, p, HOME_1)["reserved_qty"] == 3 and sellable(db, p, HOME_1) == 2
    hold = db.one("SELECT DATEDIFF(MINUTE, created_at, hold_until) AS m FROM dbo.sales_order WHERE order_id = %s",
                  (order_id,))["m"]
    assert hold == 24 * 60


def test_repeated_yes_books_once(db):
    u = officer(db)
    p = db.add_product("O-TWICE")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    key = str(uuid.uuid4())
    first = place(db, u, h["quote_id"], option_no=1, key=key)
    second = place(db, u, h["quote_id"], option_no=1, key=key)
    assert second == (first[0], True)
    assert lot(db, p, HOME_1)["reserved_qty"] == 3
    assert db.one("SELECT COUNT(*) AS n FROM dbo.sales_order WHERE quote_id = %s", (h["quote_id"],))["n"] == 1


def test_a_quote_is_booked_only_once(db):
    u = officer(db)
    p = db.add_product("O-ONCE")
    db.add_stock(p, HOME_1, qty=9, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    place(db, u, h["quote_id"], option_no=1)
    with pytest.raises(pymssql.Error) as e:
        place(db, u, h["quote_id"], option_no=1)
    assert e.value.args[0] == 50712


def test_expired_quote_is_refused(db):
    u = officer(db)
    p = db.add_product("O-EXP")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    db.q("UPDATE dbo.quote SET created_at = DATEADD(HOUR, -2, created_at), expires_at = DATEADD(MINUTE, -1, SYSUTCDATETIME()) "
         "WHERE quote_id = %s", (h["quote_id"],))
    with pytest.raises(pymssql.Error) as e:
        place(db, u, h["quote_id"], option_no=1)
    assert e.value.args[0] == 50711


def test_split_ready_only_when_every_manager_approves(db):
    u, p, h, parts = split_setup(db, "O-SPLIT")
    order_id, _ = place(db, u, h["quote_id"], parts=parts)
    o, lines = get(db, order_id, u)
    assert o["order_type"] == "split" and [(x["warehouse_id"], x["qty"]) for x in lines] == \
        [(HOME_1, 2), (JHABUA, 2), (MAHISAGAR, 1)]
    assert [lot(db, p, w)["reserved_qty"] for w in (HOME_1, JHABUA, MAHISAGAR)] == [2, 2, 1]
    for w, expect in ((HOME_1, "pending_approval"), (JHABUA, "pending_approval"), (MAHISAGAR, "ready_for_delivery")):
        r = db.as_app("EXEC app.usp_order_decide %s, %s, 'approved', NULL", (manager(db, w), order_id))[0][0]
        assert r["status"] == expect


def test_reject_releases_every_part(db):
    u, p, h, parts = split_setup(db, "O-REJ")
    order_id, _ = place(db, u, h["quote_id"], parts=parts)
    db.as_app("EXEC app.usp_order_decide %s, %s, 'approved', NULL", (manager(db, HOME_1), order_id))
    r = db.as_app("EXEC app.usp_order_decide %s, %s, 'rejected', 'no truck'", (manager(db, JHABUA), order_id))[0][0]
    assert r["status"] == "rejected"
    assert [lot(db, p, w)["reserved_qty"] for w in (HOME_1, JHABUA, MAHISAGAR)] == [0, 0, 0]
    assert db.one("SELECT COUNT(*) AS n FROM dbo.stock_movement WHERE order_id = %s AND movement_type = 'release'",
                  (order_id,))["n"] == 3
    o, _ = get(db, order_id, u)
    assert "no truck" in o["closed_reason"]


def test_officer_cancel_releases_stock(db):
    u = officer(db)
    p = db.add_product("O-CAN")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    order_id, _ = place(db, u, h["quote_id"], option_no=1)
    db.as_app("EXEC app.usp_order_cancel %s, %s", (u, order_id))
    assert lot(db, p, HOME_1)["reserved_qty"] == 0 and sellable(db, p, HOME_1) == 5
    assert get(db, order_id, u)[0]["status"] == "cancelled"


def test_no_action_in_hold_time_releases_stock(db):
    u = officer(db)
    p = db.add_product("O-HOLD")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    order_id, _ = place(db, u, h["quote_id"], option_no=1)
    db.q("UPDATE dbo.sales_order SET hold_until = DATEADD(MINUTE, -1, SYSUTCDATETIME()) WHERE order_id = %s", (order_id,))
    n = db.as_app("EXEC app.usp_order_expire_due")[0][0]["expired_orders"]
    assert n >= 1 and get(db, order_id, u)[0]["status"] == "expired"
    assert lot(db, p, HOME_1)["reserved_qty"] == 0


def test_dispatch_updates_stock_then_delivered(db):
    u = officer(db)
    p = db.add_product("O-DISP")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    order_id, _ = place(db, u, h["quote_id"], option_no=1)
    m = manager(db, HOME_1)
    db.as_app("EXEC app.usp_order_decide %s, %s, 'approved', NULL", (m, order_id))
    before = sellable(db, p, HOME_1)
    assert db.as_app("EXEC app.usp_order_dispatch %s, %s", (m, order_id))[0][0]["status"] == "dispatched"
    l = lot(db, p, HOME_1)
    assert (l["on_hand_qty"], l["reserved_qty"]) == (2, 0) and sellable(db, p, HOME_1) == before == 2
    assert db.as_app("EXEC app.usp_order_deliver %s, %s", (m, order_id))[0][0]["status"] == "delivered"
    with pytest.raises(pymssql.Error) as e:                         # too late to cancel
        db.as_app("EXEC app.usp_order_cancel %s, %s", (u, order_id))
    assert e.value.args[0] == 50721


def test_dispatch_needs_approval_first(db):
    u = officer(db)
    p = db.add_product("O-NOAPP")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    order_id, _ = place(db, u, h["quote_id"], option_no=1)
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC app.usp_order_dispatch %s, %s", (manager(db, HOME_1), order_id))
    assert e.value.args[0] == 50744


def test_other_managers_cannot_decide(db):
    u = officer(db)
    p = db.add_product("O-OTHER")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    order_id, _ = place(db, u, h["quote_id"], option_no=1)
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC app.usp_order_decide %s, %s, 'approved', NULL", (manager(db, JHABUA), order_id))
    assert e.value.args[0] == 50741


def test_invoice_data_has_no_floor_and_others_cannot_read_it(db):
    u = officer(db)
    p = db.add_product("O-INV")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    h, _ = quote(db, u, p, 3)
    order_id, _ = place(db, u, h["quote_id"], option_no=1)
    assert get(db, order_id, manager(db, HOME_1))[0] is not None       # the supplying warehouse's manager
    assert get(db, order_id, manager(db, JHABUA))[0] is None
    assert get(db, order_id, officer(db, 2))[0] is None


def test_app_cannot_write_order_or_stock_tables(db):
    for sql in ("UPDATE dbo.stock_lot SET reserved_qty = 0 WHERE lot_id = 1",
                "UPDATE dbo.sales_order SET status = 'delivered'"):
        with pytest.raises(pymssql.Error) as e:
            db.as_app(sql)
        assert "permission was denied" in str(e.value).lower()
