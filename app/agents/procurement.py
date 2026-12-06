"""Agent 2: Procurement. Plain code, no model.

Input: the Product Resolver's resolution (product, unit, pack, quantity) and the officer's id from
the session. Output: the goods-only quote, written here from procedure results only.

  - ONE home-first plan (migration 023 and the decision of 2026-12-06):
      * home covers the quantity: home only (no comparison options);
      * home has some or none: ALL of home's sellable stock, then the nearest allowed warehouse(s) for the
        rest (app.usp_split_goods: home first, then by distance, enabled states and max_delivery_km), even if
        another single warehouse could fill everything. Status "split_plan"; booking stays all parts or none;
      * allowed stock still short: where the stock is, and a new quote for that quantity.
    Nothing is reserved by a quote.
  - Delivery (migration 020): per supplying warehouse, km x delivery_rate_per_km, at least
    delivery_min_charge_rs, rounded up; home 0. Options are chosen and compared by the final
    delivered price (goods + delivery). Goods prices never below the floor (SQL); the floor is never
    returned to the app (repo.FORBIDDEN_COLUMNS) and never shown. Delivery never covers a goods
    shortfall: it is added on top.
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
NOT_AVAILABLE = "not available"


def delivered(goods, delivery):
    """Final delivered price (goods + delivery), or None when the delivery charge is missing."""
    return None if delivery is None else Decimal(goods) + Decimal(delivery)


def delivered_text(goods, delivery):
    """'Rs 441.20 delivered (goods Rs 176.20 + delivery Rs 265.00)'."""
    total = delivered(goods, delivery)
    if total is None:
        return f"goods {money(goods)}, delivery charge {NOT_AVAILABLE}"
    return f"{money(total)} delivered (goods {money(goods)} + delivery {money(delivery)})"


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


def _versus_home_delivered(total, home_total):
    """Final delivered price compared with home's. Never calls a warehouse a saving or better."""
    if total is None or home_total is None:
        return ""
    diff = Decimal(total) - Decimal(home_total)
    if diff == 0:
        return "Same delivered price as home."
    return f"{money(abs(diff))} {'more' if diff > 0 else 'less'} than home, delivered."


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


def _other_line(n, l, unit, ref_price, qty, home_total=None):
    if "delivery_rs" in l:                  # own delivery rate (migration 020): final delivered price
        text = (f"{n}. {_place(l)}, about {Decimal(l['distance_km']):,.1f} km away (straight line, approximate "
                f"location): {delivered_text(l['goods_total'], l['delivery_rs'])}; {money(l['unit_price'])} per {unit}.")
        vs = _versus_home_delivered(delivered(l["goods_total"], l["delivery_rs"]), home_total)
        return text + (" " + vs if vs else "")
    text = (f"{n}. {_place(l)}, about {Decimal(l['distance_km']):,.1f} km away (straight line, approximate "
            f"location): {money(l['unit_price'])} per {unit}, goods total {money(l['goods_total'])}.")
    if ref_price is not None:
        text += " " + _versus_home(l["unit_price"], qty, ref_price, unit)
    return text


def _what(h):
    unit = UNIT_NAMES.get(h["uom_code"], h["uom_code"])
    qty = h["requested_qty"]
    pcs = Decimal(h["pcs_per_unit"])
    pack = (f" ({pack_text(h['uom_code'], pcs)}, {qty_text(pcs * Decimal(qty))} pieces in all)"
            if pcs > 0 and h["uom_code"] != "pcs" else
            f" ({pack_text(h['uom_code'], pcs)})" if pcs > 0 else "")
    return unit, qty, f"{h['product']} (SKU {h['sku_code']}), {qty_text(qty)} {plural(unit, qty)}{pack}"


