"""Step 2: search and quote (app.usp_quote, app.usp_get_quote, app.usp_product_variants).

Done when: home stock, two nearest, floor price and unpriced row pass, plus the step 2 rules:
unpriced warehouses are skipped, one option when only one qualifies, latest snapshot only,
never below the floor, and hold/expired stock is not sellable.
All quotes here are for TEST officers and are rolled back.
"""
import datetime as dt
from decimal import Decimal

import pymssql
import pytest

from conftest import HOME_1, OFFICER_1, ceil_paise, delivery, km, sellable

OFFICERS = [(1, 12), (2, 36), (3, 52)]   # TEST officers and their home warehouses


def error_number(excinfo):
    return excinfo.value.args[0]


def assert_home_only(header, lines, home, qty, unit_price):
    assert header["status"] == "quoted"
    assert header["is_test"] is True
    assert len(lines) == 1
    line = lines[0]
    assert line["option_no"] == 1 and line["warehouse_id"] == home
    assert line["delivery_charge"] == 0 and line["distance_km"] == 0
    assert line["unit_price"] == unit_price
    assert line["line_total"] == unit_price * qty
    assert line["option_total"] == unit_price * qty


# ---------------------------------------------------------------- home stock

@pytest.mark.parametrize("officer,home", OFFICERS)
def test_home_stock_quotes_home_only_without_delivery(db, officer, home):
    model = db.stock_model()
    picks = [r for r in model if r["warehouse_id"] == home and r["floor"] is not None
             and r["sellable"] >= 2 and r["pcs_per_unit"] > 0]
    assert picks, f"no priced home stock at warehouse {home}"
    r = min(picks, key=lambda r: r["lot_id"])
    header, lines = db.quote(officer, r["product_id"], r["uom_code"], r["pcs_per_unit"], 2)
    assert_home_only(header, lines, home, 2, ceil_paise(r["floor"]))
    assert header["home_warehouse_id"] == home


# ---------------------------------------------------------------- two nearest

@pytest.mark.parametrize("officer,home", OFFICERS)
def test_two_nearest_priced_warehouses_cheaper_first(db, officer, home):
    model = db.stock_model()
    c = db.coords()
    by_variant = {}
    for r in model:
        by_variant.setdefault((r["product_id"], r["uom_code"], r["pcs_per_unit"]), []).append(r)
    chosen = None
    for key in sorted(by_variant):
        rows = by_variant[key]
        if any(r["warehouse_id"] == home and r["sellable"] > 0 for r in rows):
            continue
        ok = sorted((r for r in rows if r["warehouse_id"] != home and r["is_active"]
                     and r["floor"] is not None and r["sellable"] >= 1),
                    key=lambda r: (km(c[home], c[r["warehouse_id"]]), r["warehouse_id"]))
        if len(ok) >= 3:
            d = [km(c[home], c[r["warehouse_id"]]) for r in ok]
            if d[2] - d[1] > 0.05:          # unambiguous pair of nearest
                chosen = (key, ok[:2])
                break
    assert chosen, "no variant with three priced warehouses away from home"
    (product_id, uom, pcs), nearest = chosen
    header, lines = db.quote(officer, product_id, uom, pcs, 1)

    expected = []
    for r in nearest:
        dist = km(c[home], c[r["warehouse_id"]])
        unit = ceil_paise(r["floor"])
        expected.append((unit + delivery(dist), dist, r["warehouse_id"], unit, delivery(dist)))
    expected.sort()
    assert header["status"] == "quoted"
    assert [l["warehouse_id"] for l in lines] == [e[2] for e in expected]
    for line, (total, dist, wid, unit, charge) in zip(lines, expected):
        assert line["unit_price"] == unit
        assert line["delivery_charge"] == charge
        assert abs(float(line["distance_km"]) - dist) <= 0.006
        assert line["option_total"] == total
    assert [l["option_no"] for l in lines] == [1, 2]
    assert lines[0]["option_total"] <= lines[1]["option_total"]


