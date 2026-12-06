"""Agents 6-7: Aged-stock and Demand planning (LangGraph). Plain code, no model.

  load ─> aged_stock ─> demand ─> supply

  aged_stock  sellable stock older than aged_stock_days, warehouse-wise, highest value first
              (value at selling price; app.usp_aged_stock).
  demand      likely shortages in the next demand_horizon_days per warehouse and pack:
              expected demand = average daily demand over the history held x horizon;
              short = expected demand - sellable stock (rounded up), when above zero.
  supply      for each shortage, other warehouses of the same pack within enabled_states and
              max_delivery_km (straight line) of the short warehouse; aged stock first, then
              nearest. A source only gives its spare stock: sellable (already net of open orders'
              reservations) minus its own expected demand over the horizon. Split across sources
              when needed. Transfer cost: not set. Suggestions only: nothing is saved or moved.

Settings come from dbo.policy_rule on every run. Demand history and stock dates are generated
(TEST) data today; every output says so.
"""
import math
import time
from decimal import Decimal
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from agents.procurement import UNIT_NAMES, money, pack_text, plural, qty_text

FOOTER = "Based on generated demand and stock dates."


def km(a, b):
    """Haversine, radius 6371 km: the same formula as dbo.fn_distance_km."""
    (la1, lo1), (la2, lo2) = [(math.radians(x), math.radians(y)) for x, y in (a, b)]
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


class State(TypedDict, total=False):
    warehouse_id: int | None
    inputs: dict
    aged: list
    shortages: list
    runs: list


