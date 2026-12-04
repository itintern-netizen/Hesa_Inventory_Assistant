"""Set approximate warehouse coordinates from the India Post pincode directory.

Source: data.gov.in, "All India Pincode Directory till last month" (Department of Posts),
downloaded by hand into data/ (the site needs a CAPTCHA).

  python3 db/geo_pincodes.py --file "data/<file>.csv" --dry-run
  python3 db/geo_pincodes.py --file "data/<file>.csv"

Per pincode:
  1. Drop post offices with blank/NA/non-numeric coordinates or a point outside India.
  2. Take the median point of what is left. Drop points more than --max-km from it.
  3. The pincode's coordinate is the mean of the kept points.
A pincode with nothing left is not placed. Warehouses that end up without coordinates
are listed at the end.
"""
import argparse
import math
import statistics
import sys
from pathlib import Path

import pandas as pd

from common import connect

LAT, LON = (6.5, 37.6), (68.0, 97.5)


def km(a, b):
    (la1, lo1), (la2, lo2) = [(math.radians(x), math.radians(y)) for x, y in (a, b)]
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def coord(v):
    try:
        f = float(str(v).strip())
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def summarise(df, max_km, source):
    """Return one row per pincode with usable coordinates, and counts of what was rejected."""
    out, why = [], {"no coordinate": 0, "outside India": 0, "far from other points": 0}
    for pin, g in df.groupby("pincode"):
        points, rejected = [], 0
        for la, lo in zip(g["latitude"], g["longitude"]):
            la, lo = coord(la), coord(lo)
            if la is None or lo is None:
                why["no coordinate"] += 1
                rejected += 1
            elif not (LAT[0] <= la <= LAT[1] and LON[0] <= lo <= LON[1]):
                why["outside India"] += 1
                rejected += 1
            else:
                points.append((la, lo))
        if points:
            centre = (statistics.median(p[0] for p in points),
                      statistics.median(p[1] for p in points))
            kept = [p for p in points if km(p, centre) <= max_km]
            why["far from other points"] += len(points) - len(kept)
            rejected += len(points) - len(kept)
            points = kept
        if not points:
            continue
        mean = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
        states = g["statename"].dropna().astype(str).str.strip()
        out.append({
            "pincode": pin, "latitude": round(mean[0], 6), "longitude": round(mean[1], 6),
            "state_name": states.mode().iat[0] if len(states) else None,
            "points_used": len(points), "points_rejected": rejected,
            "spread_km": round(max(km(p, mean) for p in points), 2), "source_file": source,
        })
    return out, why


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--max-km", type=float, default=30.0,
                   help="drop post offices farther than this from the pincode's median point")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    if not args.file.is_file():
        sys.exit(f"File not found: {args.file}")

    df = pd.read_csv(args.file, dtype=str)
    df.columns = [c.strip().lower() for c in df.columns]
    need = {"pincode", "latitude", "longitude", "statename"}
    if missing := need - set(df.columns):
        sys.exit(f"Columns missing from the file: {sorted(missing)}")
    df["pincode"] = df["pincode"].str.strip()
    df = df[df["pincode"].str.fullmatch(r"[1-9]\d{5}", na=False)]

    rows, why = summarise(df, args.max_km, args.file.name)
    print(f"post offices: {len(df)}  pincodes in file: {df['pincode'].nunique()}  "
          f"pincodes placed: {len(rows)}")
    print("points rejected:", why)

    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT pincode FROM dbo.warehouse")
    wanted = {r[0] for r in cur.fetchall()}
    placed = {r["pincode"] for r in rows}
    print(f"warehouse pincodes found with coordinates: {len(wanted & placed)} of {len(wanted)}")
    for r in sorted((r for r in rows if r["pincode"] in wanted), key=lambda r: -r["spread_km"])[:5]:
        print(f"  widest spread: {r['pincode']} {r['spread_km']} km over {r['points_used']} points")
    if args.dry_run:
        conn.close()
        return

    cols = list(rows[0])
    cur.execute("DELETE FROM dbo.pincode_location")
    cur.executemany(f"INSERT dbo.pincode_location ({', '.join(cols)}) "
                    f"VALUES ({', '.join(['%s'] * len(cols))})",
                    [tuple(r[c] for c in cols) for r in rows])
    conn.commit()
    cur.execute("EXEC dbo.usp_apply_pincode_coords")
    unplaced = cur.fetchall()
    conn.commit()
    conn.close()
    print(f"warehouses without coordinates: {len(unplaced)}")
    for r in unplaced:
        print("  ", r)


if __name__ == "__main__":
    main()
