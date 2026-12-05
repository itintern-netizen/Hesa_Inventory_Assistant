"""Migration 013: policy settings, the area limits on goods-only quotes, and the split suggestion.

Every test runs in one transaction that is rolled back (see conftest.py). Procedures are called as
the restricted app user where the app would call them. Officers here are created in the
transaction and rolled back.
"""
from decimal import Decimal

import pymssql
import pytest

from conftest import HOME_1, OFFICER_1

FORBIDDEN = {"floor_price", "delivery_charge", "road_km", "option_total", "delivery_rate_id", "price_source"}
JHABUA, MAHISAGAR = 36, 16             # nearest to GJ-Dahod (12): MP 52.9 km, GJ 55.8 km


def real_officer(db, home_id=HOME_1, n=1):
    return db.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) "
                  "OUTPUT inserted.user_id AS id VALUES (%s, %s, 'field_officer', %s, 0)",
                  (f"Rolled-back officer {n}", f"+9100000007{n:02d}", home_id))["id"]


def set_policy(db, key, value, reason=None):
    return db.one("EXEC dbo.usp_policy_set %s, %s, %s, %s", (key, value, "pytest", reason))


def goods(db, user, p, qty, uom="bx", pcs=12):
    header, lines = db.as_app("EXEC app.usp_quote_goods %s, %s, %s, %s, %s", (user, p, uom, pcs, qty))
    for row in header + lines:
        assert not FORBIDDEN & set(row)
    return header[0], lines


def split(db, user, p, qty, uom="bx", pcs=12):
    header, lines = db.as_app("EXEC app.usp_split_goods %s, %s, %s, %s, %s", (user, p, uom, pcs, qty))
    for row in header + lines:
        assert not FORBIDDEN & set(row)
    return header[0], lines


def far_warehouse(db, state):
    return db.one("SELECT TOP 1 warehouse_id FROM dbo.warehouse WHERE state = %s AND is_active = 1 "
                  "ORDER BY warehouse_id", (state,))["warehouse_id"]


# ---- settings ------------------------------------------------------------------------------

def test_settings_as_configured_and_unset_ones_empty(db):
    rows = {r["rule_key"]: r for r in db.as_app("EXEC app.usp_policy_get")[0]}
    assert {k: rows[k]["rule_value"] for k in rows} == {
        "max_delivery_km": "300", "enabled_states": "GJ,MP", "quote_valid_minutes": "15",
        "min_order_qty": None, "approval_limit_rs": None, "delivery_time_days": None,
        "allow_interstate_transfer": None,
        "order_hold_hours": "24", "aged_stock_days": "90", "demand_horizon_days": "7"}      # 015, 017


def test_app_cannot_change_settings(db):
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC dbo.usp_policy_set 'max_delivery_km', '999', 'app', NULL")
    assert "permission was denied" in str(e.value).lower()


def test_app_cannot_update_the_table(db):
    with pytest.raises(pymssql.Error) as e:
        db.as_app("UPDATE dbo.policy_rule SET rule_value = '999' WHERE rule_key = 'max_delivery_km'")
    assert "permission was denied" in str(e.value).lower()


@pytest.mark.parametrize("key, value, code", [
    ("max_delivery_km", "abc", 50625), ("max_delivery_km", "-5", 50625), ("max_delivery_km", "0", 50625),
    ("max_delivery_km", "1.234", 50625), ("max_delivery_km", "9000", 50624),
    ("quote_valid_minutes", "0", 50623), ("quote_valid_minutes", "2.5", 50623), ("quote_valid_minutes", "5000", 50624),
    ("enabled_states", "GJ,XX", 50627), ("enabled_states", "GJ,,MP", 50627), ("enabled_states", "GJ,gj", 50627),
    ("allow_interstate_transfer", "maybe", 50626), ("min_order_qty", "0", 50623),
    ("quote_valid_minutes", None, 50622), ("enabled_states", "", 50622), ("no_such_key", "1", 50620),
])
def test_invalid_values_are_refused(db, key, value, code):
    with pytest.raises(pymssql.Error) as e:
        set_policy(db, key, value)
    assert e.value.args[0] == code


