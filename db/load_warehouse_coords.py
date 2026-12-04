"""Load approximate coordinates for all warehouses (step 1 decisions of 2026-12-04).

  python3 db/load_warehouse_coords.py              preview only
  python3 db/load_warehouse_coords.py --apply      write, in one transaction

Sources:
  - data/Warehouse_lat_long_pincode.xlsx (map search, approximate) -> 'map_search_approx',
    matched to dbo.warehouse by exact name.
  - India Post pincode directory (data/pincode_directory.csv) -> 'pincode_approx', for the
    warehouses listed in PINCODE_ESTIMATE and POST_OFFICE_POINT.
Every value is approximate; every note says to verify before go-live.
Needs migration 007 for 'map_search_approx'. Never overwrites 'geocoded' or 'surveyed'.
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

from common import ROOT, connect
from geo_pincodes import LAT, LON, coord, km, summarise

MAP_FILE = ROOT / "data" / "Warehouse_lat_long_pincode.xlsx"
POST_FILE = ROOT / "data" / "pincode_directory.csv"
VERIFY = "verify before go-live"

# warehouse_id -> name, checked against the database so an id mix-up stops the run.
PINCODE_ESTIMATE = {           # India Post pincode estimate instead of a map search point
    27: "KA-Gulbarga",          # not in the map search file
    46: "OD-Nayagarh",          # not in the map search file
    34: "MP-Dewas",             # map search point is far from its pincode
}
POST_OFFICE_POINT = {          # one named India Post office's own coordinate
    22: ("Hesa Consumer Telangana - Hyderabad -ECOM", "500062", "Ecil S.O"),
}
PINCODE_CONFLICT = {55: "TG-Wanaparthy"}     # keep the map point, note the conflict
SHARED_SITE = {43: "OD-Bhubaneswar-Khordha", 47: "OD-Puri"}   # same point, maybe same site
NOT_IN_MAP_FILE = {22, 27, 46}


def read_map_file():
    x = pd.read_excel(MAP_FILE, sheet_name="Warehouses")
    x.columns = [str(c).strip() for c in x.columns]
    if list(x.columns[:3]) != ["Warehouse name", "Latitude", "Longitude"]:
        sys.exit(f"Unexpected columns in {MAP_FILE.name}: {list(x.columns)}")
    x = x[x["Warehouse name"].notna()
          & ~x["Warehouse name"].astype(str).str.startswith("Source:")]
    return {str(r["Warehouse name"]): (coord(r["Latitude"]), coord(r["Longitude"]))
            for _, r in x.iterrows()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true", help="write; without it, preview only")
    args = p.parse_args()

    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT warehouse_id, name, pincode, coord_source FROM dbo.warehouse")
    wh = {r[0]: r for r in cur.fetchall()}
    conn.rollback()
    by_name = {r[1]: r[0] for r in wh.values()}
    errors = []

    for wid, name in {**PINCODE_ESTIMATE, **PINCODE_CONFLICT, **SHARED_SITE,
                      **{k: v[0] for k, v in POST_OFFICE_POINT.items()}}.items():
        if wid not in wh or wh[wid][1] != name:
            errors.append(f"warehouse_id {wid} is not {name!r} in the database")

    points = read_map_file()
    unknown = sorted(set(points) - set(by_name))
    missing = {by_name[n] for n in set(by_name) - set(points)}
    if unknown:
        errors.append(f"names in {MAP_FILE.name} not in the database: {unknown}")
    if missing != NOT_IN_MAP_FILE:
        errors.append(f"warehouses missing from {MAP_FILE.name}: {sorted(missing)}, "
                      f"expected {sorted(NOT_IN_MAP_FILE)}")
    for name, (lat, lon) in points.items():
        if lat is None or lon is None or not (LAT[0] <= lat <= LAT[1] and LON[0] <= lon <= LON[1]):
            errors.append(f"{name}: {lat}, {lon} is blank or outside India")

    post = pd.read_csv(POST_FILE, dtype=str)
    post.columns = [c.strip().lower() for c in post.columns]
    post["pincode"] = post["pincode"].str.strip()
    pins = {wh[w][2] for w in list(PINCODE_ESTIMATE) + list(PINCODE_CONFLICT)}
    estimate = {r["pincode"]: r for r in summarise(post[post["pincode"].isin(pins)], 30.0,
                                                   POST_FILE.name)[0]}

    plan = {}   # warehouse_id -> (lat, lon, source, note)
    for name, (lat, lon) in points.items():
        wid = by_name.get(name)
        if wid is not None and wid not in PINCODE_ESTIMATE:
            plan[wid] = (lat, lon, "map_search_approx",
                         f"map search estimate, {VERIFY} ({MAP_FILE.name})")

    for wid in PINCODE_ESTIMATE:
        pin = wh[wid][2]
        e = estimate.get(pin)
        if not e or e["latitude"] is None:
            errors.append(f"{wid} {wh[wid][1]}: no India Post estimate for {pin}")
            continue
        note = (f"India Post pincode estimate for {pin} ({e['points_used']} post office(s), "
                f"spread {e['spread_km']} km), {VERIFY}")
        if wid in NOT_IN_MAP_FILE:
            note += "; not in the map search file"
        else:
            mlat, mlon = points[wh[wid][1]]
            note += (f"; map search point {mlat}, {mlon} not used, "
                     f"{km((mlat, mlon), (e['latitude'], e['longitude'])):.0f} km from this")
        plan[wid] = (e["latitude"], e["longitude"], "pincode_approx", note)

    for wid, (_, pin, office) in POST_OFFICE_POINT.items():
        rows = post[(post["pincode"] == pin) & (post["officename"].str.strip() == office)]
        if len(rows) != 1:
            errors.append(f"{wid}: expected one '{office}' row for {pin}, found {len(rows)}")
            continue
        lat, lon = coord(rows["latitude"].iat[0]), coord(rows["longitude"].iat[0])
        if lat is None or lon is None:
            errors.append(f"{wid}: '{office}' has no coordinate")
            continue
        plan[wid] = (lat, lon, "pincode_approx",
                     f"India Post {office} point for {pin}, {VERIFY}")

    for wid in PINCODE_CONFLICT:
        lat, lon, source, note = plan[wid]
        pin, e = wh[wid][2], estimate.get(wh[wid][2])
        if e and e["latitude"] is not None:
            note += (f"; conflict: {km((lat, lon), (e['latitude'], e['longitude'])):.0f} km "
                     f"from pincode {pin}'s India Post estimate {e['latitude']}, {e['longitude']}")
        plan[wid] = (lat, lon, source, note)

    for wid in SHARED_SITE:
        (other,) = [o for o in SHARED_SITE if o != wid]
        lat, lon, source, note = plan[wid]
        if plan[other][:2] != (lat, lon):
            errors.append(f"{wid} and {other} were expected to share a point")
        plan[wid] = (lat, lon, source,
                     note + f"; same point as {other} {wh[other][1]}, may be the same site (not merged)")

    seen = {}
    for wid, (lat, lon, _, _) in plan.items():
        seen.setdefault((lat, lon), []).append(wid)
    for pt, ids in seen.items():
        if len(ids) > 1 and set(ids) != set(SHARED_SITE):
            errors.append(f"warehouses {ids} share {pt} and are not a known shared site")
    if set(plan) != set(wh):
        errors.append(f"no plan for warehouses {sorted(set(wh) - set(plan))}")
    for wid in plan:
        if wh[wid][3] in ("geocoded", "surveyed"):
            errors.append(f"{wid} {wh[wid][1]} already has {wh[wid][3]} coordinates; not overwriting")
    for wid, (_, _, _, note) in plan.items():
        if len(note) > 300:
            errors.append(f"{wid}: note longer than 300 characters")

    if errors:
        print("Nothing written. Problems:")
        for e in errors:
            print("  ", e)
        sys.exit(1)

    counts = {}
    for wid in sorted(plan):
        lat, lon, source, note = plan[wid]
        counts[source] = counts.get(source, 0) + 1
        print(f"{wid:>3} {wh[wid][1]:<45} {lat:>10.6f} {lon:>10.6f}  {source:<17} {note}")
    print(f"\n{len(plan)} warehouses: {counts}")
    if not args.apply:
        print("Preview only. Run again with --apply to write.")
        conn.close()
        return

    try:
        for wid, (lat, lon, source, note) in plan.items():
            cur.execute("UPDATE dbo.warehouse SET latitude = %s, longitude = %s, coord_source = %s, "
                        "coord_note = %s, coord_updated_at = SYSUTCDATETIME() "
                        "WHERE warehouse_id = %s AND (coord_source IS NULL OR "
                        "coord_source NOT IN ('geocoded', 'surveyed'))",
                        (round(lat, 6), round(lon, 6), source, note, wid))
            if cur.rowcount != 1:
                raise RuntimeError(f"warehouse_id {wid} was not updated")
        conn.commit()
    except Exception:
        conn.rollback()
        print("Nothing written: the transaction was rolled back.")
        raise
    finally:
        conn.close()
    print(f"Updated {len(plan)} warehouses.")


if __name__ == "__main__":
    main()