def format_split(h, split, lines):
    """The split suggestion: each part, one combined goods total. No delivery charge."""
    unit, qty, _ = _what(h)
    if not lines:
        return "No warehouse within the allowed area has priced stock of this to split from."
    covered = Decimal(split["covered_qty"])
    own = "delivery_rs" in lines[0]
    out = [f"Suggested split from the nearest warehouses (suggestion only, nothing reserved"
           + ("):" if own else f"; {GOODS_ONLY[:-1].lower()}):")]
    for l in lines:
        where = (f"Home, {l['warehouse']}" if l["is_home"]
                 else f"{_place(l)}, about {Decimal(l['distance_km']):,.1f} km away")
        price = (delivered_text(l["goods_total"], l["delivery_rs"]) if own else f"goods {money(l['goods_total'])}")
        out.append(f"{l['part_no']}. {where}: {qty_text(l['qty'])} {plural(unit, l['qty'])} at "
                   f"{money(l['unit_price'])} per {unit}, {price}.")
    total = sum(Decimal(l["goods_total"]) for l in lines)
    if own:
        dl = [l["delivery_rs"] for l in lines]
        dsum = None if any(d is None for d in dl) else sum(Decimal(d) for d in dl)
        out.append(f"Combined: {qty_text(covered)} {plural(unit, covered)}, {delivered_text(total, dsum)}.")
    else:
        out.append(f"Combined: {qty_text(covered)} {plural(unit, covered)}, goods total {money(total)}. {DELIVERY_NOT_SET}")
    if covered < Decimal(qty):
        out.append(f"That covers only {qty_text(covered)} of {qty_text(qty)} within the allowed area.")
    if Decimal(split["outside_policy_qty"]) > 0:
        n = split["outside_policy_qty"]
        out.append(f"Another {qty_text(n)} {plural(unit, n)} {'is' if Decimal(n) == 1 else 'are'} held outside "
                   "the allowed states or distance.")
    return "\n".join(out)


def format_plan(h, parts, until):
    """The home-first plan: each warehouse with its quantity and delivered price, one total."""
    unit, qty, what = _what(h)
    own = bool(parts) and "delivery_rs" in parts[0]
    out = [f"You asked for {what}. Home first, then the nearest warehouses (all parts or none):"]
    for p in parts:
        where = (f"Home, {p['warehouse']}" if p["is_home"]
                 else f"{_place(p)}, about {Decimal(p['distance_km']):,.1f} km away")
        price = delivered_text(p["goods_total"], p["delivery_rs"]) if own else f"goods {money(p['goods_total'])}"
        out.append(f"{p['part_no']}. {where}: {qty_text(p['qty'])} {plural(unit, p['qty'])} at "
                   f"{money(p['unit_price'])} per {unit}, {price}.")
    goods = sum(Decimal(p["goods_total"]) for p in parts)
    dl = [p.get("delivery_rs") for p in parts]
    dsum = None if (not own or any(d is None for d in dl)) else sum(Decimal(d) for d in dl)
    out.append(f"Total: {delivered_text(goods, dsum)}." if own else f"Goods total {money(goods)}. {DELIVERY_NOT_SET}")
    if len(parts) > 1:
        out.append("Every supplying warehouse must approve its part; if one rejects, the whole order is cancelled.")
    out.append(until)
    return "\n".join(out)


def format_quote(h, lines, split=None, split_lines=()):
    unit, qty, what = _what(h)
    until = f"Quote valid until {(h['expires_at'] + IST):%H:%M} IST."
    ref_price, ref_qty = h.get("home_ref_unit_price"), h.get("home_ref_qty")
    home_name = h["home_warehouse"]
    status = h["status"]
    if status == "split_plan":
        return format_plan(h, split_lines, until)

    if ref_price is None:
        home_note = f"No home price to compare: your home warehouse {home_name} has no priced stock of this."
    else:
        home_note = (f"Your home warehouse {home_name} has only {qty_text(ref_qty)} "
                     f"{plural(unit, ref_qty)}, at {money(ref_price)} per {unit} (home price, for reference).")

    if status == "quoted" and lines and "delivery_rs" in lines[0]:
        return _format_delivered(h, lines, unit, qty, what, until, home_note, ref_price)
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
        out = (f"Not enough stock for {what}. Sellable across all warehouses: "
               f"{qty_text(h['total_sellable_qty'])}, short by {qty_text(h['short_qty'])}. "
               f"I've recorded this as unmet demand.{tail}")
        return out + format_available(h, split, split_lines)
    return _other_status(h, status, what, tail)


