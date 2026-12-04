"""Set approximate warehouse coordinates from the India Post pincode directory.

Source: data.gov.in, "All India Pincode Directory till last month" (Department of Posts),
downloaded by hand into data/ (the site needs a CAPTCHA).

  python3 db/geo_pincodes.py --file data/<file>.csv --dry-run
  python3 db/geo_pincodes.py --file data/<file>.csv --dry-run --review-csv data/warehouse_coords_review.csv
  python3 db/geo_pincodes.py --file data/<file>.csv

Per pincode:
  1. Drop post offices with blank/NA/non-numeric coordinates or a point outside India.
  2. If --shared-min or more post offices share one exact coordinate, latitude or longitude, and
     that group's median is more than --max-km from the median of the other points, leave the
     group out and flag the pincode.
  3. Take the median point of what is left. Drop points more than --max-km from it.
  4. The pincode's coordinate is the mean of the kept points.
  5. Flag it when fewer than --min-points post offices are kept, when all kept points are one
     identical coordinate, or when the spread is over --flag-spread-km.
A real run loads only unflagged pincodes into dbo.pincode_location (unless --include-flagged),
so a flagged warehouse stays without coordinates until a verified value is imported with
db/import_verified_coords.py. --review-csv writes one row per warehouse, flagged first, with
empty verified_lat and verified_lon columns to fill in; it never overwrites an existing file.
"""
import argparse
import csv
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote_plus

from common import connect

LAT, LON = (6.5, 37.6), (68.0, 97.5)
REVIEW_COLUMNS = ["warehouse_id", "warehouse_name", "full_address", "pincode",
                  "proposed_lat", "proposed_lon", "flag_reason", "google_maps_link",
                  "address_search_link", "points_used", "points_rejected", "spread_km",
                  "verified_lat", "verified_lon"]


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


def median_point(points):
    return (statistics.median(p[0] for p in points), statistics.median(p[1] for p in points))


def shared_groups(points, shared_min):
    """Exact points, latitudes and longitudes used by at least shared_min post offices.

    Sorted largest first; on a tie a whole point comes before a latitude or longitude.
    """
    groups = []
    for pt, n in Counter(points).items():
        if n >= shared_min:
            groups.append((-n, 0, f"{pt[0]}, {pt[1]}", lambda p, pt=pt: p == pt))
    for axis, name in ((0, "latitude"), (1, "longitude")):
        for v, n in Counter(p[axis] for p in points).items():
            if n >= shared_min:
                groups.append((-n, 1, f"{name} {v}", lambda p, a=axis, v=v: p[a] == v))
    groups.sort(key=lambda g: (g[0], g[1]))
    return groups


def summarise(df, max_km, source, shared_min=3, min_points=3, flag_spread_km=15.0):
    """Return one row per pincode, and counts of rejected points.

    A row's latitude is None when no point survives. `flags` is empty for a clean pincode.
    """
    out = []
    why = {"no coordinate": 0, "outside India": 0, "shared point away from the rest": 0,
           "far from other points": 0}
    for pin, g in df.groupby("pincode"):
        points, rejected, flags = [], 0, []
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

        # Several post offices on one exact coordinate, or one exact latitude or longitude,
        # away from the rest: likely a placeholder. Largest group first.
        for _, _, describe, member in shared_groups(points, shared_min):
            group = [p for p in points if member(p)]
            others = [p for p in points if not member(p)]
            if len(group) < shared_min or not others:
                continue
            d = km(median_point(group), median_point(others))
            if d > max_km:
                flags.append(f"{len(group)} post offices share {describe}, {d:.0f} km from the "
                             f"other {len(others)}; left out")
                why["shared point away from the rest"] += len(group)
                rejected += len(group)
                points = others

        if points:
            centre = median_point(points)
            kept = [p for p in points if km(p, centre) <= max_km]
            why["far from other points"] += len(points) - len(kept)
            rejected += len(points) - len(kept)
            points = kept

        states = g["statename"].dropna().astype(str).str.strip()
        row = {"pincode": pin, "latitude": None, "longitude": None,
               "state_name": states.mode().iat[0] if len(states) else None,
               "points_used": len(points), "points_rejected": rejected,
               "spread_km": None, "source_file": source}
        if not points:
            flags.append("no usable post office coordinates")
        else:
            mean = (sum(p[0] for p in points) / len(points),
                    sum(p[1] for p in points) / len(points))
            spread = round(max(km(p, mean) for p in points), 2)
            row.update(latitude=round(mean[0], 6), longitude=round(mean[1], 6), spread_km=spread)
            if len(points) < min_points:
                flags.append(f"only {len(points)} usable post office(s)")
            elif len(set(points)) == 1:
                flags.append(f"all {len(points)} usable post offices share one coordinate")
            if spread > flag_spread_km:
                flags.append(f"spread {spread} km")
        row["flags"] = flags
        out.append(row)
    return out, why


def same_state(file_state, warehouse_state):
    """The rule dbo.usp_apply_pincode_coords uses."""
    norm = lambda s: (s or "").upper().replace(" ", "")
    return file_state is None or norm(file_state) == norm(warehouse_state)