def test_change_is_normalised_and_recorded(db):
    before = db.one("SELECT COUNT(*) AS n FROM dbo.policy_rule_history")["n"]
    r = set_policy(db, "enabled_states", " mp , gj ,tg", reason="test")
    assert r["new_value"] == "GJ,MP,TG" and r["old_value"] == "GJ,MP" and r["changed"] is True
    h = db.one("SELECT TOP 1 * FROM dbo.policy_rule_history ORDER BY history_id DESC")
    assert (h["rule_key"], h["old_value"], h["new_value"], h["changed_by"], h["reason"]) == \
        ("enabled_states", "GJ,MP", "GJ,MP,TG", "pytest", "test")
    assert set_policy(db, "enabled_states", "GJ,MP,TG")["changed"] is False          # no change, no row
    assert db.one("SELECT COUNT(*) AS n FROM dbo.policy_rule_history")["n"] == before + 1


def test_optional_setting_can_be_set_and_cleared(db):
    assert set_policy(db, "approval_limit_rs", "50000.50")["new_value"] == "50000.50"
    assert set_policy(db, "approval_limit_rs", "50000.00")["new_value"] == "50000"
    assert set_policy(db, "allow_interstate_transfer", "FALSE")["new_value"] == "false"
    assert set_policy(db, "approval_limit_rs", None)["new_value"] is None


def test_settings_cannot_be_deleted(db):
    with pytest.raises(pymssql.Error) as e:
        db.q("DELETE dbo.policy_rule WHERE rule_key = 'min_order_qty'")
    assert e.value.args[0] == 50629


def test_direct_update_is_still_recorded(db):
    db.q("UPDATE dbo.policy_rule SET rule_value = '200' WHERE rule_key = 'max_delivery_km'")
    h = db.one("SELECT TOP 1 * FROM dbo.policy_rule_history ORDER BY history_id DESC")
    assert (h["old_value"], h["new_value"]) == ("300", "200")


# ---- goods-only quotes apply the area limits ------------------------------------------------

def test_other_state_is_left_out_when_not_enabled(db):
    officer = real_officer(db)
    p = db.add_product("P-STATE")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    db.add_stock(p, JHABUA, qty=5, value=Decimal("90.00"))
    db.add_stock(p, MAHISAGAR, qty=5, value=Decimal("80.00"))
    _, lines = goods(db, officer, p, 3)
    assert [l["warehouse_id"] for l in lines] == [HOME_1, JHABUA, MAHISAGAR]
    set_policy(db, "enabled_states", "GJ")
    header, lines = goods(db, officer, p, 3)
    assert [l["warehouse_id"] for l in lines] == [HOME_1, MAHISAGAR]
    assert header["policy_states"] == "GJ" and header["policy_max_km"] == Decimal("300")


def test_distance_limit_is_straight_line_from_home(db):
    officer = real_officer(db)
    p = db.add_product("P-DIST")
    db.add_stock(p, JHABUA, qty=5, value=Decimal("90.00"))           # 52.9 km
    db.add_stock(p, MAHISAGAR, qty=5, value=Decimal("80.00"))        # 55.8 km
    set_policy(db, "max_delivery_km", "55")
    _, lines = goods(db, officer, p, 3)
    assert [l["warehouse_id"] for l in lines] == [JHABUA]


def test_home_always_counts(db):
    officer = real_officer(db)
    p = db.add_product("P-HOME")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    set_policy(db, "enabled_states", "MP")                           # home is in GJ
    set_policy(db, "max_delivery_km", "1")
    header, lines = goods(db, officer, p, 3)
    assert header["status"] == "quoted" and [l["warehouse_id"] for l in lines] == [HOME_1]


