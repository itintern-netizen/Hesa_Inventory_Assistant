"""Load the warehouse master and the stock report into the inventory database.

Run from any folder:
  python3 db/load.py --date YYYY-MM-DD --dry-run
  python3 db/load.py --date YYYY-MM-DD
"""
import argparse
import datetime as dt
import os
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# Never loaded: a test warehouse and two head-office reconciliation ledgers.
EXCLUDED = {"tg-hyd-wh-test", "gj-ho stock reconciliation", "mp-ho stock reconciliation"}


def excluded(name):
    return " ".join(str(name).split()).lower() in EXCLUDED

WAREHOUSE = {  # staging column: Excel header
    "name": "WareHouse Name", "address1": "Address1", "city": "City",
    "district": "District", "state": "State", "pincode": "Pincode",
    "incharge_name": "InchargePerson Name",
}
TEXT = {"warehouse": "WareHouse", "sku_code": "ProductID",
        "product_name": "Product Name", "uom_code": "Uom Code"}
# Quantity cells are text such as "35.00(9 Pcs per bx)" or "14.000bx and 90.000 Pcs".
RAW_QTY = {"issued_qty": "Issued Quantity", "outward_qty": "Outward Quantity",
           "available_qty": "Available Quantity"}
PCS = {"hold_qty_pcs": "Hesaathi Hold Inventory Qty(pcs)",
       "expired_damaged_qty": "Expired/Damage Qty(pcs)"}
VALUE = {"issued_value": "Issued Value", "outward_value": "Outward Value",
         "available_value": "Available Value"}
STOCK = {**TEXT, **RAW_QTY, **PCS, **VALUE}
SUMMED = ["issued_qty", "outward_qty", "outward_loose_pcs", "available_qty",
          "available_loose_pcs", *PCS, *VALUE]
STAGING = [*TEXT, "pcs_per_unit", *SUMMED]

NUM = r"(-?\d+(?:\.\d+)?)"
PACKED = re.compile(rf"{NUM}\s*\(\s*{NUM}\s*pcs per\s+([a-z ]+?)\s*\)")
LOOSE = re.compile(rf"{NUM}\s*([a-z ]+?)\s+and\s+{NUM}\s*pcs")
PLAIN = re.compile(rf"{NUM}\s*([a-z ]+)")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def text(v):
    if pd.isna(v):
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return " ".join(str(v).split())


def number(v, places):
    """Blank or '-' becomes 0. Returns None if the cell is not a number."""
    s = re.sub(r"(₹|Rs\.?|INR|,|\s)", "", text(v), flags=re.I)
    try:
        d = Decimal("0" if s in ("", "-") else s)
        if not d.is_finite():
            return None
        return d.quantize(Decimal(places), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def read(path, columns, key_header):
    raw = pd.read_excel(path, header=None, dtype=object)
    for i in range(min(20, len(raw))):
        if norm(key_header) in [norm(c) for c in raw.iloc[i]]:
            break
    else:
        sys.exit(f"'{key_header}' header not found in {path}")
    found = {norm(c): pos for pos, c in enumerate(raw.iloc[i])}
    missing = [h for h in columns.values() if norm(h) not in found]
    if missing:
        sys.exit(f"{path} is missing columns: {missing}")
    body = raw.iloc[i + 1:].dropna(how="all")
    return [{"excel_row": idx + 1,
             **{c: row.iloc[found[norm(h)]] for c, h in columns.items()}}
            for idx, row in body.iterrows()]


def clean_warehouses(records):
    out, seen = [], set()
    for r in records:
        w = {c: text(r[c]) or None for c in WAREHOUSE}
        if not w["name"] or excluded(w["name"]):
            continue
        if w["name"].lower() in seen:
            sys.exit(f"Duplicate warehouse in master: {w['name']}")
        seen.add(w["name"].lower())
        if w["pincode"] and not re.fullmatch(r"[1-9]\d{5}", w["pincode"]):
            sys.exit(f"Bad pincode for {w['name']}: {w['pincode']}")
        out.append(w)
    return out


def quantity(v):
    """Return (units, loose_pcs, pcs_per_unit, unit_name), or None if unreadable."""
    s = " ".join(text(v).replace(",", "").lower().split())
    three = Decimal("0.001")
    if m := PACKED.fullmatch(s):
        units, loose, pack, unit = m[1], "0", m[2], m[3]
    elif m := LOOSE.fullmatch(s):
        units, loose, pack, unit = m[1], m[3], "0", m[2]
    elif m := PLAIN.fullmatch(s):
        units, loose, pack, unit = m[1], "0", "0", m[2]
    else:
        return None
    return (Decimal(units).quantize(three), Decimal(loose).quantize(three),
            Decimal(pack).quantize(three), unit.strip())


def clean_stock(records, warehouses):
    """Negative figures are kept: they are in the source report."""
    known = {w["name"].lower() for w in warehouses}
    good, bad = [], []
    for r in records:
        row, problems = {}, []
        for c in TEXT:
            row[c] = text(r[c])
            if not row[c]:
                problems.append(f"blank {TEXT[c]}")
        row["uom_code"] = row["uom_code"].lower()
        if excluded(row["warehouse"]):
            bad.append({**r, "reason": "excluded warehouse"})
            continue
        if row["warehouse"] and row["warehouse"].lower() not in known:
            problems.append("warehouse not in master")

        parsed = {c: quantity(r[c]) for c in RAW_QTY}
        for c, q in parsed.items():
            if q is None:
                problems.append(f"{STOCK[c]} format not recognised")
            elif q[3] != row["uom_code"]:
                problems.append(f"{STOCK[c]} unit differs from Uom Code")
        if all(parsed.values()):
            issued, outward, available = (parsed[c] for c in RAW_QTY)
            row.update(issued_qty=issued[0], pcs_per_unit=issued[2],
                       outward_qty=outward[0], outward_loose_pcs=outward[1],
                       available_qty=available[0], available_loose_pcs=available[1])

        for cols, places in ((PCS, "0.001"), (VALUE, "0.01")):
            for c in cols:
                row[c] = number(r[c], places)
                if row[c] is None:
                    problems.append(f"{STOCK[c]} is not a number")
        if problems:
            bad.append({**r, "reason": "; ".join(problems)})
        else:
            good.append({"excel_row": r["excel_row"], **row})

    def key(r):
        return (r["warehouse"].lower(), r["sku_code"].lower(),
                r["uom_code"], r["pcs_per_unit"])

    counts = {}
    for r in good:
        counts[key(r)] = counts.get(key(r), 0) + 1
    unique = []
    for r in good:
        if counts[key(r)] > 1:
            bad.append({**r, "reason": "duplicate warehouse + product + unit + pack"})
        else:
            unique.append(r)
    return unique, bad


def insert(cur, table, cols, rows):
    cur.execute(f"DELETE FROM {table}")
    marks = ", ".join(["%s"] * len(cols))
    cur.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({marks})",
                    [tuple(r[c] for c in cols) for r in rows])


