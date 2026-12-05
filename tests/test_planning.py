"""Aged-stock and Demand planning agents (app/agents/planning.py) with a fake repo, plus the
database procedures (rolled back). Stock and demand numbers here are made up for the test."""
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from agents.planning import FOOTER, Planning, km  # noqa: E402
from conftest import HOME_1  # noqa: E402

# Warehouses: 1 short (GJ); 2 near (GJ, 20 km); 3 nearer (MP, 10 km); 4 far (GJ, ~400 km); 5 TG (near, not enabled)
WH = [dict(warehouse_id=1, name="W1", district="D", state="Gujarat", state_code="GJ", latitude=22.0, longitude=74.0),
      dict(warehouse_id=2, name="W2", district="D", state="Gujarat", state_code="GJ", latitude=22.18, longitude=74.0),
      dict(warehouse_id=3, name="W3", district="D", state="Madhya Pradesh", state_code="MP", latitude=22.09, longitude=74.0),
      dict(warehouse_id=4, name="W4", district="D", state="Gujarat", state_code="GJ", latitude=25.6, longitude=74.0),
      dict(warehouse_id=5, name="W5", district="D", state="Telangana", state_code="TG", latitude=22.05, longitude=74.0)]
SETTINGS = dict(as_of="2026-12-04", history_days=90, history_from="2026-09-06", history_to="2026-12-04",
                aged_stock_days=90, demand_horizon_days=7, max_delivery_km=D(300), enabled_states="GJ,MP")


def row(w, sellable, avg, age=10, history=True, product=7):
    return dict(warehouse_id=w, product_id=product, sku_code="S7", product="Soap", uom_code="bx", pcs_per_unit=D(12),
                has_history=history, demand_total=D(avg) * 90, history_days=90, avg_daily=D(str(avg)),
                sources="generated", sellable_qty=D(sellable), received_date=None, age_days=age)


class Repo:
    def __init__(self, rows, settings=None):
        self.rows, self.settings = rows, dict(SETTINGS, **(settings or {}))

    def planning_inputs(self):
        return self.rows, WH, [self.settings]

    def aged_stock(self, warehouse_id=None):
        return []


def shortage(report, wid=1):
    w = next(w for w in report["warehouses"] if w["warehouse_id"] == wid)
    return w["shortages"][0]


def test_shortage_is_expected_demand_minus_sellable():
    # W1: 2/day x 7 = 14 expected, 4 sellable -> short 10
    r = Planning(Repo([row(1, 4, 2)])).run()
    x = shortage(r)
    assert x["short_qty"] == 10 and x["expected"] == "14.0" and x["suggestions"] == [] and x["uncovered"] == 10
    assert r["footer"] == FOOTER == "Based on generated demand and stock dates."


def test_source_keeps_what_it_needs_for_its_own_demand():
    # W2 has 30 sellable but expects 3/day x 7 = 21 itself: only 9 spare (open orders are already
    # out of sellable stock, as reservations).
    r = Planning(Repo([row(1, 4, 2), row(2, 30, 3)])).run()
    x = shortage(r)
    assert [(p["from_id"], p["qty"]) for p in x["suggestions"]] == [(2, 9)] and x["uncovered"] == 1


def test_source_with_no_spare_gives_nothing():
    r = Planning(Repo([row(1, 4, 2), row(2, 20, 3)])).run()          # 20 < 21 needed by W2 itself
    assert shortage(r)["suggestions"] == []


def test_aged_first_then_nearest_and_split():
    rows = [row(1, 0, 4),                                              # short 28
            row(3, 100, 0, age=10),                                    # nearest (10 km), fresh
            row(2, 15, 0, age=120)]                                    # 20 km, aged
    x = shortage(Planning(Repo(rows)).run())
    assert [(p["from_id"], p["qty"], p["aged"]) for p in x["suggestions"]] == [(2, 15, True), (3, 13, False)]
    assert x["suggestions"][0]["transfer_cost"] == "not set"