# ---------------------------------------------------------------- floor price

def test_sellable_and_floor_match_independent_calculation_for_every_lot(db):
    model = {r["lot_id"]: r for r in db.stock_model()}
    rows = db.q("SELECT lot_id, sellable_qty, floor_price FROM dbo.fn_sellable_lots()")
    assert len(rows) == len(model)
    for row in rows:
        m = model[row["lot_id"]]
        assert row["sellable_qty"] == m["sellable"], row
        if m["floor"] is None:
            assert row["floor_price"] is None, row
        else:
            assert abs(row["floor_price"] - Decimal(m["floor"].numerator) / m["floor"].denominator) < Decimal("1e-9")


@pytest.mark.parametrize("pack", ["with_pack_and_loose", "pack_size_zero"])
def test_floor_price_from_real_stock(db, pack):
    model = db.stock_model()
    if pack == "with_pack_and_loose":
        picks = [r for r in model if r["pcs_per_unit"] > 0 and r["available_loose_pcs"] > 0]
    else:
        picks = [r for r in model if r["pcs_per_unit"] == 0]
    picks = [r for r in picks if r["floor"] is not None and r["sellable"] >= 1 and r["is_active"]]
    fractional = [r for r in picks if (r["floor"] * 100).denominator != 1]
    r = min(fractional or picks, key=lambda r: r["lot_id"])
    officer = db.add_officer(r["warehouse_id"], 1)
    header, lines = db.quote(officer, r["product_id"], r["uom_code"], r["pcs_per_unit"], 1)
    assert_home_only(header, lines, r["warehouse_id"], 1, ceil_paise(r["floor"]))
    assert lines[0]["unit_price"] >= lines[0]["floor_price"]


def test_floor_rounds_up_to_the_paisa(db):
    p = db.add_product("ROUND")
    db.add_stock(p, HOME_1, qty=3, value=Decimal("100.00"), pcs=12, loose=6)   # 100*12/42 = 28.571428...
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert_home_only(header, lines, HOME_1, 1, Decimal("28.58"))
    assert lines[0]["floor_price"] == Decimal("28.571429")
    assert lines[0]["price_source"] == "floor"


def test_higher_current_list_price_is_used(db):
    p = db.add_product("LISTHIGH")
    db.add_stock(p, HOME_1, qty=3, value=Decimal("100.00"))                    # floor 33.333...
    db.q("INSERT dbo.price (warehouse_id, product_id, uom_code, pcs_per_unit, unit_price, valid_from) "
         "VALUES (%s, %s, 'bx', 12, 40.00, DATEADD(DAY, -1, CAST(SYSUTCDATETIME() AS DATE)))", (HOME_1, p))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 2)
    assert_home_only(header, lines, HOME_1, 2, Decimal("40.00"))
    assert lines[0]["price_source"] == "price_table"


def test_lower_or_future_list_price_never_goes_below_floor(db):
    p = db.add_product("LISTLOW")
    db.add_stock(p, HOME_1, qty=3, value=Decimal("100.00"))
    db.q("INSERT dbo.price (warehouse_id, product_id, uom_code, pcs_per_unit, unit_price, valid_from) "
         "VALUES (%s, %s, 'bx', 12, 20.00, DATEADD(DAY, -1, CAST(SYSUTCDATETIME() AS DATE))), "
         "       (%s, %s, 'bx', 12, 90.00, DATEADD(DAY, 2, CAST(SYSUTCDATETIME() AS DATE)))",
         (HOME_1, p, HOME_1, p))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert_home_only(header, lines, HOME_1, 1, Decimal("33.34"))
    assert lines[0]["price_source"] == "floor"