def format_available(h, split, lines):
    """All warehouses together are short: where the stock is within policy, how much each, distance and
    delivered price, and how to ask for what is there (a new quote; nothing is booked or reserved)."""
    unit, _, _ = _what(h)
    if split is None or not lines:
        return "\nNo warehouse within your allowed area has priced stock of this."
    own = "delivery_rs" in lines[0]
    out = ["\nWhere the stock is (within your allowed area, nothing reserved):"]
    for l in lines:
        where = (f"Home, {l['warehouse']}" if l["is_home"]
                 else f"{_place(l)}, about {Decimal(l['distance_km']):,.1f} km away")
        price = (delivered_text(l["goods_total"], l["delivery_rs"]) if own else f"goods {money(l['goods_total'])}")
        out.append(f"{l['part_no']}. {where}: {qty_text(l['qty'])} {plural(unit, l['qty'])}, {price}.")
    covered = Decimal(split["covered_qty"])
    out.append(f"Together {qty_text(covered)} {plural(unit, covered)}. To order what is available, say "
               f"\"{qty_text(covered)} {plural(unit, covered)}\" for a new quote; nothing is booked until you say yes.")
    return "\n".join(out)


def _other_status(h, status, what, tail):
    if status == "needs_manual_price":
        return (f"A warehouse holds {what}, but its price can't be worked out from the stock report. "
                f"It needs manual pricing, so I can't quote it now.{tail}")
    return "Sorry, I couldn't get a quote for that."


def _format_delivered(h, lines, unit, qty, what, until, home_note, ref_price):
    """Own delivery rate: every option with its final delivered price, cheapest delivered first
    (the quote's option order). Home has no delivery charge."""
    home = next((l for l in lines if l["is_home"]), None)
    home_total = delivered(home["goods_total"], home["delivery_rs"]) if home else None
    head = (f"Delivered prices for {what} (delivered to your home warehouse {h['home_warehouse']}):" if home
            else f"You asked for {what}. {home_note}\nDelivered prices (to your home warehouse):")
    out = [head]
    for l in lines:
        if l["is_home"]:
            out.append(f"{l['option_no']}. Home, {l['warehouse']}: {delivered_text(l['goods_total'], l['delivery_rs'])}; "
                       f"{money(l['unit_price'])} per {unit}. No delivery charge from home.")
        else:
            out.append(_other_line(l["option_no"], l, unit, ref_price, qty, home_total))
    out.append(until)
    return "\n".join(out)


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
            planned = False
            home_line = next((l for l in lines if l["is_home"]), None)
            if header["status"] == "quoted" and home_line:
                lines = [home_line]                  # home covers it: quote home only
            elif header["status"] == "quoted":
                # Home has some or none: all of home's stock, then the nearest allowed warehouse(s), even if
                # another single warehouse could fill everything. Booked all parts or none.
                split, parts = self.repo.split(user_id, r["product_id"], r["uom_code"], r["pcs_per_unit"], r["qty"])
                planned = bool(parts) and Decimal(split["covered_qty"]) == Decimal(header["requested_qty"])
                if planned:
                    header = dict(header, status="split_plan")
                    lines = []
                else:
                    split = parts = None             # not expected; fall back to the single-warehouse options
            # Also when even all warehouses together are short ("unavailable"): the split suggestion then
            # lists where the stock is (within policy) and how much; it can't be booked as it stands.
            if header["status"] in ("no_single_warehouse", "outside_policy", "unavailable"):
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
                             "district": l.get("district"),
                             **({"delivery_rs": l["delivery_rs"], "delivered_total": l.get("delivered_total")}
                                if "delivery_rs" in l else {})} for l in lines],
                   split=split, split_parts=[{**{k: l[k] for k in ("part_no", "warehouse_id", "warehouse", "state",
                                                                   "is_home", "qty", "unit_price", "goods_total")},
                                              "distance_km": l.get("distance_km"), "district": l.get("district"),
                                              **({"delivery_rs": l["delivery_rs"], "delivered_total": l.get("delivered_total")}
                                                 if "delivery_rs" in l else {})}
                                             for l in parts or []],
                   delivery_mode=header.get("delivery_mode"),
                   expires_at=header["expires_at"], product=header["product"], sku_code=header["sku_code"],
                   uom_code=header["uom_code"], pcs_per_unit=header["pcs_per_unit"], qty=header["requested_qty"],
                   home_warehouse=header.get("home_warehouse"), home_ref_unit_price=header.get("home_ref_unit_price"),
                   home_ref_qty=header.get("home_ref_qty"), total_sellable_qty=header.get("total_sellable_qty"),
                   short_qty=header.get("short_qty"),
                   text=format_quote(header, lines, split, parts or []))
        out["seconds"] = round(time.perf_counter() - t0, 3)
        return out
