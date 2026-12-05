"""Generate 90 days of daily demand history for the GJ and MP warehouses (admin tool, sa).
Every row is marked source = 'generated': it is not real sales data.

  python3 db/generate_demand.py            preview
  python3 db/generate_demand.py --apply    replace all 'generated' rows ('actual' rows are never touched)

One series per stock lot (warehouse, product, unit, pack) in Gujarat and Madhya Pradesh, for the
90 days ending on the stock snapshot date. Fixed seed (--seed, default 20261205); lots in lot_id
order, so a rerun gives the same history. Daily demand is whole units of the pack:
  - a lot with sellable stock: a mean daily rate set so that its stock would last a random
    3-60 days (some lots therefore look short within the planning horizon);
  - a lot with nothing sellable: a small random rate, 0-0.3 units a day.
Day-to-day amounts vary around the rate (Poisson). Stock is not changed.
"""
import argparse
import datetime as dt
import json
import math
import random

from common import connect

STATES = ("Gujarat", "Madhya Pradesh")
DAYS = 90


def poisson(rng, lam):
    if lam <= 0:
        return 0
    if lam > 30:                                   # normal approximation for large rates
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--seed", type=int, default=20261205)
    args = ap.parse_args()
    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT MAX(snapshot_date) FROM dbo.stock_snapshot")
    end = cur.fetchone()[0]
    start = end - dt.timedelta(days=DAYS - 1)
    cur.execute("""SELECT l.lot_id, l.warehouse_id, l.product_id, l.uom_code, l.pcs_per_unit, ISNULL(s.sellable_qty, 0)
                   FROM dbo.stock_lot l JOIN dbo.warehouse w ON w.warehouse_id = l.warehouse_id
                   LEFT JOIN dbo.fn_sellable_lots() s ON s.lot_id = l.lot_id
                   WHERE w.state IN (%s, %s) AND w.is_active = 1 ORDER BY l.lot_id""", STATES)
    lots = cur.fetchall()
    rng = random.Random(args.seed)
    rows = []
    for lot_id, wid, pid, uom, pcs, sellable in lots:
        sellable = float(sellable)
        rate = sellable / rng.uniform(3, 60) if sellable > 0 else rng.uniform(0, 0.3)
        for d in range(DAYS):
            rows.append({"d": str(start + dt.timedelta(days=d)), "w": wid, "p": pid, "u": uom, "k": float(pcs),
                         "q": poisson(rng, rate)})
    print(f"{len(lots)} lots in {', '.join(STATES)}; {len(rows):,} daily rows from {start} to {end}; "
          f"{sum(r['q'] for r in rows):,} units in total. Seed {args.seed}.")
    if not args.apply:
        print("Preview only. Add --apply to replace the generated history.")
        return
    cur.execute("DELETE dbo.demand_history WHERE source = 'generated'")
    for i in range(0, len(rows), 5000):
        cur.execute("""INSERT dbo.demand_history (demand_date, warehouse_id, product_id, uom_code, pcs_per_unit, qty, source)
                       SELECT d, w, p, u, k, q, 'generated' FROM OPENJSON(%s)
                       WITH (d DATE, w INT, p INT, u NVARCHAR(20), k DECIMAL(18,3), q DECIMAL(18,3))""",
                    (json.dumps(rows[i:i + 5000]),))
    conn.commit()
    cur.execute("SELECT COUNT(*) FROM dbo.demand_history WHERE source = 'generated'")
    print(f"Written: {cur.fetchone()[0]:,} rows marked generated.")


if __name__ == "__main__":
    main()