class Planning:
    name = "Planning"

    def __init__(self, repo):
        self.repo = repo
        g = StateGraph(State)
        for n in ("load", "aged_stock", "demand", "supply"):
            g.add_node(n, getattr(self, "_" + n))
        g.add_edge(START, "load")
        g.add_edge("load", "aged_stock")
        g.add_edge("aged_stock", "demand")
        g.add_edge("demand", "supply")
        g.add_edge("supply", END)
        self.graph = g.compile()

    def run(self, warehouse_id=None):
        """-> {"settings", "warehouses": [{..., "aged": [...], "shortages": [...]}], "runs", "footer"}.
        warehouse_id limits the output (not the calculation) to one warehouse."""
        out = self.graph.invoke({"warehouse_id": warehouse_id, "runs": []})
        return self._report(out)

    # ---- nodes

    @staticmethod
    def _timed(s, agent, t):
        return list(s.get("runs") or []) + [{"agent": agent, "seconds": round(time.perf_counter() - t, 3)}]

    def _load(self, s):
        t = time.perf_counter()
        rows, warehouses, settings = self.repo.planning_inputs()
        return {"inputs": {"rows": rows, "warehouses": {w["warehouse_id"]: w for w in warehouses},
                           "settings": settings[0]}, "runs": self._timed(s, "Planning data", t)}

    def _aged_stock(self, s):
        t = time.perf_counter()
        return {"aged": self.repo.aged_stock(s.get("warehouse_id")), "runs": self._timed(s, "Aged-stock", t)}

    def _demand(self, s):
        t = time.perf_counter()
        st, rows = s["inputs"]["settings"], s["inputs"]["rows"]
        horizon = st["demand_horizon_days"]
        out = []
        for r in rows:
            if not r["has_history"] or not horizon:
                continue
            expected = Decimal(r["avg_daily"] or 0) * horizon
            short = math.ceil(expected - Decimal(r["sellable_qty"]))
            if short > 0:
                out.append({**r, "expected": expected, "short_qty": short})
        out.sort(key=lambda x: (-x["short_qty"], x["warehouse_id"], x["product_id"]))
        return {"shortages": out, "runs": self._timed(s, "Demand planning", t)}

    def _supply(self, s):
        t = time.perf_counter()
        st, rows, whs = s["inputs"]["settings"], s["inputs"]["rows"], s["inputs"]["warehouses"]
        horizon, aged_days, max_km = st["demand_horizon_days"], st["aged_stock_days"], st["max_delivery_km"]
        states = {c.strip() for c in (st["enabled_states"] or "").split(",") if c.strip()}
        spare = {}
        for r in rows:                         # what each source can give without hurting itself
            own = math.ceil(Decimal(r["avg_daily"] or 0) * horizon) if horizon else 0
            spare[(r["warehouse_id"], r["product_id"], r["uom_code"], r["pcs_per_unit"])] = \
                max(0, int(Decimal(r["sellable_qty"]) - own))
        by_variant = {}
        for r in rows:
            by_variant.setdefault((r["product_id"], r["uom_code"], r["pcs_per_unit"]), []).append(r)
        result = []
        for sh in s["shortages"]:
            w = whs.get(sh["warehouse_id"])
            here = (w["latitude"], w["longitude"]) if w and w["latitude"] is not None else None
            cands = []
            for r in by_variant[(sh["product_id"], sh["uom_code"], sh["pcs_per_unit"])]:
                src = whs.get(r["warehouse_id"])
                key = (r["warehouse_id"], r["product_id"], r["uom_code"], r["pcs_per_unit"])
                if (r["warehouse_id"] == sh["warehouse_id"] or not src or spare.get(key, 0) <= 0 or here is None
                        or src["latitude"] is None or src["state_code"] not in states):
                    continue
                d = km(here, (src["latitude"], src["longitude"]))
                if max_km is None or d > float(max_km):
                    continue
                aged = r["age_days"] is not None and aged_days is not None and r["age_days"] > aged_days
                cands.append((not aged, d, r["warehouse_id"], key, aged, r["age_days"], src))
            cands.sort(key=lambda c: c[:3])
            need, picks = sh["short_qty"], []
            for _, d, wid, key, aged, age, src in cands:
                if need <= 0:
                    break
                take = min(spare[key], need)
                spare[key] -= take
                need -= take
                picks.append({"from_id": wid, "from": src["name"], "from_state": src["state_code"], "qty": take,
                              "distance_km": round(d, 1), "aged": aged, "age_days": age})
            result.append({**sh, "suggestions": picks, "uncovered": need})
        return {"shortages": result, "runs": self._timed(s, "Aged-stock supply", t)}

    # ---- report

    def _report(self, out):
        st, whs = out["inputs"]["settings"], out["inputs"]["warehouses"]
        only = out.get("warehouse_id")
        by_w = {}

        def wh(wid):
            w = whs[wid]
            return by_w.setdefault(wid, {"warehouse_id": wid, "name": w["name"], "state": w["state"],
                                         "district": w["district"], "aged": [], "shortages": []})
        for a in out["aged"]:
            unit = UNIT_NAMES.get(a["uom_code"], a["uom_code"])
            wh(a["warehouse_id"])["aged"].append({
                "product": a["product"], "sku": a["sku_code"], "pack": pack_text(a["uom_code"], a["pcs_per_unit"]),
                "qty": f"{qty_text(a['sellable_qty'])} {plural(unit, a['sellable_qty'])}", "age_days": a["age_days"],
                "received": str(a["received_date"]), "received_source": a["received_date_source"],
                "value": money(a["value"]) if a["value"] is not None else "not priced",
                "value_num": float(a["value"] or 0)})
        for sh in out["shortages"]:
            if only and sh["warehouse_id"] != only:
                continue
            unit = UNIT_NAMES.get(sh["uom_code"], sh["uom_code"])
            wh(sh["warehouse_id"])["shortages"].append({
                "product": sh["product"], "sku": sh["sku_code"], "pack": pack_text(sh["uom_code"], sh["pcs_per_unit"]),
                "sellable": f"{qty_text(sh['sellable_qty'])} {plural(unit, sh['sellable_qty'])}",
                "expected": f"{float(sh['expected']):,.1f}", "short_qty": sh["short_qty"],
                "short": f"{sh['short_qty']:,} {plural(unit, sh['short_qty'])}",
                "suggestions": [{**p, "qty_text": f"{p['qty']:,} {plural(unit, p['qty'])}",
                                 "transfer_cost": "not set"} for p in sh["suggestions"]],
                "uncovered": sh["uncovered"],
                "uncovered_text": f"{sh['uncovered']:,} {plural(unit, sh['uncovered'])}" if sh["uncovered"] else ""})
        warehouses = sorted(by_w.values(), key=lambda w: w["name"])
        for w in warehouses:
            w["shortages"].sort(key=lambda x: -x["short_qty"])
        def show(v):
            return None if v is None else f"{v.normalize():f}" if isinstance(v, Decimal) else str(v)
        return {"settings": {k: show(v) for k, v in st.items()},
                "warehouses": warehouses, "names": {wid: w["name"] for wid, w in whs.items()},
                "runs": out.get("runs", []), "footer": FOOTER}

    # ---- short chat text for one warehouse

    @staticmethod
    def chat_text(report, warehouse_id, what, limit=5):
        st = report["settings"]
        w = next((x for x in report["warehouses"] if x["warehouse_id"] == warehouse_id), None)
        name = w["name"] if w else (report.get("names") or {}).get(warehouse_id, "your home warehouse")
        lines = []
        if what == "aged":
            rows = (w or {}).get("aged") or []
            if not rows:
                lines.append(f"{name} has no sellable stock older than {st['aged_stock_days']} days.")
            else:
                lines.append(f"Aged stock at {name} (older than {st['aged_stock_days']} days), highest value first:")
                for i, a in enumerate(rows[:limit], 1):
                    lines.append(f"{i}. {a['product']} (SKU {a['sku']}), {a['pack']}: {a['qty']}, {a['age_days']} days "
                                 f"old, value {a['value']}.")
                if len(rows) > limit:
                    lines.append(f"…and {len(rows) - limit} more on the planning page.")
        else:
            rows = (w or {}).get("shortages") or []
            if not rows:
                lines.append(f"No likely shortages at {name} in the next {st['demand_horizon_days']} days.")
            else:
                lines.append(f"Likely shortages at {name} in the next {st['demand_horizon_days']} days:")
                for i, x in enumerate(rows[:limit], 1):
                    sup = "; ".join(f"{p['qty_text']} from {p['from']}" + (f" (aged, {p['age_days']} days)" if p["aged"] else "")
                                    + f", {p['distance_km']:,} km" for p in x["suggestions"])
                    lines.append(f"{i}. {x['product']} (SKU {x['sku']}), {x['pack']}: {x['sellable']} sellable, about "
                                 f"{x['expected']} expected, short {x['short']}. "
                                 + (f"Suggested: {sup}." if sup else "No spare stock within the allowed area.")
                                 + (f" Still short {x['uncovered_text']}." if x["uncovered"] and sup else ""))
                if len(rows) > limit:
                    lines.append(f"…and {len(rows) - limit} more on the planning page.")
                lines.append("Transfer cost not set. Suggestions only; nothing is moved.")
        lines.append(FOOTER)
        return "\n".join(lines)
