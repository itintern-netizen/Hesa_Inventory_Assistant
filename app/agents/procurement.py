"""Agent 2: Procurement. Plain code, no model.

Input: the Product Resolver's resolution (product, unit, pack, quantity) and the officer's id from
the session. Output: the goods-only quote, written here from procedure results only.

  - Home warehouse first, compared with up to two nearest warehouses holding the full quantity,
    within the enabled states and max_delivery_km (dbo.policy_rule, applied in SQL by
    app.usp_quote_goods). Home always counts.
  - No single warehouse has it: a split suggestion from the nearest warehouses within the same
    limits (app.usp_split_goods). Nothing is reserved.
  - Delivery charge: "not set". Selling price never below the floor (SQL); the floor is never
    returned to the app (repo.FORBIDDEN_COLUMNS) and never shown.
"""
import datetime as dt
import time
from decimal import Decimal

import pymssql

IST = dt.timedelta(hours=5, minutes=30)
UNIT_NAMES = {"bx": "box", "bag": "bag", "gunny bag": "gunny bag", "pcs": "piece", "pk": "pack",
              "jar": "jar", "bucket": "bucket", "kg": "kg", "unit": "unit"}
GOODS_ONLY = "Goods price only, delivery not included."
DELIVERY_NOT_SET = "Delivery charge not set."


def money(x):
    return f"Rs {Decimal(x):,.2f}"


def qty_text(n):
    n = Decimal(n)
    return f"{n:,.0f}" if n == n.to_integral() else f"{n:,}"


def pack_text(uom, pcs):
    """'box of 90 pcs', or 'sold per piece' when the stock report gives no pack size."""
    unit = UNIT_NAMES.get(uom, uom)
    return f"{unit} of {qty_text(pcs)} pcs" if Decimal(pcs) > 0 else f"sold per {unit}"


def plural(unit, n):
    return unit if Decimal(n) == 1 or unit.endswith("s") else unit + "es" if unit.endswith("x") else unit + "s"


def _versus_home(price, qty, ref_price, unit):
    """Difference from the home price, in rupees. Never calls a warehouse a saving or better."""
    per_unit = Decimal(price) - Decimal(ref_price)
    total = per_unit * Decimal(qty)
    if per_unit == 0:
        return "Same price as home."
    word, more = ("costlier", "more") if per_unit > 0 else ("cheaper", "less")
    return (f"{money(abs(per_unit))} per {unit} {word} than home "
            f"({money(abs(total))} {more} on the goods total than the same quantity at the home price).")


def _place(l):
    return f"{l['warehouse']} ({l['district']}, {l['state']})"


def _other_line(n, l, unit, ref_price, qty):
    text = (f"{n}. {_place(l)}, about {Decimal(l['distance_km']):,.1f} km away (straight line, approximate "
            f"location): {money(l['unit_price'])} per {unit}, goods total {money(l['goods_total'])}.")
    if ref_price is not None:
        text += " " + _versus_home(l["unit_price"], qty, ref_price, unit)
    return text


def _what(h):
    unit = UNIT_NAMES.get(h["uom_code"], h["uom_code"])
    qty = h["requested_qty"]
    pack = f" ({pack_text(h['uom_code'], h['pcs_per_unit'])})" if Decimal(h["pcs_per_unit"]) > 0 else ""
    return unit, qty, f"{h['product']} (SKU {h['sku_code']}), {qty_text(qty)} {plural(unit, qty)}{pack}"


def format_split(h, split, lines):
    """The split suggestion: each part, one combined goods total. No delivery charge."""
    unit, qty, _ = _what(h)
    if not lines:
        return "No warehouse within the allowed area has priced stock of this to split from."
    covered = Decimal(split["covered_qty"])
    out = [f"Suggested split from the nearest warehouses (suggestion only, nothing reserved; "
           f"{GOODS_ONLY[:-1].lower()}):"]
    for l in lines:
        where = (f"Home, {l['warehouse']}" if l["is_home"]
                 else f"{_place(l)}, about {Decimal(l['distance_km']):,.1f} km away")
        out.append(f"{l['part_no']}. {where}: {qty_text(l['qty'])} {plural(unit, l['qty'])} at "
                   f"{money(l['unit_price'])} per {unit}, goods {money(l['goods_total'])}.")
    total = sum(Decimal(l["goods_total"]) for l in lines)
    out.append(f"Combined: {qty_text(covered)} {plural(unit, covered)}, goods total {money(total)}. {DELIVERY_NOT_SET}")
    if covered < Decimal(qty):
        out.append(f"That covers only {qty_text(covered)} of {qty_text(qty)} within the allowed area.")
    if Decimal(split["outside_policy_qty"]) > 0:
        n = split["outside_policy_qty"]
        out.append(f"Another {qty_text(n)} {plural(unit, n)} {'is' if Decimal(n) == 1 else 'are'} held outside "
                   "the allowed states or distance.")
    return "\n".join(out)