def load(warehouses, rows, args):
    import pymssql

    password = os.environ.get("MSSQL_SA_PASSWORD")
    if not password:
        sys.exit("Set the MSSQL_SA_PASSWORD environment variable first.")
    conn = pymssql.connect(server=os.environ.get("DB_HOST") or "localhost", port=str(args.port), user="sa",
                           password=password, database="inventory",
                           charset="UTF-8")
    try:
        cur = conn.cursor()
        insert(cur, "stg.warehouse", list(WAREHOUSE), warehouses)
        insert(cur, "stg.stock", STAGING, rows)
        cur.execute("EXEC dbo.usp_import @snapshot_date = %s", (args.date,))

        # Compare database totals with the cleaned file before committing.
        cols = SUMMED
        cur.execute(
            f"SELECT COUNT(*), {', '.join(f'SUM({c})' for c in cols)} "
            "FROM dbo.stock_snapshot WHERE snapshot_date = %s", (args.date,))
        got = cur.fetchone()
        want = (len(rows), *[sum(r[c] for r in rows) for c in cols])
        wrong = [n for n, a, b in zip(["rows", *cols], got, want) if a != b]
        if wrong:
            conn.rollback()
            sys.exit(f"Totals do not match, nothing loaded: {wrong}")
        conn.commit()
        print(f"Loaded {len(rows)} stock rows. Totals match the cleaned data.")
    finally:
        conn.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--date", required=True, type=dt.date.fromisoformat,
                   help="date the stock figures belong to, YYYY-MM-DD")
    p.add_argument("--stock", type=Path, default=DATA / "inventory_with_address.xlsx")
    p.add_argument("--master", type=Path, default=DATA / "Warehouse (1).xlsx")
    p.add_argument("--port", default=int(os.environ.get("DB_PORT") or 1436), type=int)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    for f in (args.stock, args.master):
        if not f.is_file():
            sys.exit(f"File not found: {f}")

    warehouses = clean_warehouses(read(args.master, WAREHOUSE, "WareHouse Name"))
    rows, bad = clean_stock(read(args.stock, STOCK, "ProductID"), warehouses)

    pd.DataFrame(bad).to_csv(DATA / "rejects.csv", index=False, encoding="utf-8-sig")
    print(f"warehouses: {len(warehouses)}  stock rows ok: {len(rows)}  "
          f"rejected: {len(bad)}")
    if bad:
        print(pd.Series([b["reason"] for b in bad]).value_counts().to_string())

    negative = sum(any(r[c] < 0 for c in SUMMED) for r in rows)
    print(f"rows with a negative figure (loaded as they are): {negative}")
    if args.dry_run:
        return
    if not rows:
        sys.exit("Nothing to load.")
    load(warehouses, rows, args)


if __name__ == "__main__":
    main()