"""Import hand-verified warehouse coordinates from the review CSV, as coord_source 'geocoded'.

  python3 db/import_verified_coords.py --file data/warehouse_coords_review.csv           preview only
  python3 db/import_verified_coords.py --file data/warehouse_coords_review.csv --apply   write

Rows with verified_lat and verified_lon both empty are skipped. The run stops before writing
anything if any row has only one of them, a value that is not a number, a point outside India,
a warehouse_id that appears twice, or a warehouse_id whose name or pincode differs from the
database. A warehouse whose coordinates are 'surveyed' is never overwritten.
All updates go in one transaction. dbo.usp_apply_pincode_coords never overwrites 'geocoded'.
"""
import argparse
import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

from common import connect
from geo_pincodes import LAT, LON, km

NEED = {"warehouse_id", "warehouse_name", "pincode", "proposed_lat", "proposed_lon",
        "verified_lat", "verified_lon"}


def number(text):
    try:
        return float(text)
    except ValueError:
        return None


def read_rows(path):
    """Return (updates, errors). Each update: (warehouse_id, name, pincode, lat, lon, proposed)."""
    updates, errors, seen = [], [], set()
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if missing := NEED - set(reader.fieldnames or []):
            sys.exit(f"Columns missing from {path}: {sorted(missing)}")
        for line, row in enumerate(reader, start=2):
            vlat, vlon = row["verified_lat"].strip(), row["verified_lon"].strip()
            if not vlat and not vlon:
                continue
            where = f"line {line} ({row['warehouse_name']})"
            if not vlat or not vlon:
                errors.append(f"{where}: fill both verified_lat and verified_lon, or neither")
                continue
            lat, lon = number(vlat), number(vlon)
            if lat is None or lon is None:
                errors.append(f"{where}: not a number: {vlat!r}, {vlon!r}")
                continue
            if not (LAT[0] <= lat <= LAT[1] and LON[0] <= lon <= LON[1]):
                errors.append(f"{where}: {lat}, {lon} is outside India (latitude first?)")
                continue
            wid = int(row["warehouse_id"])
            if wid in seen:
                errors.append(f"{where}: warehouse_id {wid} appears more than once")
                continue
            seen.add(wid)
            plat, plon = number(row["proposed_lat"].strip()), number(row["proposed_lon"].strip())
            proposed = (plat, plon) if plat is not None and plon is not None else None
            updates.append((wid, row["warehouse_name"], row["pincode"].strip(),
                            round(lat, 6), round(lon, 6), proposed))
    return updates, errors


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--apply", action="store_true", help="write the changes; without it, preview only")
    args = p.parse_args()
    if not args.file.is_file():
        sys.exit(f"File not found: {args.file}")

    updates, errors = read_rows(args.file)
    conn = connect("admin")
    cur = conn.cursor()
    cur.execute("SELECT warehouse_id, name, pincode, latitude, longitude, coord_source "
                "FROM dbo.warehouse")
    current = {r[0]: r for r in cur.fetchall()}
    conn.rollback()

    for wid, name, pin, lat, lon, _ in updates:
        db = current.get(wid)
        if db is None:
            errors.append(f"warehouse_id {wid} ({name}) is not in the database")
        elif db[1] != name or db[2] != pin:
            errors.append(f"warehouse_id {wid}: file says {name!r} {pin}, database says {db[1]!r} {db[2]}")
        elif db[5] == "surveyed":
            errors.append(f"warehouse_id {wid} ({name}) has surveyed coordinates; not overwriting")
    if errors:
        print("Nothing written. Fix these rows first:")
        for e in errors:
            print("  ", e)
        sys.exit(1)
    if not updates:
        print("No verified values in the file. Nothing to do.")
        return

    print(f"{len(updates)} warehouse(s) to set as geocoded:")
    for wid, name, pin, lat, lon, proposed in updates:
        db = current[wid]
        before = f"{db[3]}, {db[4]} [{db[5]}]" if db[5] else "none"
        moved = f", {km(proposed, (lat, lon)):.1f} km from the proposal" if proposed else ""
        print(f"  {wid} {name} ({pin}): {before} -> {lat}, {lon}{moved}")

    if not args.apply:
        print("Preview only. Run again with --apply to write.")
        conn.close()
        return

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    note = f"Verified by hand in {args.file.name}; imported {stamp}"
    try:
        for wid, _, _, lat, lon, _ in updates:
            cur.execute("UPDATE dbo.warehouse SET latitude = %s, longitude = %s, "
                        "coord_source = 'geocoded', coord_note = %s, "
                        "coord_updated_at = SYSUTCDATETIME() "
                        "WHERE warehouse_id = %s AND (coord_source IS NULL OR coord_source <> 'surveyed')",
                        (lat, lon, note, wid))
            if cur.rowcount != 1:
                raise RuntimeError(f"warehouse_id {wid} was not updated")
        conn.commit()
    except Exception:
        conn.rollback()
        print("Nothing written: the transaction was rolled back.")
        raise
    finally:
        conn.close()
    print(f"Set {len(updates)} warehouse(s) as geocoded.")


if __name__ == "__main__":
    main()