def warehouse_review(warehouses, by_pin):
    """One dict per warehouse, flagged first."""
    rows = []
    for wid, name, address1, city, district, state, pin, lat, lon, source in warehouses:
        r = by_pin.get(pin)
        flags = list(r["flags"]) if r else ["pincode not in the file"]
        if r and not same_state(r["state_name"], state):
            flags.append(f"file puts pincode in {r['state_name']}")
        if source:
            flags.append(f"already has coordinates from {source}")
        address = ", ".join(str(x).strip() for x in (address1, city, district, state, pin)
                            if x and str(x).strip())
        has_point = bool(r) and r["latitude"] is not None
        rows.append({
            "warehouse_id": wid, "warehouse_name": name, "full_address": address, "pincode": pin,
            "proposed_lat": f"{r['latitude']:.6f}" if has_point else "",
            "proposed_lon": f"{r['longitude']:.6f}" if has_point else "",
            "flag_reason": "; ".join(flags),
            "google_maps_link": (f"https://www.google.com/maps/search/?api=1&query="
                                 f"{r['latitude']:.6f}%2C{r['longitude']:.6f}") if has_point else "",
            "address_search_link": ("https://www.google.com/maps/search/?api=1&query="
                                    + quote_plus(address)),
            "points_used": r["points_used"] if r else "",
            "points_rejected": r["points_rejected"] if r else "",
            "spread_km": r["spread_km"] if has_point else "",
            "verified_lat": "", "verified_lon": "",
        })
    rows.sort(key=lambda x: (x["flag_reason"] == "", x["warehouse_id"]))
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--max-km", type=float, default=30.0,
                   help="drop post offices farther than this from the pincode's median point")
    p.add_argument("--shared-min", type=int, default=3,
                   help="this many post offices on one exact coordinate count as a shared point")
    p.add_argument("--min-points", type=int, default=3,
                   help="flag a pincode with fewer usable post offices than this")
    p.add_argument("--flag-spread-km", type=float, default=15.0,
                   help="flag a pincode whose kept points spread farther than this")
    p.add_argument("--review-csv", type=Path, help="write the warehouse review file here")
    p.add_argument("--include-flagged", action="store_true",
                   help="real run only: also load flagged pincodes")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    if not args.file.is_file():
        sys.exit(f"File not found: {args.file}")
    if args.review_csv and args.review_csv.exists():
        sys.exit(f"{args.review_csv} already exists; not overwriting it (it may hold verified values).")

    import pandas as pd

    df = pd.read_csv(args.file, dtype=str)
    df.columns = [c.strip().lower() for c in df.columns]
    need = {"pincode", "latitude", "longitude", "statename"}
    if missing := need - set(df.columns):
        sys.exit(f"Columns missing from the file: {sorted(missing)}")
    df["pincode"] = df["pincode"].str.strip()
    df = df[df["pincode"].str.fullmatch(r"[1-9]\d{5}", na=False)]

    rows, why = summarise(df, args.max_km, args.file.name, args.shared_min,
                          args.min_points, args.flag_spread_km)
    with_point = [r for r in rows if r["latitude"] is not None]
    clean = [r for r in with_point if not r["flags"]]
    print(f"post offices: {len(df)}  pincodes in file: {len(rows)}  with a coordinate: "
          f"{len(with_point)}  of which unflagged: {len(clean)}")
    print("points rejected:", why)

    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT warehouse_id, name, address1, city, district, state, pincode, "
                "latitude, longitude, coord_source FROM dbo.warehouse ORDER BY warehouse_id")
    warehouses = cur.fetchall()
    conn.rollback()
    review = warehouse_review(warehouses, {r["pincode"]: r for r in rows})
    flagged = [w for w in review if w["flag_reason"]]
    print(f"warehouses: {len(review)}  flagged for review: {len(flagged)}  "
          f"clean: {len(review) - len(flagged)}")
    for w in flagged:
        print(f"  {w['warehouse_id']} {w['warehouse_name']} ({w['pincode']}): {w['flag_reason']}")

    if args.review_csv:
        with open(args.review_csv, "x", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=REVIEW_COLUMNS)
            writer.writeheader()
            writer.writerows(review)
        print(f"wrote {args.review_csv} ({len(review)} warehouses, flagged first)")

    if args.dry_run:
        conn.close()
        return

    load = with_point if args.include_flagged else clean
    cols = ["pincode", "latitude", "longitude", "state_name", "points_used",
            "points_rejected", "spread_km", "source_file"]
    cur.execute("DELETE FROM dbo.pincode_location")
    cur.executemany(f"INSERT dbo.pincode_location ({', '.join(cols)}) "
                    f"VALUES ({', '.join(['%s'] * len(cols))})",
                    [tuple(r[c] for c in cols) for r in load])
    conn.commit()
    print(f"loaded {len(load)} pincodes into dbo.pincode_location"
          + ("" if args.include_flagged else " (flagged ones left out)"))
    cur.execute("EXEC dbo.usp_apply_pincode_coords")
    unplaced = cur.fetchall()
    conn.commit()
    conn.close()
    print(f"warehouses without coordinates: {len(unplaced)}")
    for r in unplaced:
        print("  ", r)


if __name__ == "__main__":
    main()
