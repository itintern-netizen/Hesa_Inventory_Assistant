"""Shared fixtures for the step 2 tests.

Every test runs on one admin connection inside a transaction that is rolled back at the end, so
nothing is saved. Procedures are called as the restricted app user (EXECUTE AS USER = 'wh_app'),
so they run with the app login's real permissions. Fixture rows are named TEST.
Expected values are computed here in Python, independently of the SQL.
"""
import math
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "db"))
from common import connect  # noqa: E402

OFFICER_1 = 1          # TEST Officer 1 (Dahod), home warehouse 12
HOME_1 = 12


# ---------- independent reference calculations ----------

def km(a, b):
    """Haversine, radius 6371 km (same formula as db/geo_pincodes.py)."""
    (la1, lo1), (la2, lo2) = [(math.radians(x), math.radians(y)) for x, y in (a, b)]
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def exact_floor(value, qty, loose, pcs):
    """Floor price per unit as an exact fraction, or None when unpriced."""
    value, qty, loose, pcs = (Fraction(Decimal(str(x))) for x in (value, qty, loose, pcs))
    if qty <= 0 or value <= 0 or loose < 0:
        return None
    return value * pcs / (qty * pcs + loose) if pcs > 0 else value / qty


def ceil_paise(f):
    """Exact ceiling of a Fraction to 2 decimals."""
    return (Decimal(math.ceil(f * 100)) / 100).quantize(Decimal("0.01"))


def selling_price(floor, list_price=None):
    """Floor rounded up to the paisa, or a higher list price."""
    if list_price is not None and Fraction(Decimal(str(list_price))) > floor:
        return Decimal(str(list_price))
    return ceil_paise(floor)


def units(pieces, pcs):
    pieces, pcs = Decimal(str(pieces)), Decimal(str(pcs))
    return Decimal(math.ceil(pieces / pcs)) if pcs > 0 else pieces


def sellable(on_hand, reserved, hold, expired, pcs):
    raw = Decimal(str(on_hand)) - Decimal(str(reserved)) - units(hold, pcs) - units(expired, pcs)
    return max(Decimal(math.floor(raw)), Decimal(0))


def delivery(distance_km, base=500, per_km=15, road_factor=1.3):
    return Decimal(math.ceil(round(base + per_km * distance_km * road_factor, 6)))


# ---------- database helper ----------

