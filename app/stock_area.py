"""Which products have sellable stock in an officer's ALLOWED AREA. Plain code, no model, no database change.

Data: the existing read-only procedure app.usp_planning_inputs (sellable stock per warehouse, product and
pack, warehouse locations, and the area settings max_delivery_km / enabled_states). It is cached for
CACHE_SECONDS, so a call that asks about stock never waits on it twice; the quote and the booking still re-check
stock in SQL, so a cached figure can only make an offer slightly stale, never book anything.

The allowed area is the same rule as app.usp_split_goods: the officer's home warehouse, plus every warehouse in
an enabled state within max_delivery_km (straight line, haversine, same as dbo.fn_distance_km). This module
reads that rule; it does not change it. No prices and no floor price are read or returned here.

If the data cannot be read, available() is False and callers skip the stock filter (fail open: nothing is
hidden and nothing is booked on this module's say-so).
"""
import logging
import math
import threading
import time
from decimal import Decimal

from text import FILLER, SIZE_UNITS, UNIT_WORDS, normalize

log = logging.getLogger("stock_area")
CACHE_SECONDS = 30


def _km(a, b):
    (la1, lo1), (la2, lo2) = [(math.radians(x), math.radians(y)) for x, y in (a, b)]
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def _name_tokens(name):
    """(brand, type words) of a product name: the first word, and the other words that are not sizes or numbers."""
    toks = [t for t in normalize(name) if not t.replace(".", "").isdigit() and t not in SIZE_UNITS
            and t not in UNIT_WORDS and t not in FILLER]
    return (toks[0] if toks else ""), set(toks[1:])


def join_names(names, last=" and "):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + last + names[-1]


