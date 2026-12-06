"""Pilot database: SQLite, separate from the MS SQL inventory (which is never touched here).

Path: PILOT_DB_PATH, default app/pilot/data/pilot.db. Created and seeded with the demo data on
first use, so a fresh container (e.g. Cloud Run) starts with it. Reset: python app/pilot/reset.py
(backs the old file up first).
"""
import datetime as dt
import os
import sqlite3
import threading
from pathlib import Path

from pilot import seed_data

HERE = Path(__file__).resolve().parent
DEFAULT_PATH = HERE / "data" / "pilot.db"
_init_lock = threading.Lock()
_ready = set()

SCHEMA = """
CREATE TABLE warehouse (
  warehouse_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  area TEXT NOT NULL,
  is_demo INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE distance (
  from_id TEXT NOT NULL REFERENCES warehouse(warehouse_id),
  to_id TEXT NOT NULL REFERENCES warehouse(warehouse_id),
  km REAL NOT NULL CHECK (km >= 0),
  PRIMARY KEY (from_id, to_id)
);
CREATE TABLE sku (
  sku TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  brand TEXT NOT NULL,
  category TEXT NOT NULL,
  pack TEXT NOT NULL,
  unit TEXT NOT NULL,
  aliases TEXT NOT NULL,
  low_level INTEGER NOT NULL,
  is_demo INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE stock (
  warehouse_id TEXT NOT NULL REFERENCES warehouse(warehouse_id),
  sku TEXT NOT NULL REFERENCES sku(sku),
  qty INTEGER NOT NULL CHECK (qty >= 0),          -- never negative
  updated_at TEXT NOT NULL,
  PRIMARY KEY (warehouse_id, sku)
);
CREATE TABLE quote (
  quote_id TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL,
  sku TEXT NOT NULL REFERENCES sku(sku),
  qty INTEGER NOT NULL CHECK (qty > 0),
  home_id TEXT NOT NULL REFERENCES warehouse(warehouse_id),
  plan_json TEXT NOT NULL,                        -- options and split plan, from code
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE TABLE orders (
  order_id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_code TEXT UNIQUE,
  quote_id TEXT NOT NULL UNIQUE REFERENCES quote(quote_id),   -- one order per quote: no duplicates
  sku TEXT NOT NULL REFERENCES sku(sku),
  qty INTEGER NOT NULL CHECK (qty > 0),
  kind TEXT NOT NULL CHECK (kind IN ('single', 'split')),
  channel TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'placed',
  created_at TEXT NOT NULL
);
CREATE TABLE order_line (
  order_id INTEGER NOT NULL REFERENCES orders(order_id),
  warehouse_id TEXT NOT NULL REFERENCES warehouse(warehouse_id),
  qty INTEGER NOT NULL CHECK (qty > 0),
  PRIMARY KEY (order_id, warehouse_id)
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def path():
    return Path(os.environ.get("PILOT_DB_PATH") or DEFAULT_PATH)


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _seed(con):
    con.executescript(SCHEMA)
    t = iso(now())
    con.executemany("INSERT INTO warehouse (warehouse_id, name, area) VALUES (?, ?, ?)", seed_data.WAREHOUSES)
    for (a, b), km in seed_data.DISTANCES_KM.items():
        con.execute("INSERT INTO distance VALUES (?, ?, ?)", (a, b, km))
        con.execute("INSERT INTO distance VALUES (?, ?, ?)", (b, a, km))
    for w, *_ in seed_data.WAREHOUSES:
        con.execute("INSERT INTO distance VALUES (?, ?, 0)", (w, w))
    wh_ids = [w[0] for w in seed_data.WAREHOUSES]
    for sku, name, brand, cat, pack, unit, aliases, low, qtys in seed_data.SKUS:
        con.execute("INSERT INTO sku (sku, name, brand, category, pack, unit, aliases, low_level) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (sku, name, brand, cat, pack, unit, aliases, low))
        for w, q in zip(wh_ids, qtys):
            con.execute("INSERT INTO stock VALUES (?, ?, ?, ?)", (w, sku, q, t))
    con.execute("INSERT INTO meta VALUES ('label', ?)", (seed_data.DATA_LABEL,))
    con.execute("INSERT INTO meta VALUES ('seeded_at', ?)", (t,))
    # Order codes start at PO-1001 (order_id 1 -> PO-1001).
    con.commit()


def connect():
    """A new connection (one per operation; SQLite handles the locking)."""
    p = path()
    key = str(p)
    if key not in _ready:
        with _init_lock:
            if key not in _ready:
                p.parent.mkdir(parents=True, exist_ok=True)
                fresh = not p.exists()
                con = sqlite3.connect(p)
                if fresh:
                    _seed(con)
                con.close()
                _ready.add(key)
    con = sqlite3.connect(p, timeout=10, isolation_level=None)   # explicit BEGIN for writes
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def reset():
    """Back up the current pilot DB (if any), then recreate the demo data in place. Returns the
    backup path. Works while the app is running (SQLite online backup, then the tables are rebuilt)."""
    p = path()
    backup = None
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        bdir = p.parent / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        backup = bdir / f"pilot_{now():%Y%m%dT%H%M%SZ}.db"
        src, dst = sqlite3.connect(p), sqlite3.connect(backup)
        src.backup(dst)                     # consistent copy even if the app is running
        dst.close()
        src.close()
    con = sqlite3.connect(p, timeout=30)
    con.execute("PRAGMA foreign_keys = OFF")
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                        "AND name NOT LIKE 'sqlite_%'")]
    for t in ("order_line", "orders", "quote", "stock", "distance", "sku", "warehouse", "meta"):
        if t in tables:
            con.execute(f"DROP TABLE {t}")
    con.commit()                        # dropping orders also clears its AUTOINCREMENT counter
    _seed(con)
    con.close()
    _ready.add(str(p))
    return backup
