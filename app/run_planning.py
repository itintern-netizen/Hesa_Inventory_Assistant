"""Run the Aged-stock and Demand planning agents now and print the warehouse-wise result.
Read only: nothing is saved or moved. Connects as the app login.

  .venv/bin/python app/run_planning.py                 every warehouse
  .venv/bin/python app/run_planning.py --warehouse 12  one warehouse (GJ-Dahod)
"""
import argparse

from agents.planning import Planning
from repo import Repo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--warehouse", type=int)
    args = ap.parse_args()
    report = Planning(Repo()).run(args.warehouse)
    st = report["settings"]
    print(f"Stock as of {st['as_of']}; demand history {st['history_from']} to {st['history_to']} "
          f"({st['history_days']} days). Aged: older than {st['aged_stock_days']} days. Horizon "
          f"{st['demand_horizon_days']} days. Sources within {st['max_delivery_km']} km, states {st['enabled_states']}.")
    for w in report["warehouses"]:
        if args.warehouse and w["warehouse_id"] != args.warehouse:
            continue
        print(f"\n=== {w['name']} ({w['state']})")
        if w["aged"]:
            print(f"Aged stock ({len(w['aged'])}):")
            for a in w["aged"]:
                print(f"  {a['product']} (SKU {a['sku']}), {a['pack']}: {a['qty']}, {a['age_days']} days, {a['value']}")
        if w["shortages"]:
            print(f"Likely shortages ({len(w['shortages'])}):")
            for x in w["shortages"]:
                sup = "; ".join(f"{p['qty_text']} from {p['from']}{' (aged)' if p['aged'] else ''} {p['distance_km']} km"
                                for p in x["suggestions"]) or "no spare stock within the allowed area"
                print(f"  {x['product']} (SKU {x['sku']}), {x['pack']}: sellable {x['sellable']}, expected "
                      f"{x['expected']}, short {x['short']} -> {sup}"
                      + (f"; still short {x['uncovered_text']}" if x["uncovered"] else ""))
    print("\nTransfer cost not set. Suggestions only; nothing is moved.")
    print("Agents: " + ", ".join(f"{r['agent']} {r['seconds']:.2f}s" for r in report["runs"]))
    print(report["footer"])


if __name__ == "__main__":
    main()