class AreaStock:
    def __init__(self, repo):
        self.repo = repo
        self._lock = threading.Lock()
        self._data, self._at, self._failed_at = None, 0.0, 0.0
        self._areas = {}

    # ---------------------------------------------------------------- data

    def _load(self):
        now = time.time()
        with self._lock:
            if self._data is not None and now - self._at < CACHE_SECONDS:
                return self._data
            if self._data is None and now - self._failed_at < 5:
                return None                      # just failed: do not hammer the database
            try:
                rows, warehouses, settings = self.repo.planning_inputs()
            except Exception as e:                # unreadable: callers fail open
                log.warning("area stock unavailable: %s", type(e).__name__)
                self._failed_at = now
                return self._data                # an older copy, if there is one
            by_product, packs = {}, {}
            for r in rows:
                q = Decimal(r["sellable_qty"] or 0)
                by_product.setdefault(r["product_id"], []).append(
                    (r["warehouse_id"], r["uom_code"], Decimal(r["pcs_per_unit"]), q))
            st = settings[0] if settings else {}
            states = {c.strip() for c in (st.get("enabled_states") or "").split(",") if c.strip()}
            names = {w["state_code"]: w["state"] for w in warehouses if w.get("state_code")}
            self._data = {"by_product": by_product, "whs": {w["warehouse_id"]: w for w in warehouses},
                          "max_km": st.get("max_delivery_km"), "states": states, "state_names": names}
            self._at, self._areas = now, {}
            return self._data

    def available(self, home_id):
        d = self._load() if home_id else None
        return bool(d) and home_id in d["whs"] and d["max_km"] is not None and bool(d["states"])

    def area_ids(self, home_id):
        """Warehouse ids inside this officer's allowed area (home always)."""
        d = self._load()
        if home_id in self._areas:
            return self._areas[home_id]
        home = d["whs"][home_id]
        ids = {home_id}
        if home.get("latitude") is not None and home.get("longitude") is not None:
            for wid, w in d["whs"].items():
                if wid == home_id or w.get("latitude") is None or w.get("longitude") is None:
                    continue
                if w.get("state_code") in d["states"] and \
                        _km((home["latitude"], home["longitude"]), (w["latitude"], w["longitude"])) <= float(d["max_km"]):
                    ids.add(wid)
        self._areas[home_id] = ids
        return ids

    # ---------------------------------------------------------------- questions

    def product(self, home_id, product_id):
        """{"area": qty, "home": qty, "outside": qty, "regions": [state names outside the area holding stock],
        "packs": {(uom, pcs): qty in the area}} for one product. Quantities are units of each pack."""
        d = self._load()
        area = self.area_ids(home_id)
        out = {"area": Decimal(0), "home": Decimal(0), "outside": Decimal(0), "regions": [], "packs": {},
               "outside_packs": {}, "all_packs": set()}
        regions = []
        for wid, uom, pcs, q in d["by_product"].get(product_id, []):
            out["all_packs"].add((uom, pcs))
            if q <= 0:
                continue
            if wid in area:
                out["area"] += q
                out["packs"][(uom, pcs)] = out["packs"].get((uom, pcs), Decimal(0)) + q
                if wid == home_id:
                    out["home"] += q
            else:
                out["outside"] += q
                out["outside_packs"][(uom, pcs)] = out["outside_packs"].get((uom, pcs), Decimal(0)) + q
                state = d["whs"][wid].get("state")
                if state and state not in regions:
                    regions.append(state)
        out["regions"] = regions
        return out

    def where(self, home_id, product_id):
        """'in_area' | 'outside' | 'nowhere'."""
        s = self.product(home_id, product_id)
        return "in_area" if s["area"] > 0 else "outside" if s["outside"] > 0 else "nowhere"

    def similar(self, home_id, product, index, limit=3):
        """Up to `limit` products like this one (same brand, or the same type words) that have the same pack
        in stock in the allowed area. Best match first, then most stock."""
        brand, kind = _name_tokens(product["name"])
        mine = self.product(home_id, product["product_id"])["all_packs"]
        found = []
        for p in index:
            if p["product_id"] == product["product_id"]:
                continue
            b, k = _name_tokens(p["name"])
            score = (3 if brand and b == brand else 0) + len(kind & k)
            if not score:
                continue
            st = self.product(home_id, p["product_id"])
            if st["area"] <= 0 or (mine and not (mine & set(st["packs"]))):
                continue
            found.append((-score, -float(st["area"]), p["name"], p))
        found.sort(key=lambda x: x[:3])
        return [{k: p[k] for k in ("product_id", "sku_code", "name")} for *_, p in found[:limit]]

    def explain(self, home_id, home_name, product, index):
        """'Where is it / how much': the allowed-area limits in one sentence, the state or region, the quantity,
        and a next step. From stock and policy data only; never a price. -> English text."""
        from agents.product_resolver import _n, _plural, _unit, pack_label
        st = self.product(home_id, product["product_id"])
        name = product["name"]

        def amounts(packs):
            parts = [f"{_n(q)} {_plural(_unit(u), q)}" + (f" of {_n(p)} pcs" if Decimal(p) > 0 and u != "pcs" else "")
                     for (u, p), q in sorted(packs.items())]
            return join_names(parts[:2]) + (" and more packs" if len(parts) > 2 else "")

        limits = self.limits_text(home_id, home_name)
        if st["area"] > 0:
            home = f" {_n(st['home'])} of it is at your home warehouse." if st["home"] > 0 else ""
            return (f"{limits} {name} is in stock in your area: {amounts(st['packs'])}.{home} "
                    "Tell me how many you need.")
        alts = self.similar(home_id, product, index)
        nxt = (" Want a similar one that is in stock: " + join_names([a["name"] for a in alts], " or ") + "?"
               if alts else " Tell me another product.")
        if st["outside"] > 0:
            return (f"{limits} {name} is not in your area. It is in {join_names(st['regions'][:3])}: "
                    f"{amounts(st['outside_packs'])}, so I can't book it from here. Ask your manager or head office.{nxt}")
        return f"{name} is finished in all your warehouses.{nxt}"

    def limits_text(self, home_id, home_name=None):
        """The allowed area in one plain sentence (from the policy settings, not from the model)."""
        d = self._load()
        states = [d["state_names"].get(c, c) for c in sorted(d["states"])]
        km = Decimal(d["max_km"]).normalize()
        return (f"Your allowed area is your home warehouse{' ' + home_name if home_name else ''} and warehouses in "
                f"{join_names(states)} within {km:f} km of it.")
