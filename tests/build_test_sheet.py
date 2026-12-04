"""Build the chat app test sheet for one home warehouse, from the raw stock tables. Read-only.

  .venv/bin/python tests/build_test_sheet.py [--home 12] [--out docs/test_sheet_gj_dahod.md] [--cases cases.json]

Expected answers come from stock_lot / stock_snapshot / warehouse through the independent Python
model in tests/conftest.py, not from the app's procedures or replies. The product matcher (pure
Python, no LLM) is used only to choose products whose name the app can identify without a list.
"""
import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "db"), str(ROOT / "tests")]

from common import connect  # noqa: E402
from conftest import Db, ceil_paise, km  # noqa: E402
import matcher  # noqa: E402

UNIT = {"bx": "box", "pcs": "piece", "bag": "bag", "gunny bag": "gunny bag", "jar": "jar", "bucket": "bucket", "pk": "pack"}
TYPED = {"bx": "box", "pcs": "pieces", "bag": "bag", "gunny bag": "katta", "jar": "jar", "bucket": "bucket", "pk": "pack"}


def money(x):
    return f"Rs {Decimal(x):,.2f}"


def n(x):
    x = Decimal(x)
    return f"{x:,.0f}" if x == x.to_integral() else f"{x.normalize():,}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", type=int, default=12)
    ap.add_argument("--out", default=str(ROOT / "docs" / "test_sheet_gj_dahod.md"))
    ap.add_argument("--cases", help="also write the sentences as JSON (for a cross-check)")
    args = ap.parse_args()
    HOME = args.home

    conn = connect("admin")
    db = Db(conn)
    wh = {r["warehouse_id"]: r for r in db.q("SELECT warehouse_id, name FROM dbo.warehouse WHERE is_active = 1")}
    cat = db.q("SELECT product_id, sku_code, name FROM dbo.product")
    snapshot = db.one("SELECT MAX(snapshot_date) AS d FROM dbo.stock_snapshot")["d"]
    prices = db.one("SELECT COUNT(*) AS n FROM dbo.price")["n"]
    coords = db.coords()
    model = [r for r in db.stock_model() if r["is_active"]]
    conn.rollback()
    conn.close()
    if prices:
        sys.exit("dbo.price has rows; this sheet assumes price = cost rounded up to the paisa. Update the generator.")

    prod = {p["product_id"]: p for p in cat}
    var = defaultdict(list)
    for r in model:
        var[(r["product_id"], r["uom_code"], Decimal(r["pcs_per_unit"]))].append(r)
    packs = defaultdict(list)
    for k in var:
        packs[k[0]].append(k)
    home_has_any = {k[0] for k, rows in var.items()
                    if any(r["warehouse_id"] == HOME and r["sellable"] > 0 for r in rows)}

    @lru_cache(None)
    def exact(pid):
        return matcher.match(prod[pid]["name"], cat)[0] == "exact"

    def simple(pid):                       # one pack and a name the app pins down without a list
        return len(packs[pid]) == 1 and exact(pid)

    def dist(w):
        return Decimal(repr(km(coords[HOME], coords[w]))).quantize(Decimal("0.01"))

    def home_row(rows):
        return next((r for r in rows if r["warehouse_id"] == HOME), None)

    def nearest_full(rows, qty):
        return sorted((r for r in rows if r["warehouse_id"] != HOME and r["sellable"] >= qty
                       and r["floor"] is not None and r["warehouse_id"] in coords),
                      key=lambda r: (km(coords[HOME], coords[r["warehouse_id"]]), r["warehouse_id"]))[:2]

    def pack(uom, pcs):
        return f"{UNIT.get(uom, uom)} of {n(pcs)} pcs" if pcs > 0 else f"sold per {UNIT.get(uom, uom)}"

    def say(pid, uom, qty):
        return f"{qty} {TYPED.get(uom, uom)} {prod[pid]['name']}"

    def versus(price, base, qty, unit):
        d = price - base
        if d == 0:
            return "same price as home"
        return (f"{money(abs(d))} per {unit} {'costlier' if d > 0 else 'cheaper'} than home "
                f"({money(abs(d) * qty)} {'more' if d > 0 else 'less'} on the goods total)")

    def options(rows, qty, uom, base, start):
        unit = UNIT.get(uom, uom)
        out = []
        for i, r in enumerate(nearest_full(rows, qty), start):
            u = ceil_paise(r["floor"])
            t = f"{i}. {wh[r['warehouse_id']]['name']}, about {dist(r['warehouse_id']):,.1f} km: {money(u)} per {unit}, goods total {money(u * qty)}"
            out.append(t + (f"; {versus(u, base, qty, unit)}" if base is not None else ""))
        return out

    def spread(items, k):
        return items[::max(1, len(items) // k)][:k] if items else []

    by_name = sorted(var.items(), key=lambda kv: prod[kv[0][0]]["name"])
    cases, md = [], []

    # H: home has the full quantity.
    home = []
    for k, rows in by_name:
        h = home_row(rows)
        if h and h["floor"] is not None and h["sellable"] >= 3 and len(packs[k[0]]) == 1:
            home.append((k, rows, h))
    home = [x for x in spread(home, 15) if exact(x[0][0])]
    with_others = [x for x in home if len(nearest_full(x[1], 3)) == 2]
    home = (with_others[:4] + [x for x in home if x not in with_others][:1])[:5]
    md += ["## 1. GJ-Dahod has the full quantity\n",
           "Expected first line: \"Price comparison for ... Goods price only, delivery not included.\" "
           "Home is option 1, then up to two nearest other warehouses with the full quantity, each with its "
           "difference from the home price. Last line: \"Delivery charge for the other warehouses is not set.\"\n",
           "| # | Product | SKU | Pack | Sellable at home | Type this | Expected answer |",
           "|---|---|---|---|---|---|---|"]
    for i, ((pid, uom, pcs), rows, h) in enumerate(home, 1):
        qty, u = 3, ceil_paise(h["floor"])
        lines = [f"1. Home GJ-Dahod: {money(u)} per {UNIT.get(uom, uom)}, goods total {money(u * qty)}, no delivery needed"]
        lines += options(rows, qty, uom, u, 2) or ["No other warehouse has the full quantity to compare with."]
        md.append(f"| H{i} | {prod[pid]['name']} | {prod[pid]['sku_code']} | {pack(uom, pcs)} | {n(h['sellable'])} | "
                  f"`{say(pid, uom, qty)}` | {'<br>'.join(lines)} |")
        cases.append(("H", say(pid, uom, qty)))

    # P: home has some, not the full quantity.
    part = []
    for k, rows in by_name:
        h = home_row(rows)
        if (h and h["floor"] is not None and 1 <= h["sellable"] <= 40 and len(packs[k[0]]) == 1
                and len(nearest_full(rows, int(h["sellable"]) + 1)) == 2):
            part.append((k, rows, h))
    part = [x for x in spread(part, 9) if exact(x[0][0])][:3]
    md += ["\n## 2. GJ-Dahod has some, but not the full quantity\n",
           "Expected: \"Your home warehouse GJ-Dahod has only N ..., at Rs X per ... (home price, for reference).\" "
           "Then the nearest warehouses with the full quantity (goods price only, delivery not included), each with "
           "its difference from the home price.\n",
           "| # | Product | SKU | Pack | Sellable at home | Type this | Expected answer |",
           "|---|---|---|---|---|---|---|"]
    for i, ((pid, uom, pcs), rows, h) in enumerate(part, 1):
        qty, u = int(h["sellable"]) + 1, ceil_paise(h["floor"])
        lines = [f"Home has only {n(h['sellable'])}, at {money(u)} per {UNIT.get(uom, uom)} (reference)"]
        lines += options(rows, qty, uom, u, 1)
        md.append(f"| P{i} | {prod[pid]['name']} | {prod[pid]['sku_code']} | {pack(uom, pcs)} | {n(h['sellable'])} | "
                  f"`{say(pid, uom, qty)}` | {'<br>'.join(lines)} |")
        cases.append(("P", say(pid, uom, qty)))

    # N: home has none (of any pack); at least two others have the full quantity.
    lack = [(k, rows) for k, rows in by_name
            if k[0] not in home_has_any and len(packs[k[0]]) == 1 and len(nearest_full(rows, 2)) == 2]
    lack = [x for x in spread(lack, 10) if exact(x[0][0])][:5]
    md += ["\n## 3. GJ-Dahod has none\n",
           "Expected: \"No home price to compare\", then the two nearest warehouses with the full quantity "
           "(goods price only, delivery not included), with no difference from home.\n",
           "| # | Product | SKU | Pack | Type this | Expected warehouses (nearest first) |",
           "|---|---|---|---|---|---|"]
    for i, ((pid, uom, pcs), rows) in enumerate(lack, 1):
        md.append(f"| N{i} | {prod[pid]['name']} | {prod[pid]['sku_code']} | {pack(uom, pcs)} | `{say(pid, uom, 2)}` | "
                  f"{'<br>'.join(options(rows, 2, uom, None, 1))} |")
        cases.append(("N", say(pid, uom, 2)))

    # S: no single warehouse has the full quantity.
    split = []
    for k, rows in by_name:
        holders = sorted((r for r in rows if r["sellable"] > 0), key=lambda r: (-r["sellable"], r["warehouse_id"]))
        if len(holders) >= 2 and len(packs[k[0]]) == 1:
            q = int(holders[0]["sellable"]) + 1
            if sum(r["sellable"] for r in holders) >= q:
                split.append((k, rows, holders, q))
    split.sort(key=lambda s: (s[3], prod[s[0][0]]["name"]))
    split = [s for s in split if exact(s[0][0])]
    split = [split[0], split[len(split) // 2]] if len(split) > 1 else split
    md += ["\n## 4. No single warehouse has the full quantity\n",
           "| # | Product | SKU | Pack | Type this | Expected answer |", "|---|---|---|---|---|---|"]
    for i, ((pid, uom, pcs), rows, holders, q) in enumerate(split, 1):
        total = sum(r["sellable"] for r in holders)
        who = ", ".join(f"{wh[r['warehouse_id']]['name']} {n(r['sellable'])}" for r in holders[:4])
        h = home_row(rows)
        ref = (f"; also \"Your home warehouse GJ-Dahod has only {n(h['sellable'])} ... at "
               f"{money(ceil_paise(h['floor']))}\"" if h and h["sellable"] > 0 and h["floor"] is not None else "")
        md.append(f"| S{i} | {prod[pid]['name']} | {prod[pid]['sku_code']} | {pack(uom, pcs)} | `{say(pid, uom, q)}` | "
                  f"\"No single warehouse has\" it; {n(total)} sellable in total, largest single holding "
                  f"{n(holders[0]['sellable'])} (< {q}). Holders: {who}{', ...' if len(holders) > 4 else ''}{ref} |")
        cases.append(("S", say(pid, uom, q)))

    # Z: no stock anywhere.
    md += ["\n## 5. No stock anywhere\n", "| # | Product | SKU | Type this | Expected answer |", "|---|---|---|---|---|"]
    no_rows = [p for p in sorted(cat, key=lambda p: p["name"]) if p["product_id"] not in packs]
    z1 = next((p for p in no_rows[len(no_rows) // 2:] if exact(p["product_id"])), None)
    if z1:
        t = f"5 box {z1['name']}"
        md.append(f"| Z1 | {z1['name']} | {z1['sku_code']} | `{t}` | \"{z1['name']} (SKU {z1['sku_code']}) has no stock "
                  "record in any warehouse.\" (no stock rows at all) |")
        cases.append(("Z", t))
    z2 = next((k for k, rows in by_name if sum(r["sellable"] for r in rows) == 0 and simple(k[0])), None)
    if z2:
        pid, uom, pcs = z2
        md.append(f"| Z2 | {prod[pid]['name']} | {prod[pid]['sku_code']} | `{say(pid, uom, 2)}` | \"Not enough stock\": "
                  f"0 sellable in total, short by 2; recorded as unmet demand. ({pack(uom, pcs)}; stock rows exist, "
                  "nothing sellable) |")
        cases.append(("Z", say(pid, uom, 2)))

    head = f"""# Chat app test sheet: home warehouse {wh[HOME]['name']} (warehouse {HOME})

Generated {dt.date.today()} by `tests/build_test_sheet.py` from stock snapshot {snapshot}, read-only.
Expected answers come from the raw stock tables through the independent model in `tests/conftest.py`,
not from the app.
- Sellable = on hand − reserved − hold − expired/damaged.
- Price = cost per unit rounded up to the paisa. `dbo.price` has no rows.
- Distance = straight line between the stored coordinates (haversine, R = 6371 km).
- Difference from home = (warehouse price − home price) per unit, and that times the quantity on the
  goods total.

Rules the replies must follow:
- Comparisons say "goods price only, delivery not included". No delivery charge is shown.
- Another warehouse is never called a saving or the better option.
- No floor price appears anywhere.

Notes:
- Stock changes when a new snapshot is loaded. Re-run this generator before testing on another day.
- Each quote asked for in the live app is saved as a real quote row under your officer. Z2 also
  records an unmet-demand row.
- All distances are approximate. OD-Bhubaneswar-Khordha (43) and OD-Puri (47) share one point, an open
  item (possibly the same site). When they tie, the lower warehouse ID comes first.
- Every product here has a unique name and one pack, so the answer should come straight back. If a
  list appears anyway, pick the SKU shown.

"""
    Path(args.out).parent.mkdir(exist_ok=True)
    Path(args.out).write_text(head + "\n".join(md) + "\n")
    if args.cases:
        Path(args.cases).write_text(json.dumps(cases))
    print(f"Wrote {args.out}: {len(home)} home, {len(part)} partial, {len(lack)} none, {len(split)} split, "
          f"{int(bool(z1)) + int(bool(z2))} no-stock cases.")


if __name__ == "__main__":
    main()