def test_quote_line_below_floor_is_refused_by_the_database(db):
    p = db.add_product("BELOW")
    db.add_stock(p, HOME_1, qty=3, value=Decimal("100.00"))
    header, _ = db.quote(OFFICER_1, p, "bx", 12, 1)
    lot = db.one("SELECT lot_id FROM dbo.stock_lot WHERE product_id = %s", (p,))["lot_id"]
    with pytest.raises(pymssql.Error) as e:
        db.q("""INSERT dbo.quote_line (quote_id, option_no, warehouse_id, lot_id, qty, floor_price, unit_price,
                  price_source, line_total, distance_km, road_km, delivery_charge)
                VALUES (%s, 2, %s, %s, 1, 33.333333, 33.33, 'floor', 33.33, 0, 0, 0)""",
             (header["quote_id"], HOME_1, lot))
    assert "ck_quote_line_not_below_floor" in str(e.value)


# ---------------------------------------------------------------- unpriced row

def test_unpriced_row_is_flagged_for_manual_pricing(db):
    p = db.add_product("UNPRICED")
    db.add_stock(p, HOME_1, qty=10, value=0)
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 4)
    assert header["status"] == "needs_manual_price"
    assert lines == []
    assert header["total_sellable_qty"] == 10 and header["short_qty"] is None
    assert db.one("SELECT COUNT(*) AS n FROM dbo.unmet_demand WHERE product_id = %s", (p,))["n"] == 0


@pytest.mark.parametrize("bad", ["negative_value", "negative_qty", "negative_loose"])
def test_negative_figures_are_unpriced(db, bad):
    p = db.add_product(f"NEG{bad[:6]}")
    db.add_stock(p, HOME_1, qty=10, value=-5 if bad == "negative_value" else 100)
    # The lot has stock; the snapshot row carries the negative figure.
    if bad == "negative_qty":
        db.q("UPDATE dbo.stock_snapshot SET available_qty = -2 WHERE product_id = %s", (p,))
    if bad == "negative_loose":
        db.q("UPDATE dbo.stock_snapshot SET available_loose_pcs = -1 WHERE product_id = %s", (p,))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert header["status"] == "needs_manual_price" and lines == []


# ---------------------------------------------------------------- rule: skip unpriced, continue

def test_unpriced_home_and_unpriced_nearest_are_skipped(db):
    p = db.add_product("SKIP")
    n = db.nearest(HOME_1)
    db.add_stock(p, HOME_1, qty=10, value=0)                       # home: full quantity, unpriced
    db.add_stock(p, n[0], qty=10, value=0)                         # nearest: unpriced
    db.add_stock(p, n[1], qty=10, value=Decimal("1200.00"))        # 120.00 a unit
    db.add_stock(p, n[2], qty=10, value=Decimal("1000.00"))        # 100.00 a unit
    db.add_stock(p, n[3], qty=10, value=Decimal("500.00"))         # cheapest, but third nearest priced
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 5)
    c = db.coords()
    expected = sorted(((Decimal(u) * 5 + delivery(km(c[HOME_1], c[w])), km(c[HOME_1], c[w]), w)
                       for w, u in ((n[1], "120.00"), (n[2], "100.00"))))
    assert header["status"] == "quoted"
    assert [l["warehouse_id"] for l in lines] == [e[2] for e in expected]
    assert [l["option_total"] for l in lines] == [e[0] for e in expected]


def test_needs_manual_price_only_when_no_full_quantity_can_be_priced(db):
    p = db.add_product("MANUAL")
    n = db.nearest(HOME_1)
    db.add_stock(p, HOME_1, qty=10, value=0)                       # full, unpriced
    db.add_stock(p, n[0], qty=2, value=Decimal("200.00"))          # priced, but not the full quantity
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 5)
    assert header["status"] == "needs_manual_price" and lines == []
    # Add a priced warehouse with the full quantity: now it is quoted from there.
    db.add_stock(p, n[5], qty=6, value=Decimal("600.00"))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 5)
    assert header["status"] == "quoted"
    assert [l["warehouse_id"] for l in lines] == [n[5]]


# ---------------------------------------------------------------- rule: one option when only one qualifies