class Db:
    def __init__(self, conn):
        self.conn = conn
        self.cur = conn.cursor(as_dict=True)

    def q(self, sql, params=()):
        """Run as sa; return rows of the first result set (or [] when there is none)."""
        self.cur.execute(sql, params)
        try:
            return self.cur.fetchall()
        except Exception:
            return []

    def one(self, sql, params=()):
        rows = self.q(sql, params)
        assert len(rows) == 1, rows
        return rows[0]

    def as_app(self, sql, params=()):
        """Run as the restricted app user; return every result set as a list of rows."""
        self.cur.execute("EXECUTE AS USER = 'wh_app'")
        try:
            self.cur.execute(sql, params)
            sets = []
            while True:
                try:
                    sets.append(self.cur.fetchall())
                except Exception:
                    sets.append([])
                if not self.cur.nextset():
                    break
            return sets
        finally:
            try:
                self.cur.execute("REVERT")
            except Exception:
                pass

    def quote(self, user_id, product_id, uom, pcs, qty):
        header, lines = self.as_app("EXEC app.usp_quote %s, %s, %s, %s, %s",
                                    (user_id, product_id, uom, pcs, qty))
        assert len(header) == 1
        return header[0], lines

    # ----- TEST fixtures (rolled back with the test) -----

    def latest_date(self):
        return self.one("SELECT MAX(snapshot_date) AS d FROM dbo.stock_snapshot")["d"]

    def add_product(self, tag):
        return self.one("INSERT dbo.product (sku_code, name) OUTPUT inserted.product_id AS id "
                        "VALUES (%s, %s)", (f"TEST-S2-{tag}", f"TEST step 2 product {tag}"))["id"]

    def add_stock(self, product_id, warehouse_id, qty, value, uom="bx", pcs=12, loose=0,
                  hold=0, expired=0, reserved=0, snapshot_date=None, lot=True):
        d = snapshot_date or self.latest_date()
        self.q("""INSERT dbo.stock_snapshot (snapshot_date, warehouse_id, product_id, uom_code, pcs_per_unit,
                    issued_qty, issued_value, outward_qty, outward_loose_pcs, outward_value,
                    available_qty, available_loose_pcs, available_value, hold_qty_pcs, expired_damaged_qty)
                  VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 0, 0, %s, %s, %s, %s, %s)""",
               (d, warehouse_id, product_id, uom, pcs, qty, value, qty, loose, value, hold, expired))
        if lot:
            self.q("""INSERT dbo.stock_lot (warehouse_id, product_id, uom_code, pcs_per_unit, on_hand_qty,
                        on_hand_loose_pcs, reserved_qty, reserved_loose_pcs)
                      VALUES (%s, %s, %s, %s, %s, %s, %s, 0)""",
                   (warehouse_id, product_id, uom, pcs, qty, loose, reserved))

    def add_officer(self, home_id, n):
        return self.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) "
                        "OUTPUT inserted.user_id AS id VALUES (%s, %s, 'field_officer', %s, 1)",
                        (f"TEST Officer S2-{n}", f"+9100000009{n:02d}", home_id))["id"]

    def coords(self):
        return {r["warehouse_id"]: (float(r["latitude"]), float(r["longitude"]))
                for r in self.q("SELECT warehouse_id, latitude, longitude FROM dbo.warehouse "
                                "WHERE is_active = 1 AND latitude IS NOT NULL")}

    def nearest(self, home_id, exclude=()):
        """Other active warehouses by distance from home_id (Python haversine)."""
        c = self.coords()
        return sorted((w for w in c if w != home_id and w not in exclude),
                      key=lambda w: (km(c[home_id], c[w]), w))

    def stock_model(self):
        """Every lot with its latest snapshot row, as computed independently in Python."""
        rows = self.q("""
            SELECT l.lot_id, l.warehouse_id, l.product_id, l.uom_code, l.pcs_per_unit, l.on_hand_qty,
                   l.reserved_qty, s.available_qty, s.available_loose_pcs, s.available_value,
                   s.hold_qty_pcs, s.expired_damaged_qty, w.is_active,
                   CASE WHEN s.warehouse_id IS NULL THEN 0 ELSE 1 END AS has_snapshot
            FROM dbo.stock_lot l
            JOIN dbo.warehouse w ON w.warehouse_id = l.warehouse_id
            LEFT JOIN dbo.stock_snapshot s ON s.snapshot_date = (SELECT MAX(snapshot_date) FROM dbo.stock_snapshot)
                 AND s.warehouse_id = l.warehouse_id AND s.product_id = l.product_id
                 AND s.uom_code = l.uom_code AND s.pcs_per_unit = l.pcs_per_unit""")
        for r in rows:
            if r["has_snapshot"]:
                r["sellable"] = sellable(r["on_hand_qty"], r["reserved_qty"], r["hold_qty_pcs"],
                                         r["expired_damaged_qty"], r["pcs_per_unit"])
                r["floor"] = exact_floor(r["available_value"], r["available_qty"],
                                         r["available_loose_pcs"], r["pcs_per_unit"])
            else:
                r["sellable"], r["floor"] = Decimal(0), None
        return rows


def counts(conn):
    cur = conn.cursor()
    cur.execute("""SELECT (SELECT COUNT(*) FROM dbo.quote), (SELECT COUNT(*) FROM dbo.quote_line),
                          (SELECT COUNT(*) FROM dbo.unmet_demand), (SELECT COUNT(*) FROM dbo.price),
                          (SELECT COUNT(*) FROM dbo.product), (SELECT COUNT(*) FROM dbo.stock_lot),
                          (SELECT COUNT(*) FROM dbo.stock_snapshot), (SELECT COUNT(*) FROM dbo.app_user),
                          (SELECT SUM(reserved_qty) FROM dbo.stock_lot)""")
    row = cur.fetchone()
    conn.rollback()
    return row


@pytest.fixture(scope="session", autouse=True)
def nothing_saved():
    """Fail the run if any test leaves rows behind."""
    conn = connect("admin")
    before = counts(conn)
    yield
    after = counts(conn)
    conn.close()
    assert after == before, f"tests changed the database: before {before}, after {after}"


@pytest.fixture
def db():
    conn = connect("admin")
    try:
        yield Db(conn)
    finally:
        try:
            conn.rollback()     # an error test may already have been rolled back by the server
        except Exception:
            pass
        conn.close()