def test_full_quantity_only_outside_the_area(db):
    officer = real_officer(db)
    p = db.add_product("P-OUT")
    far = far_warehouse(db, "Telangana")
    db.add_stock(p, far, qty=9, value=Decimal("90.00"))
    header, lines = goods(db, officer, p, 3)
    assert header["status"] == "outside_policy" and lines == []
    s, parts = split(db, officer, p, 3)
    assert parts == [] and s["covered_qty"] == 0 and s["outside_policy_qty"] == 9
    assert db.one("SELECT COUNT(*) AS n FROM dbo.unmet_demand WHERE quote_id = %s", (header["quote_id"],))["n"] == 0


def test_quote_validity_comes_from_the_setting(db):
    officer = real_officer(db)
    p = db.add_product("P-VALID")
    db.add_stock(p, HOME_1, qty=5, value=Decimal("100.00"))
    set_policy(db, "quote_valid_minutes", "30")
    header, _ = goods(db, officer, p, 1)
    assert (header["expires_at"] - header["created_at"]).total_seconds() == 30 * 60


# ---- split suggestion -------------------------------------------------------------------------

def test_split_from_nearest_within_the_area_nothing_reserved(db):
    officer = real_officer(db)
    p = db.add_product("P-SPLIT")
    db.add_stock(p, HOME_1, qty=2, value=Decimal("40.00"))           # 20.00
    db.add_stock(p, JHABUA, qty=2, value=Decimal("45.00"))           # 22.50
    db.add_stock(p, MAHISAGAR, qty=4, value=Decimal("100.00"))       # 25.00
    db.add_stock(p, far_warehouse(db, "Telangana"), qty=4, value=Decimal("40.00"))   # outside, not full
    header, lines = goods(db, officer, p, 5)
    assert header["status"] == "no_single_warehouse" and lines == []
    reserved_before = db.one("SELECT SUM(reserved_qty) AS r FROM dbo.stock_lot")["r"]
    quotes_before = db.one("SELECT COUNT(*) AS n FROM dbo.quote")["n"]
    s, parts = split(db, officer, p, 5)
    assert [(x["warehouse_id"], x["qty"], x["unit_price"], x["goods_total"]) for x in parts] == [
        (HOME_1, 2, Decimal("20.00"), Decimal("40.00")), (JHABUA, 2, Decimal("22.50"), Decimal("45.00")),
        (MAHISAGAR, 1, Decimal("25.00"), Decimal("25.00"))]
    assert parts[0]["is_home"] is True and s["covered_qty"] == 5 and s["parts"] == 3
    assert s["outside_policy_qty"] == 4
    assert db.one("SELECT SUM(reserved_qty) AS r FROM dbo.stock_lot")["r"] == reserved_before
    assert db.one("SELECT COUNT(*) AS n FROM dbo.quote")["n"] == quotes_before


def test_split_price_never_below_floor(db):
    officer = real_officer(db)
    p = db.add_product("P-SFLOOR")
    db.add_stock(p, HOME_1, qty=3, value=Decimal("100.00"))          # floor 33.333.. -> 33.34
    db.add_stock(p, JHABUA, qty=3, value=Decimal("100.00"))
    db.q("INSERT dbo.price (warehouse_id, product_id, uom_code, pcs_per_unit, unit_price, valid_from) "
         "VALUES (%s, %s, 'bx', 12, 10.00, '2000-01-01')", (JHABUA, p))   # list price below floor: ignored
    _, parts = split(db, officer, p, 4)
    assert [x["unit_price"] for x in parts] == [Decimal("33.34"), Decimal("33.34")]


def test_split_is_for_real_officers_only(db):
    with pytest.raises(pymssql.Error) as e:
        db.as_app("EXEC app.usp_split_goods %s, %s, %s, %s, %s", (OFFICER_1, 1, "bx", 12, 1))
    assert e.value.args[0] == 50612