def test_one_option_when_only_one_warehouse_qualifies(db):
    p = db.add_product("ONE")
    n = db.nearest(HOME_1)
    db.add_stock(p, n[3], qty=4, value=Decimal("400.00"))
    db.add_stock(p, n[0], qty=1, value=Decimal("100.00"))          # too little
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 3)
    c = db.coords()
    assert header["status"] == "quoted"
    assert len(lines) == 1 and lines[0]["warehouse_id"] == n[3]
    assert lines[0]["delivery_charge"] == delivery(km(c[HOME_1], c[n[3]]))
    assert lines[0]["option_total"] == Decimal("300.00") + delivery(km(c[HOME_1], c[n[3]]))


# ---------------------------------------------------------------- rule: latest snapshot only

def test_only_the_latest_snapshot_date_is_used(db):
    latest = db.latest_date()
    older = latest - dt.timedelta(days=7)
    p = db.add_product("LATEST")
    db.add_stock(p, HOME_1, qty=10, value=Decimal("99990.00"), snapshot_date=older, lot=False)
    db.add_stock(p, HOME_1, qty=10, value=Decimal("120.00"))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert header["snapshot_date"] == latest
    assert_home_only(header, lines, HOME_1, 1, Decimal("12.00"))


def test_lot_with_only_an_older_snapshot_is_not_sellable(db):
    older = db.latest_date() - dt.timedelta(days=7)
    p = db.add_product("OLDONLY")
    db.add_stock(p, HOME_1, qty=10, value=Decimal("120.00"), snapshot_date=older)
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert header["status"] == "unavailable" and lines == []
    assert header["total_sellable_qty"] == 0 and header["short_qty"] == 1


# ---------------------------------------------------------------- hold, expired, reserved

def test_hold_and_expired_pieces_are_not_sellable(db):
    p = db.add_product("HOLD")
    # pack 12: hold 15 pcs -> 2 units, expired 1 pc -> 1 unit; 10 - 2 - 1 = 7 sellable
    db.add_stock(p, HOME_1, qty=10, value=Decimal("1000.00"), pcs=12, hold=15, expired=1)
    assert db.one("SELECT sellable_qty FROM dbo.fn_sellable_lots() WHERE product_id = %s",
                  (p,))["sellable_qty"] == sellable(10, 0, 15, 1, 12) == 7
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 7)
    assert_home_only(header, lines, HOME_1, 7, Decimal("100.00"))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 8)
    assert header["status"] == "unavailable" and header["short_qty"] == 1


def test_hold_and_expired_with_pack_size_zero_are_subtracted_as_units(db):
    p = db.add_product("HOLD0")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("500.00"), uom="pcs", pcs=0, hold=1, expired=1)
    assert db.one("SELECT sellable_qty FROM dbo.fn_sellable_lots() WHERE product_id = %s",
                  (p,))["sellable_qty"] == 3
    header, lines = db.quote(OFFICER_1, p, "pcs", 0, 3)
    assert_home_only(header, lines, HOME_1, 3, Decimal("100.00"))
    header, lines = db.quote(OFFICER_1, p, "pcs", 0, 4)
    assert header["status"] == "unavailable" and header["short_qty"] == 1


def test_sellable_never_goes_below_zero(db):
    p = db.add_product("HOLDMAX")
    db.add_stock(p, HOME_1, qty=2, value=Decimal("200.00"), pcs=12, hold=100)   # 9 units held
    assert db.one("SELECT sellable_qty FROM dbo.fn_sellable_lots() WHERE product_id = %s",
                  (p,))["sellable_qty"] == 0
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert header["status"] == "unavailable"
    assert header["total_sellable_qty"] == 0 and header["short_qty"] == 1