def test_only_enabled_states_and_within_distance():
    rows = [row(1, 0, 4), row(4, 500, 0), row(5, 500, 0, history=False)]   # far GJ; TG not enabled
    assert km((22.0, 74.0), (25.6, 74.0)) > 300
    x = shortage(Planning(Repo(rows)).run())
    assert x["suggestions"] == []
    x = shortage(Planning(Repo(rows, {"enabled_states": "GJ,TG"})).run())
    assert [p["from_id"] for p in x["suggestions"]] == [5]


def test_two_shortages_never_take_the_same_spare_twice():
    rows = [row(1, 0, 2), row(3, 0, 2, product=7), row(2, 20, 0)]       # W1 and W3 both short 14; W2 spare 20
    r = Planning(Repo(rows)).run()
    given = [p["qty"] for w in r["warehouses"] for x in w["shortages"] for p in x["suggestions"] if p["from_id"] == 2]
    assert sum(given) == 20


def test_chat_text_for_the_home_warehouse():
    r = Planning(Repo([row(1, 4, 2), row(2, 30, 3)])).run()
    t = Planning.chat_text(r, 1, "shortages")
    assert "Likely shortages at W1 in the next 7 days" in t and "9 boxes from W2" in t and t.endswith(FOOTER)
    assert "Transfer cost not set" in t


# ---- database (rolled back) ----------------------------------------------------------------------

def test_aged_stock_highest_value_first_and_no_floor(db):
    rows = db.as_app("EXEC app.usp_aged_stock %s", (HOME_1,))[0]
    assert rows and all(r["age_days"] > 90 and r["sellable_qty"] > 0 for r in rows)
    assert "floor_price" not in rows[0]
    values = [r["value"] for r in rows if r["value"] is not None]
    assert values == sorted(values, reverse=True)


def test_aged_threshold_comes_from_the_setting(db):
    n90 = len(db.as_app("EXEC app.usp_aged_stock")[0])
    db.q("EXEC dbo.usp_policy_set 'aged_stock_days', '60', 'pytest', NULL")
    assert len(db.as_app("EXEC app.usp_aged_stock")[0]) > n90


def test_planning_inputs_have_no_prices_and_generated_history(db):
    rows, warehouses, settings = db.as_app("EXEC app.usp_planning_inputs")
    assert not {"floor_price", "unit_price", "value"} & set(rows[0])
    assert settings[0]["history_days"] == 90 and settings[0]["demand_horizon_days"] == 7
    hist = [r for r in rows if r["has_history"]]
    assert hist and {r["sources"] for r in hist} == {"generated"}
    states = {w["warehouse_id"]: w["state"] for w in warehouses}
    assert {states[r["warehouse_id"]] for r in hist} == {"Gujarat", "Madhya Pradesh"}


def test_app_cannot_write_demand_history(db):
    import pymssql
    with pytest.raises(pymssql.Error) as e:
        db.as_app("DELETE dbo.demand_history")
    assert "permission was denied" in str(e.value).lower()


def test_planning_moves_no_stock(db):
    from contextlib import contextmanager
    from repo import Repo as RealRepo

    @contextmanager
    def as_app():
        db.cur.execute("EXECUTE AS USER = 'wh_app'")
        try:
            yield db.conn
        finally:
            db.cur.execute("REVERT")
    before = db.one("SELECT SUM(on_hand_qty) AS a, SUM(reserved_qty) AS b, (SELECT COUNT(*) FROM dbo.stock_movement) AS m, "
                    "(SELECT COUNT(*) FROM dbo.transfer_suggestion) AS t FROM dbo.stock_lot")
    report = Planning(RealRepo(as_app)).run(HOME_1)
    assert report["warehouses"]
    after = db.one("SELECT SUM(on_hand_qty) AS a, SUM(reserved_qty) AS b, (SELECT COUNT(*) FROM dbo.stock_movement) AS m, "
                   "(SELECT COUNT(*) FROM dbo.transfer_suggestion) AS t FROM dbo.stock_lot")
    assert before == after
