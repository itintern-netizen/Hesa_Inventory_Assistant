"""Migration 010: goods-only quotes for real officers (app.usp_quote_goods and friends).

Real officers here are created inside the test transaction and rolled back.
"""
from decimal import Decimal

import pymssql
import pytest

from conftest import HOME_1, OFFICER_1, ceil_paise, km

FORBIDDEN = {"floor_price", "delivery_charge", "road_km", "option_total", "delivery_rate_id", "price_source"}


def real_officer(db, home_id, n=1):
    return db.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) "
                  "OUTPUT inserted.user_id AS id VALUES (%s, %s, 'field_officer', %s, 0)",
                  (f"Rolled-back officer {n}", f"+9100000008{n:02d}", home_id))["id"]


def goods(db, user_id, product_id, uom, pcs, qty):
    header, lines = db.as_app("EXEC app.usp_quote_goods %s, %s, %s, %s, %s",
                              (user_id, product_id, uom, pcs, qty))
    assert len(header) == 1
    for row in header + lines:
        assert not FORBIDDEN & set(row), set(row)
    return header[0], lines


def test_home_stock_goods_quote(db):
    officer = real_officer(db, HOME_1)
    p = db.add_product("G-HOME")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))          # floor 20.00
    header, lines = goods(db, officer, p, "bx", 12, 3)
    assert header["status"] == "quoted"
    assert len(lines) == 1 and lines[0]["is_home"] is True and lines[0]["distance_km"] == 0
    assert lines[0]["unit_price"] == Decimal("20.00") and lines[0]["goods_total"] == Decimal("60.00")
    stored = db.one("SELECT delivery_mode FROM dbo.quote WHERE quote_id = %s", (header["quote_id"],))
    assert stored["delivery_mode"] == "not_set"


def test_two_nearest_sorted_by_distance_without_delivery(db):
    officer = real_officer(db, HOME_1)
    p = db.add_product("G-NEAR")
    n = db.nearest(HOME_1)
    db.add_stock(p, n[0], qty=5, value=Decimal("900.00"))            # nearest, dearest
    db.add_stock(p, n[1], qty=5, value=Decimal("100.00"))
    db.add_stock(p, n[2], qty=5, value=Decimal("50.00"))             # cheapest, third
    header, lines = goods(db, officer, p, "bx", 12, 2)
    c = db.coords()
    assert header["status"] == "quoted"
    assert [l["warehouse_id"] for l in lines] == [n[0], n[1]]
    assert [l["option_no"] for l in lines] == [1, 2]
    for l in lines:
        assert l["is_home"] is False
        assert abs(float(l["distance_km"]) - km(c[HOME_1], c[l["warehouse_id"]])) <= 0.006
    stored = db.q("SELECT delivery_charge, road_km, delivery_rate_id FROM dbo.quote_line WHERE quote_id = %s",
                  (header["quote_id"],))
    assert all(r["delivery_charge"] is None and r["road_km"] is None and r["delivery_rate_id"] is None
               for r in stored)


def test_goods_quote_matches_real_floor_rounded_up(db):
    model = db.stock_model()
    r = min((r for r in model if r["warehouse_id"] == HOME_1 and r["floor"] is not None and r["sellable"] >= 1
             and (r["floor"] * 100).denominator != 1), key=lambda r: r["lot_id"])
    officer = real_officer(db, HOME_1)
    header, lines = goods(db, officer, r["product_id"], r["uom_code"], r["pcs_per_unit"], 1)
    assert lines[0]["unit_price"] == ceil_paise(r["floor"]) and lines[0]["is_home"] is True


@pytest.mark.parametrize("case", ["needs_manual_price", "no_single_warehouse", "unavailable"])
def test_goods_statuses(db, case):
    officer = real_officer(db, HOME_1)
    p = db.add_product(f"G-{case[:8]}")
    n = db.nearest(HOME_1)
    if case == "needs_manual_price":
        db.add_stock(p, n[0], qty=5, value=0)
    elif case == "no_single_warehouse":
        db.add_stock(p, n[0], qty=2, value=Decimal("20.00"))
        db.add_stock(p, n[1], qty=2, value=Decimal("20.00"))
    else:
        db.add_stock(p, n[0], qty=1, value=Decimal("20.00"))
    header, lines = goods(db, officer, p, "bx", 12, 3)
    assert header["status"] == case and lines == []
    if case == "unavailable":
        row = db.one("SELECT short_qty, is_test FROM dbo.unmet_demand WHERE quote_id = %s", (header["quote_id"],))
        assert row["short_qty"] == 2 and row["is_test"] is False


def test_test_officers_cannot_use_goods_quote(db):
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC app.usp_quote_goods %s, %s, %s, %s, %s", (OFFICER_1, 1, "bx", 12, 1))
    assert e.value.args[0] == 50612