def test_reserved_stock_is_not_sellable(db):
    p = db.add_product("RESERVED")
    db.add_stock(p, HOME_1, qty=10, value=Decimal("1000.00"), reserved=4)
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 6)
    assert_home_only(header, lines, HOME_1, 6, Decimal("100.00"))
    header, _ = db.quote(OFFICER_1, p, "bx", 12, 7)
    assert header["status"] == "unavailable" and header["short_qty"] == 1


# ---------------------------------------------------------------- statuses and unmet demand

def test_short_everywhere_records_unmet_demand_with_quantity_short(db):
    model = db.stock_model()
    totals = {}
    for r in model:
        if r["is_active"]:
            k = (r["product_id"], r["uom_code"], r["pcs_per_unit"])
            totals[k] = totals.get(k, 0) + r["sellable"]
    key, total = min(((k, t) for k, t in totals.items() if t > 0), key=lambda kt: kt[0])
    header, lines = db.quote(OFFICER_1, *key, total + 5)
    assert header["status"] == "unavailable" and lines == []
    assert header["total_sellable_qty"] == total and header["short_qty"] == 5
    row = db.one("SELECT * FROM dbo.unmet_demand WHERE quote_id = %s", (header["quote_id"],))
    assert row["short_qty"] == 5 and row["requested_qty"] == total + 5
    assert row["user_id"] == OFFICER_1 and row["warehouse_id"] == HOME_1 and row["is_test"] is True
    assert (row["product_id"], row["uom_code"], row["pcs_per_unit"]) == key


def test_spread_stock_is_no_single_warehouse_and_not_unmet(db):
    p = db.add_product("SPREAD")
    n = db.nearest(HOME_1)
    db.add_stock(p, n[0], qty=3, value=Decimal("300.00"))
    db.add_stock(p, n[1], qty=3, value=Decimal("300.00"))
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 5)
    assert header["status"] == "no_single_warehouse" and lines == []
    assert header["total_sellable_qty"] == 6 and header["short_qty"] is None
    assert db.one("SELECT COUNT(*) AS n FROM dbo.unmet_demand WHERE product_id = %s", (p,))["n"] == 0


def test_product_never_stocked_is_unavailable(db):
    p = db.add_product("NONE")
    header, lines = db.quote(OFFICER_1, p, "bx", 12, 2)
    assert header["status"] == "unavailable" and header["short_qty"] == 2 and lines == []


# ---------------------------------------------------------------- input checks

@pytest.mark.parametrize("qty", [0, -1, Decimal("1.5")])
def test_quantity_must_be_a_whole_number_above_zero(db, qty):
    p = db.add_product("QTY")
    with pytest.raises(pymssql.Error) as e:
        db.quote(OFFICER_1, p, "bx", 12, qty)
    assert error_number(e) == 50601


def test_unknown_product_is_refused(db):
    with pytest.raises(pymssql.Error) as e:
        db.quote(OFFICER_1, -1, "bx", 12, 1)
    assert error_number(e) == 50603


def test_unknown_officer_is_refused(db):
    with pytest.raises(pymssql.Error) as e:
        db.quote(-1, 1, "bx", 12, 1)
    assert error_number(e) == 50602


# ---------------------------------------------------------------- expiry and ownership

def test_quote_is_valid_for_15_minutes(db):
    p = db.add_product("EXPIRY")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("500.00"))
    header, _ = db.quote(OFFICER_1, p, "bx", 12, 1)
    assert header["expires_at"] - header["created_at"] == dt.timedelta(minutes=15)
    assert header["is_expired"] is False
    db.q("UPDATE dbo.quote SET created_at = DATEADD(MINUTE, -20, created_at), "
         "expires_at = DATEADD(MINUTE, -20, expires_at) WHERE quote_id = %s", (header["quote_id"],))
    again, lines = db.as_app("EXEC app.usp_get_quote %s, %s", (header["quote_id"], OFFICER_1))
    assert again[0]["is_expired"] is True and len(lines) == 1


