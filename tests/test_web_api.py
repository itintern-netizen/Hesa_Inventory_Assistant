"""JSON for the web app (web/): chat cards (app/cards.py) and the officer order endpoints.
Cards: agents with the fake repo from test_agents.py (no database, no real model).
Endpoints: FastAPI TestClient over the real procedures, in the rolled-back test transaction."""
import json
import sys
import uuid
from contextlib import contextmanager
from decimal import Decimal as D
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "db"))

import cards  # noqa: E402
from conftest import HOME_1  # noqa: E402
from test_agents import build, header, line, say  # noqa: E402

FORBIDDEN = {"floor_price", "delivery_charge_rs", "road_km", "option_total"}


def keys(x):
    if isinstance(x, dict):
        return set(x) | set().union(*(keys(v) for v in x.values())) if x else set()
    if isinstance(x, list):
        return set().union(*(keys(v) for v in x)) if x else set()
    return set()


# ---- cards from the agents -------------------------------------------------------------------------

def test_quote_card_has_home_nearby_validity_and_book_actions():
    sup, _, _ = build()
    out = say(sup, "5 box santoor soap 43 gm")
    c = cards.to_json(out["card"])
    assert c["type"] == "quote" and c["status"] == "quoted" and c["quote_id"] == out["quote_id"]
    assert c["match"] == {"product": "Santoor Soap 43 gm", "sku": "1182", "pack": "box of 72 pcs", "qty": 5,
                          "unit": "box", "units": "boxes", "change_text": "5 boxes Santoor Soap 43 gm"}
    assert c["home"]["warehouse"] == "GJ-Dahod" and c["home"]["unit_price"] == "100.00"
    assert c["home"]["actions"] == [{"label": "Book", "message": "book option 1"}]
    assert [o["warehouse"] for o in c["nearby"]] == ["MP-Jhabua-Kishanpuri"]
    assert c["nearby"][0]["vs_home_per_unit"] == "4.00" and float(c["nearby"][0]["distance_km"]) == 52.9
    assert c["expires_at"] == "2030-01-01T06:30:00Z" and c["delivery_charge_status"] == "not set"
    assert not FORBIDDEN & keys(c) and "floor" not in json.dumps(c).lower()


def test_book_flow_cards_confirm_then_order():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm")
    out = say(sup, "book option 2")
    c = cards.to_json(out["card"])
    assert c["type"] == "confirm" and c["action"] == "book" and c["order_type"] == "single"
    assert c["parts"] == [{"warehouse": "MP-Jhabua-Kishanpuri", "is_home": False, "qty": "5", "unit_price": "104.00",
                           "goods_total": "520.00"}]
    assert [a["message"] for a in c["actions"]] == ["yes", "no"]
    assert not any(x[0] == "place" for x in repo.calls if isinstance(x, tuple))     # nothing booked yet
    c = cards.to_json(say(sup, "yes")["card"])
    assert c["type"] == "order" and c["event"] == "booked" and c["order"]["invoice_href"] == "/invoice/501"
    assert c["order"]["can_cancel"] is True and not FORBIDDEN & keys(c)
    c = cards.to_json(say(sup, "yes")["card"])
    assert c["type"] == "order" and c["event"] == "already_booked" and c["order"]["order_id"] == 501


def test_split_card_and_split_confirmation():
    h = header(status="no_single_warehouse", home_ref_qty=D(2))
    split = (dict(requested_qty=D(5), covered_qty=D(5), parts=2, outside_policy_qty=D(0), unpriced_qty=D(0)), [
        dict(part_no=1, warehouse_id=12, warehouse="GJ-Dahod", district="Dahod", state="Gujarat", is_home=True, qty=D(2), distance_km=D(0),
             unit_price=D("100.00"), goods_total=D("200.00")),
        dict(part_no=2, warehouse_id=36, warehouse="MP-Jhabua-Kishanpuri", district="Jhabua", state="Madhya Pradesh", is_home=False,
             qty=D(3), distance_km=D("52.9"), unit_price=D("104.00"), goods_total=D("312.00"))])
    sup, _, _ = build(quote=(h, []), split=split)
    c = cards.to_json(say(sup, "5 box santoor soap 43 gm")["card"])
    assert c["status"] == "no_single_warehouse" and c["home"] is None and c["nearby"] == []
    assert c["split"]["complete"] is True and c["split"]["goods_total"] == "512.00"
    assert c["split"]["actions"] == [{"label": "Book split", "message": "book split"}]
    c = cards.to_json(say(sup, "book split")["card"])
    assert c["type"] == "confirm" and c["order_type"] == "split" and len(c["parts"]) == 2 and c["goods_total"] == "512.00"


