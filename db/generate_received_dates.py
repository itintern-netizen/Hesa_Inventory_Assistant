"""Generate TEST received dates for stock lots (admin tool, connects as sa).

  python3 db/generate_received_dates.py            preview the counts
  python3 db/generate_received_dates.py --apply    write them

Rule: about 95% of lots received 0-90 days before the snapshot date, about 5% 91-180 days
before. Fixed random seed (--seed, default 20261204), lots taken in lot_id order, so a rerun gives
the same dates. Only lots with no date or a date marked 'TEST' are (re)generated; real dates
('report', 'manual') are never touched. Each generated date is marked received_date_source = 'TEST'.
Stock quantities and values are not changed.
"""
import argparse
import datetime as dt
import random

from common import connect

OLD_SHARE = 0.05


def plan(lot_ids, snapshot, seed):
    rng = random.Random(seed)
    out = {}
    for lot in lot_ids:
        old = rng.random() < OLD_SHARE
        days = rng.randint(91, 180) if old else rng.randint(0, 90)
        out[lot] = snapshot - dt.timedelta(days=days)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    p.add_argument("--seed", type=int, default=20261204)
    args = p.parse_args()
    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT MAX(snapshot_date) FROM dbo.stock_snapshot")
    snapshot = cur.fetchone()[0]
    cur.execute("SELECT lot_id FROM dbo.stock_lot WHERE received_date IS NULL OR received_date_source = 'TEST' "
                "ORDER BY lot_id")
    lots = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT COUNT(*) FROM dbo.stock_lot WHERE received_date_source IN ('report', 'manual')")
    real = cur.fetchone()[0]
    dates = plan(lots, snapshot, args.seed)
    old = sum((snapshot - d).days > 90 for d in dates.values())
    print(f"Snapshot {snapshot}, seed {args.seed}: {len(dates)} lots to date ({len(dates) - old} within 90 days, "
          f"{old} 91-180 days old). Real dates kept: {real}.")
    if not args.apply:
        print("Preview only. Add --apply to write.")
        return
    cur.executemany("UPDATE dbo.stock_lot SET received_date = %s, received_date_source = 'TEST' "
                    "WHERE lot_id = %s AND (received_date IS NULL OR received_date_source = 'TEST')",
                    [(d, lot) for lot, d in dates.items()])
    conn.commit()
    print(f"Written: {len(dates)} lots, marked TEST.")


if __name__ == "__main__":
    main()
