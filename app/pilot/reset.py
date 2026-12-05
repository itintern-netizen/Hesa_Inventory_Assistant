"""Reset the pilot demo data: back up app/pilot/data/pilot.db (to app/pilot/data/backups/), then
recreate the 3 warehouses, distances, SKUs and stock, with no quotes or orders. MS SQL is not touched.
The SKU embedding cache is kept (it is only rebuilt for SKUs whose text changed).

  .venv/bin/python app/pilot/reset.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # app/

from pilot import db  # noqa: E402

if __name__ == "__main__":
    backup = db.reset()
    print(f"Pilot demo data reset: {db.path()}")
    print(f"Backup of the previous data: {backup}" if backup else "No previous pilot DB; created a new one.")