def test_a_quote_is_returned_only_to_its_officer(db):
    p = db.add_product("OWNER")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("500.00"))
    header, _ = db.quote(OFFICER_1, p, "bx", 12, 1)
    other, lines = db.as_app("EXEC app.usp_get_quote %s, %s", (header["quote_id"], 2))
    assert other == [] and lines == []


# ---------------------------------------------------------------- product search

def test_product_variants_exact_sku_first_with_home_stock(db):
    model = db.stock_model()
    r = min((r for r in model if r["warehouse_id"] == HOME_1 and r["sellable"] > 0),
            key=lambda r: r["lot_id"])
    sku = db.one("SELECT sku_code FROM dbo.product WHERE product_id = %s", (r["product_id"],))["sku_code"]
    rows = db.as_app("EXEC app.usp_product_variants %s, %s", (sku, OFFICER_1))[0]
    assert rows and rows[0]["product_id"] == r["product_id"]
    mine = [x for x in rows if (x["product_id"], x["uom_code"], x["pcs_per_unit"])
            == (r["product_id"], r["uom_code"], r["pcs_per_unit"])]
    assert len(mine) == 1 and mine[0]["home_sellable_qty"] == r["sellable"]
    expected_total = sum(m["sellable"] for m in model if m["is_active"] and
                         (m["product_id"], m["uom_code"], m["pcs_per_unit"])
                         == (r["product_id"], r["uom_code"], r["pcs_per_unit"]))
    assert mine[0]["total_sellable_qty"] == expected_total


def test_product_variants_finds_test_product_by_name_and_treats_wildcards_literally(db):
    p = db.add_product("FINDME")
    db.add_stock(p, HOME_1, qty=4, value=Decimal("400.00"))
    rows = db.as_app("EXEC app.usp_product_variants %s", ("step 2 product FINDME",))[0]
    assert [x["product_id"] for x in rows] == [p]
    assert rows[0]["home_sellable_qty"] is None            # no officer given
    wild = db.as_app("EXEC app.usp_product_variants %s", ("%_%",))[0]
    assert all("%_%" in x["name"] or "%_%" == x["sku_code"] for x in wild)


def test_product_variants_needs_two_characters(db):
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC app.usp_product_variants %s", (" a ",))
    assert error_number(e) == 50611


# ---------------------------------------------------------------- permissions

def test_real_app_login_can_quote_and_rollback_saves_nothing():
    from common import connect
    admin = connect("admin")
    cur = admin.cursor()
    cur.execute("SELECT COUNT(*) FROM dbo.quote")
    before = cur.fetchone()[0]
    cur.execute("""SELECT TOP 1 product_id, uom_code, pcs_per_unit FROM dbo.fn_sellable_lots()
                   WHERE warehouse_id = 12 AND sellable_qty >= 1 AND floor_price IS NOT NULL ORDER BY lot_id""")
    product_id, uom, pcs = cur.fetchone()
    admin.rollback()
    app = connect("app")
    try:
        c2 = app.cursor(as_dict=True)
        c2.execute("EXEC app.usp_quote %s, %s, %s, %s, %s", (OFFICER_1, product_id, uom, pcs, 1))
        header = c2.fetchall()
        assert header[0]["status"] == "quoted" and header[0]["is_test"] is True
        app.rollback()
    finally:
        app.close()
    cur.execute("SELECT COUNT(*) FROM dbo.quote")
    assert cur.fetchone()[0] == before
    admin.close()


@pytest.mark.parametrize("sql", [
    "SELECT TOP 1 * FROM dbo.quote",
    "SELECT TOP 1 * FROM dbo.fn_sellable_lots()",
    "INSERT dbo.unmet_demand (product_id, uom_code, requested_qty) VALUES (1, 'bx', 1)",
    "UPDATE dbo.quote_line SET unit_price = 1 WHERE 1 = 0",
])
def test_app_user_cannot_touch_quote_tables_or_functions_directly(db, sql):
    with pytest.raises(pymssql.Error) as e:
        db.as_app(sql)
    assert "permission was denied" in str(e.value).lower()