def test_expired_quote_gives_an_error_card():
    import datetime as dt
    h = header(expires_at=dt.datetime(2020, 1, 1))
    sup, _, _ = build(quote=(h, [line(1, "GJ-Dahod", "Gujarat", True, "100.00", 0)]))
    say(sup, "5 box santoor soap 43 gm")
    c = say(sup, "book option 1")["card"]
    assert c == {"type": "error", "code": "quote_expired", "product": "Santoor Soap 43 gm"}


def test_product_and_pack_questions_are_structured():
    sup, _, _ = build()
    c = say(sup, "santoor soap", thread="q")["card"]
    assert c is not None and c["type"] == "question" and c["ask"] in ("product", "pack", "confirm", "qty")
    if c["ask"] in ("product", "pack"):
        assert all(i["actions"][0]["message"] == str(i["n"]) for i in c["items"])


def test_to_json_refuses_a_floor_price_anywhere():
    with pytest.raises(ValueError):
        cards.to_json({"type": "quote", "nearby": [{"warehouse": "W", "floor_price": D("1.00")}]})


# ---- officer order endpoints (real procedures, rolled back) -----------------------------------------

@pytest.fixture
def web(db):
    from fastapi.testclient import TestClient
    from common import hash_pin
    from main import create_app
    from repo import Repo
    from service import ChatService

    @contextmanager
    def as_app():
        db.cur.execute("EXECUTE AS USER = 'wh_app'")
        try:
            yield db.conn
        finally:
            db.cur.execute("REVERT")

    def officer(n):
        uid = db.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) OUTPUT inserted.user_id AS id "
                     "VALUES (%s, %s, 'field_officer', %s, 0)", (f"Rolled-back web officer {n}", f"+9100000007{n:02d}",
                                                                 HOME_1))["id"]
        d, s, it = hash_pin("482913")
        db.q("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (uid, d, s, it))
        return uid

    app = create_app(ChatService(Repo(as_app), supervisor=None))

    def client(n):
        c = TestClient(app)
        r = c.post("/api/login", json={"phone": f"00000007{n:02d}", "pin": "482913"})
        assert r.status_code == 200, r.text
        return c

    return officer, client


def book(db, user, qty=3):
    p = db.add_product(f"WEB-{uuid.uuid4().hex[:6]}")
    db.add_stock(p, HOME_1, qty=5, value=D("100.00"))
    h = db.as_app("EXEC app.usp_quote_goods %s, %s, 'bx', 12, %s", (user, p, qty))[0][0]
    r = db.as_app("EXEC app.usp_order_place %s, %s, %s, 1, NULL", (user, str(uuid.uuid4()), h["quote_id"]))[0][0]
    return r["order_id"], p


def test_my_orders_lists_only_this_officers_orders_and_cancels(db, web):
    # (A refused call raises a database error, which ends the rolled-back test transaction, so
    # refusals come last in each test.)
    officer, client = web
    a, b = officer(1), officer(2)
    oid, p = book(db, a)
    ca, cb = client(1), client(2)
    orders = ca.get("/api/orders").json()["orders"]
    assert [o["order_id"] for o in orders] == [oid]
    o = orders[0]
    assert o["status"] == "pending_approval" and o["can_cancel"] is True and o["invoice_href"] == f"/invoice/{oid}"
    assert D(o["qty"]) == 3 and o["units"] == "boxes" and o["goods_total"] == "60.00" and o["warehouses"] == "GJ-Dahod"
    detail = ca.get(f"/api/orders/{oid}").json()["order"]
    assert detail["parts"][0]["decision"] == "pending" and not FORBIDDEN & keys(detail)
    assert "PROFORMA - NOT A TAX INVOICE" in ca.get(f"/invoice/{oid}").text
    # another officer sees nothing
    assert cb.get("/api/orders").json()["orders"] == []
    assert cb.get(f"/api/orders/{oid}").status_code == 404
    assert cb.get(f"/invoice/{oid}").status_code == 404
    # the owner cancels; stock released
    r = ca.post(f"/api/orders/{oid}/cancel")
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert db.one("SELECT reserved_qty FROM dbo.stock_lot WHERE product_id = %s", (p,))["reserved_qty"] == 0
    o = ca.get("/api/orders").json()["orders"][0]
    assert o["status"] == "cancelled" and o["can_cancel"] is False
    r = ca.post(f"/api/orders/{oid}/cancel")                  # refused: already cancelled
    assert r.status_code == 409 and "cancelled" in r.json()["message"]


def test_another_officer_cannot_cancel(db, web):
    officer, client = web
    a, b = officer(4), officer(5)
    oid, p = book(db, a)
    client(4)
    cb = client(5)
    r = cb.post(f"/api/orders/{oid}/cancel")
    assert r.status_code == 409 and r.json()["message"] == "Order not found."


def test_cancel_not_offered_after_dispatch(db, web):
    officer, client = web
    a = officer(3)
    oid, _ = book(db, a)
    m = db.one("SELECT incharge_user_id AS id FROM dbo.warehouse WHERE warehouse_id = %s", (HOME_1,))["id"]
    db.as_app("EXEC app.usp_order_decide %s, %s, 'approved', NULL", (m, oid))
    c = client(3)
    assert c.get("/api/orders").json()["orders"][0]["can_cancel"] is True          # ready for delivery
    db.as_app("EXEC app.usp_order_dispatch %s, %s", (m, oid))
    o = c.get("/api/orders").json()["orders"][0]
    assert o["status"] == "dispatched" and o["can_cancel"] is False
    assert c.post(f"/api/orders/{oid}/cancel").status_code == 409


def test_order_endpoints_need_sign_in(web):
    from fastapi.testclient import TestClient
    from main import create_app
    app = create_app(type("S", (), {"repo": None})())
    c = TestClient(app)
    assert c.get("/api/orders").status_code == 401
    assert c.get("/api/orders/1").status_code == 401
    assert c.post("/api/orders/1/cancel").status_code == 401


# ---- manager endpoints used by the web manager app (real procedures, rolled back) -------------------

def manager_client(db, warehouse_id, web_app):
    """Sign in as the TEST manager of a warehouse. The PIN set here is rolled back with the test."""
    from fastapi.testclient import TestClient
    from common import hash_pin
    m = db.one("SELECT u.user_id AS id, u.phone FROM dbo.warehouse w JOIN dbo.app_user u ON u.user_id = w.incharge_user_id "
               "WHERE w.warehouse_id = %s", (warehouse_id,))
    d, s, it = hash_pin("582941")
    db.q("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (m["id"], d, s, it))
    c = TestClient(web_app)
    r = c.post("/api/manager/login", json={"phone": m["phone"][3:], "pin": "582941"})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def mgr_app(db):
    from main import create_app
    from repo import Repo
    from service import ChatService

    @contextmanager
    def as_app():
        db.cur.execute("EXECUTE AS USER = 'wh_app'")
        try:
            yield db.conn
        finally:
            db.cur.execute("REVERT")

    return create_app(ChatService(Repo(as_app), supervisor=None))


def test_manager_sees_own_warehouse_orders_and_moves_them_through(db, web, mgr_app):
    officer, _ = web
    oid, p = book(db, officer(6))
    c = manager_client(db, HOME_1, mgr_app)
    me = c.get("/api/manager/me").json()
    assert me["signed_in"] is True and me["warehouse"] == "GJ-Dahod"

    def row():
        rows = [o for o in c.get("/api/manager/orders").json()["orders"] if o["order_id"] == oid]
        assert len(rows) == 1 and not FORBIDDEN & keys(rows) and "floor" not in json.dumps(rows).lower()
        return rows[0]

    o = row()
    assert o["status"] == "pending_approval" and o["can_decide"] and not o["can_dispatch"]
    assert o["officer"].startswith("Rolled-back web officer") and o["amount"] and o["qty"].startswith("3 ")
    assert c.get(f"/invoice/{oid}").status_code == 200
    assert c.post("/api/manager/decide", json={"order_id": oid, "decision": "approved"}).json()["ok"] is True
    o = row()
    assert o["status"] == "ready_for_delivery" and o["can_dispatch"] and not o["can_decide"]
    assert c.post("/api/manager/dispatch", json={"order_id": oid}).json()["ok"] is True
    o = row()
    assert o["part_status"] == "dispatched" and o["can_deliver"] and not o["can_dispatch"]
    assert db.one("SELECT on_hand_qty FROM dbo.stock_lot WHERE product_id = %s", (p,))["on_hand_qty"] == 2
    assert c.post("/api/manager/deliver", json={"order_id": oid}).json()["ok"] is True
    o = row()
    assert o["status"] == "delivered" and not (o["can_decide"] or o["can_dispatch"] or o["can_deliver"])


def test_other_warehouse_manager_sees_and_decides_nothing(db, web, mgr_app):
    officer, _ = web
    oid, _ = book(db, officer(7))
    c = manager_client(db, 36, mgr_app)                       # MP-Jhabua-Kishanpuri, not the supplier
    assert oid not in [o["order_id"] for o in c.get("/api/manager/orders").json()["orders"]]
    assert c.get(f"/invoice/{oid}").status_code == 404
    r = c.post("/api/manager/decide", json={"order_id": oid, "decision": "approved"})
    assert r.status_code == 409 and r.json()["ok"] is False


def test_manager_endpoints_need_manager_sign_in(web):
    from fastapi.testclient import TestClient
    from main import create_app
    stub = type("S", (), {"repo": None, "decide": None, "dispatch": None, "deliver": None})()
    c = TestClient(create_app(stub))
    assert c.get("/api/manager/me").json() == {"signed_in": False}
    assert c.get("/api/manager/orders").status_code == 401
    for path in ("/api/manager/decide", "/api/manager/dispatch", "/api/manager/deliver"):
        assert c.post(path, json={"order_id": 1, "decision": "approved"}).status_code == 401


# ---- head office (migration 019): login, overview and read-only orders (rolled back) ---------------

def head_office_client(db, web_app, n=1):
    """A head office login made like db/set_head_office_pin.py does it; rolled back with the test."""
    from fastapi.testclient import TestClient
    from common import hash_pin
    uid = db.one("INSERT dbo.app_user (name, phone, role, is_test) OUTPUT inserted.user_id AS id "
                 "VALUES (%s, %s, 'head_office', 0)", (f"Rolled-back head office {n}", f"+9100000008{n:02d}"))["id"]
    d, s, it = hash_pin("731845")
    db.q("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (uid, d, s, it))
    c = TestClient(web_app)
    r = c.post("/api/head-office/login", json={"phone": f"00000008{n:02d}", "pin": "731845"})
    assert r.status_code == 200, r.text
    return c, uid


def test_head_office_overview_and_orders(db, web, mgr_app):
    officer, _ = web
    oid, _ = book(db, officer(8))
    c, _ = head_office_client(db, mgr_app)
    assert c.get("/api/head-office/me").json()["signed_in"] is True
    ov = c.get("/api/head-office/overview").json()
    text = json.dumps(ov).lower()
    assert not FORBIDDEN & keys(ov) and "floor" not in text
    assert ov["warehouses"] and {w["state_code"] for w in ov["warehouses"]} <= {"GJ", "MP"}
    assert ov["settings"]["demand_horizon_days"] and ov["settings"]["aged_stock_days"]
    assert ov["summary"]["shortages"] == len(ov["shortages"]) and ov["summary"]["aged"] == len(ov["aged"])
    assert ov["summary"]["orders_waiting"] >= 1
    allowed = {w["warehouse_id"] for w in ov["warehouses"]}
    assert all(x["warehouse_id"] in allowed for x in ov["shortages"] + ov["aged"])
    values = [x["value_num"] for x in ov["aged"]]
    assert values == sorted(values, reverse=True)                        # highest value first
    assert "nothing moves automatically" in ov["footer"]
    # one warehouse only
    one = c.get(f"/api/head-office/overview?warehouse_id={HOME_1}").json()
    assert all(x["warehouse_id"] == HOME_1 for x in one["shortages"] + one["aged"])
    outside = db.one("SELECT TOP 1 warehouse_id AS id FROM dbo.warehouse WHERE state NOT IN ('Gujarat', 'Madhya Pradesh')")
    assert c.get(f"/api/head-office/overview?warehouse_id={outside['id']}").status_code == 400
    orders = c.get("/api/head-office/orders").json()["orders"]
    o = next(x for x in orders if x["order_id"] == oid)
    assert o["status"] == "pending_approval" and o["approvals_waiting"] == 1 and o["warehouses"] == "GJ-Dahod"
    assert o["officer"].startswith("Rolled-back web officer") and not FORBIDDEN & keys(orders)
    assert [x["order_id"] for x in c.get(f"/api/head-office/orders?warehouse_id={HOME_1}").json()["orders"]].count(oid) == 1


def test_head_office_endpoints_need_the_head_office_session(db, web, mgr_app):
    officer, client = web
    officer(9)
    co = client(9)                                           # a signed-in field officer
    assert co.get("/api/head-office/overview").status_code == 401
    assert co.get("/api/head-office/orders").status_code == 401
    assert co.get("/api/head-office/me").json() == {"signed_in": False}
    cm = manager_client(db, HOME_1, mgr_app)                 # a signed-in manager
    assert cm.get("/api/head-office/overview").status_code == 401
    # the manager's phone and PIN do not open head office
    from fastapi.testclient import TestClient
    phone = db.one("SELECT u.phone FROM dbo.warehouse w JOIN dbo.app_user u ON u.user_id = w.incharge_user_id "
                   "WHERE w.warehouse_id = %s", (HOME_1,))["phone"]
    r = TestClient(mgr_app).post("/api/head-office/login", json={"phone": phone[3:], "pin": "582941"})
    assert r.status_code == 401 and r.json()["message"] == "This sign-in is for head office."


def test_head_office_orders_procedure_refuses_other_roles(db):
    import pymssql
    m = db.one("SELECT incharge_user_id AS id FROM dbo.warehouse WHERE warehouse_id = %s", (HOME_1,))["id"]
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC app.usp_head_office_orders %s, NULL", (m,))
    assert e.value.args[0] == 50801


# ---- old planning data (/api/planning, /planning): by session role ----------------------------------

def test_planning_access_by_role(db, web, mgr_app):
    from fastapi.testclient import TestClient
    anon = TestClient(mgr_app)
    assert anon.get("/api/planning").status_code == 401
    assert anon.get("/planning").status_code == 401
    officer, client = web
    officer(10)
    co = client(10)                                              # field officer: no access
    r = co.get("/api/planning")
    assert r.status_code == 403 and "head office and warehouse managers" in r.json()["message"]
    assert co.get("/planning").status_code == 403
    cm = manager_client(db, HOME_1, mgr_app)                     # manager: own warehouse only
    assert cm.get("/planning").status_code == 200
    rep = cm.get("/api/planning").json()
    assert {w["warehouse_id"] for w in rep["warehouses"]} <= {HOME_1} and rep["warehouses"]
    assert list(rep["names"]) == [str(HOME_1)] and rep["you"]["warehouse"] == "GJ-Dahod"
    assert "floor" not in json.dumps(rep).lower()
    ch, _ = head_office_client(db, mgr_app, n=2)                 # head office: every warehouse
    assert ch.get("/planning").status_code == 200
    rep = ch.get("/api/planning").json()
    assert len({w["warehouse_id"] for w in rep["warehouses"]}) > 1 and rep["you"]["warehouse"] == "All warehouses"
    # a manager cannot widen it: the warehouse comes from the session, query parameters are ignored
    assert {w["warehouse_id"] for w in cm.get("/api/planning?warehouse_id=36").json()["warehouses"]} <= {HOME_1}