def test_test_rate_quotes_are_not_returned_by_the_goods_reader(db):
    p = db.add_product("G-MODE")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    header, _ = db.quote(OFFICER_1, p, "bx", 12, 1)                    # TEST-rate quote
    h, lines = db.as_app("EXEC app.usp_get_quote_goods %s, %s", (header["quote_id"], OFFICER_1))
    assert h == [] and lines == []


def test_catalog_has_every_product_and_no_prices(db):
    rows = db.as_app("EXEC app.usp_product_catalog")[0]
    assert len(rows) == db.one("SELECT COUNT(*) AS n FROM dbo.product")["n"]
    assert set(rows[0]) == {"product_id", "sku_code", "name"}


def test_app_user_cannot_run_the_internal_builder(db):
    with pytest.raises(pymssql.Error) as e:
        db.as_app("DECLARE @q INT; EXEC dbo.usp_quote_build 1, 1, 'bx', 12, 1, 'not_set', @q OUTPUT")
    assert "permission was denied" in str(e.value).lower()


# ---- Migration 011: price comparison with the home warehouse -------------------------------

def ref(db, quote_id):
    return db.one("SELECT home_ref_qty, home_ref_unit_price FROM dbo.quote WHERE quote_id = %s", (quote_id,))


def test_home_full_shows_home_then_two_nearest_with_full_quantity(db):
    officer = real_officer(db, HOME_1)
    p = db.add_product("G-CMP")
    n = db.nearest(HOME_1)
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))          # 20.00
    db.add_stock(p, n[0], qty=1, value=Decimal("10.00"))             # nearest, too little
    db.add_stock(p, n[1], qty=5, value=Decimal("90.00"))             # 18.00
    db.add_stock(p, n[2], qty=5, value=Decimal("120.00"))            # 24.00
    db.add_stock(p, n[3], qty=5, value=Decimal("50.00"))             # cheapest, but third
    header, lines = goods(db, officer, p, "bx", 12, 3)
    assert header["status"] == "quoted"
    assert [l["warehouse_id"] for l in lines] == [HOME_1, n[1], n[2]]
    assert [l["is_home"] for l in lines] == [True, False, False]
    assert [l["unit_price"] for l in lines] == [Decimal("20.00"), Decimal("18.00"), Decimal("24.00")]
    assert header["home_ref_qty"] == 5 and header["home_ref_unit_price"] == Decimal("20.00")
    stored = db.q("SELECT warehouse_id, delivery_charge, road_km FROM dbo.quote_line WHERE quote_id = %s",
                  (header["quote_id"],))
    assert all(r["delivery_charge"] is None for r in stored if r["warehouse_id"] != HOME_1)


def test_home_full_with_no_other_warehouse_is_home_only(db):
    officer = real_officer(db, HOME_1)
    p = db.add_product("G-ALONE")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    header, lines = goods(db, officer, p, "bx", 12, 3)
    assert [l["warehouse_id"] for l in lines] == [HOME_1]


def test_home_partial_gives_reference_price_and_quantity(db):
    officer = real_officer(db, HOME_1)
    p = db.add_product("G-PART")
    n = db.nearest(HOME_1)
    db.add_stock(p, HOME_1, qty=2, value=Decimal("40.00"))           # 20.00, only 2
    db.add_stock(p, n[0], qty=5, value=Decimal("90.00"))
    db.add_stock(p, n[1], qty=5, value=Decimal("120.00"))
    header, lines = goods(db, officer, p, "bx", 12, 3)
    assert header["status"] == "quoted"
    assert [l["warehouse_id"] for l in lines] == [n[0], n[1]]
    assert header["home_ref_qty"] == 2 and header["home_ref_unit_price"] == Decimal("20.00")


@pytest.mark.parametrize("home_stock", ["none", "unpriced"])
def test_no_home_price_to_compare(db, home_stock):
    officer = real_officer(db, HOME_1)
    p = db.add_product(f"G-NOREF{home_stock[:2]}")
    n = db.nearest(HOME_1)
    if home_stock == "unpriced":
        db.add_stock(p, HOME_1, qty=5, value=0)
    db.add_stock(p, n[0], qty=5, value=Decimal("90.00"))
    header, lines = goods(db, officer, p, "bx", 12, 3)
    assert header["home_ref_qty"] is None and header["home_ref_unit_price"] is None
    assert [l["warehouse_id"] for l in lines] == [n[0]]


def test_test_rate_quotes_are_unchanged(db):
    p = db.add_product("G-TRATE")
    n = db.nearest(HOME_1)
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    db.add_stock(p, n[0], qty=5, value=Decimal("50.00"))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 3)
    assert [l["warehouse_id"] for l in lines] == [HOME_1]
    r = ref(db, header["quote_id"])
    assert r["home_ref_qty"] is None and r["home_ref_unit_price"] is None