def format_quote(h, lines, split=None, split_lines=()):
    unit, qty, what = _what(h)
    until = f"Quote valid until {(h['expires_at'] + IST):%H:%M} IST."
    ref_price, ref_qty = h.get("home_ref_unit_price"), h.get("home_ref_qty")
    home_name = h["home_warehouse"]
    status = h["status"]

    if ref_price is None:
        home_note = f"No home price to compare: your home warehouse {home_name} has no priced stock of this."
    else:
        home_note = (f"Your home warehouse {home_name} has only {qty_text(ref_qty)} "
                     f"{plural(unit, ref_qty)}, at {money(ref_price)} per {unit} (home price, for reference).")

    if status == "quoted" and lines and lines[0]["is_home"]:
        home, others = lines[0], lines[1:]
        out = [f"Price comparison for {what}. {GOODS_ONLY}",
               f"1. Home, {home['warehouse']}: {money(home['unit_price'])} per {unit}, "
               f"goods total {money(home['goods_total'])}. No delivery needed."]
        for n, l in enumerate(others, 2):
            out.append(_other_line(n, l, unit, home["unit_price"], qty))
        if not others:
            out.append("No other warehouse has the full quantity to compare with (within the allowed states and distance).")
        else:
            out.append("Delivery charge for the other warehouses is not set.")
        out.append(until)
        return "\n".join(out)
    if status == "quoted":
        out = [f"You asked for {what}. {home_note}",
               ("The nearest warehouse with the full quantity" if len(lines) == 1
                else "The nearest warehouses with the full quantity") + f" ({GOODS_ONLY[:-1].lower()}):"]
        for n, l in enumerate(lines, 1):
            out.append(_other_line(n, l, unit, ref_price, qty))
        out.append(DELIVERY_NOT_SET)
        out.append(until)
        return "\n".join(out)
    tail = "" if ref_price is None else " " + home_note
    split_text = ("\n" + format_split(h, split, split_lines)) if split is not None else ""
    if status == "no_single_warehouse":
        return (f"No single warehouse within your allowed area has {what}. Across all warehouses there are "
                f"{qty_text(h['total_sellable_qty'])} sellable.{tail}{split_text}")
    if status == "outside_policy":
        return (f"Only warehouses outside your allowed area (enabled states and distance limit) hold the full "
                f"quantity of {what}.{tail}{split_text}")
    if status == "unavailable":
        return (f"Not enough stock for {what}. Sellable across all warehouses: "
                f"{qty_text(h['total_sellable_qty'])}, short by {qty_text(h['short_qty'])}. "
                f"I've recorded this as unmet demand.{tail}")
    if status == "needs_manual_price":
        return (f"A warehouse holds {what}, but its price can't be worked out from the stock report. "
                f"It needs manual pricing, so I can't quote it now.{tail}")
    return "Sorry, I couldn't get a quote for that."


def booking_hint(res):
    """How to book from this result (fixed wording; option numbers from the quote)."""
    if res.get("status") == "quoted" and res.get("options"):
        nums = [str(o["option_no"]) for o in res["options"]]
        return ("To book, reply \"book option " + nums[0] + "\"" + (f" (or {', '.join(nums[1:])})" if nums[1:] else "")
                + "; nothing is booked until you also reply yes.")
    parts = res.get("split_parts") or []
    if parts and sum(Decimal(p["qty"]) for p in parts) == Decimal(res.get("qty") or 0):
        return "To book this split, reply \"book split\"; nothing is booked until you also reply yes."
    return ""


class Procurement:
    """run(user_id, resolution) -> result dict. user_id must come from the signed-in session."""

    name = "Procurement"

    def __init__(self, repo):
        self.repo = repo

    def run(self, user_id, r):
        t0 = time.perf_counter()
        out = {"status": None, "text": "", "quote_id": None, "options": [], "split": None, "split_parts": [],
               "policy_max_km": None, "policy_states": None}
        try:
            header, lines = self.repo.quote(user_id, r["product_id"], r["uom_code"], r["pcs_per_unit"], r["qty"])
            split = parts = None
            if header["status"] in ("no_single_warehouse", "outside_policy"):
                split, parts = self.repo.split(user_id, r["product_id"], r["uom_code"], r["pcs_per_unit"], r["qty"])
        except pymssql.Error as e:
            code = e.args[0] if e.args else None
            out["status"] = "error"
            out["error"] = f"{type(e).__name__} {code}"
            out["text"] = ("The quantity must be a whole number above zero." if code == 50601
                           else "Sorry, I couldn't get a quote for that. Please try again.")
            out["seconds"] = round(time.perf_counter() - t0, 3)
            return out
        out.update(status=header["status"], quote_id=header["quote_id"],
                   policy_max_km=header.get("policy_max_km"), policy_states=header.get("policy_states"),
                   options=[{**{k: l[k] for k in ("option_no", "warehouse_id", "warehouse", "state", "is_home",
                                                  "unit_price", "goods_total", "distance_km")},
                             "district": l.get("district")} for l in lines],
                   split=split, split_parts=[{k: l[k] for k in ("part_no", "warehouse_id", "warehouse", "state",
                                                                "is_home", "qty", "unit_price", "goods_total")}
                                             for l in parts or []],
                   expires_at=header["expires_at"], product=header["product"], sku_code=header["sku_code"],
                   uom_code=header["uom_code"], pcs_per_unit=header["pcs_per_unit"], qty=header["requested_qty"],
                   home_warehouse=header.get("home_warehouse"), home_ref_unit_price=header.get("home_ref_unit_price"),
                   home_ref_qty=header.get("home_ref_qty"), total_sellable_qty=header.get("total_sellable_qty"),
                   short_qty=header.get("short_qty"),
                   text=format_quote(header, lines, split, parts or []))
        out["seconds"] = round(time.perf_counter() - t0, 3)
        return out
