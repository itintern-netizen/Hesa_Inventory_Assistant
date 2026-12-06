"""Structured chat cards for the web app (web/). Built from the agents' own results, never from
reply text or model output. Every field is listed by name; the floor price and other internal
columns are never copied, and to_json() refuses them as a second check.

Card types (card["type"]):
  question   the Product Resolver asks: which product (ask=product), which pack (ask=pack),
             is this the product (ask=confirm), how many (ask=qty)
  quote      matched product + quantity, home price, nearby warehouses, split, validity
  confirm    the Order agent waits for yes (action=book | cancel)
  order      a booked order (event=booked | already_booked | status)
  cancelled, dropped, orders_link, error (code=...)
Each card may carry "actions": [{"label", "message"}]: what a button sends to /api/chat. The
messages are the same words the officer could type; the browser never builds agent wording.
"""
import datetime as dt
from decimal import Decimal

from agents.procurement import UNIT_NAMES, booking_hint, delivered, pack_text, plural

FORBIDDEN = {"floor_price", "delivery_charge", "road_km", "option_total", "pin_hash", "pin_salt", "officer_phone"}


def unit_names(uom, qty=2):
    unit = UNIT_NAMES.get(uom, uom)
    return unit, plural(unit, qty)


def match(resolution):
    """What the Product Resolver confirmed: product, pack and quantity."""
    if not resolution:
        return None
    unit, units = unit_names(resolution["uom_code"], resolution["qty"])
    return {"product": resolution["product"], "sku": resolution["sku_code"],
            "pack": pack_text(resolution["uom_code"], resolution["pcs_per_unit"]),
            "qty": resolution["qty"], "unit": unit, "units": units,
            "change_text": f"{resolution['qty']} {units} {resolution['product']}"}


def qty_word(n):
    n = Decimal(n)
    return f"{n:.0f}" if n == n.to_integral() else f"{n.normalize()}"


def total_pieces(uom, pcs, qty):
    """Pieces in all for a pack ("10 boxes of 576" -> 5760); None for loose pieces or no pack size."""
    if qty is None or uom == "pcs" or not pcs or Decimal(pcs) <= 0:
        return None
    return Decimal(pcs) * Decimal(qty)


def quote(proc, resolution, policy_text):
    """The Procurement result as a card. Options keep the quote's own option numbers."""
    m = match(resolution)
    if not proc or not proc.get("quote_id"):
        return {"type": "error", "code": "quote_failed", "match": m}
    unit, units = unit_names(proc["uom_code"], proc["qty"])
    home = next((o for o in proc["options"] if o["is_home"]), None)
    ref = proc.get("home_ref_unit_price")
    own = proc.get("delivery_mode") == "own_rate"
    home_total = delivered(home["goods_total"], home.get("delivery_rs")) if (own and home) else None
    options = []
    for o in proc["options"]:
        base = home["unit_price"] if home else ref
        final = delivered(o["goods_total"], o.get("delivery_rs")) if own else None
        options.append({
            # Own delivery rate (migration 020): delivery per warehouse and the final delivered price.
            # None means "not available". Compared with home by final delivered price.
            "delivery_rs": o.get("delivery_rs") if own else None, "delivered_total": final,
            "vs_home_delivered": (None if o["is_home"] or final is None or home_total is None
                                  else final - home_total),
            "option_no": o["option_no"], "warehouse": o["warehouse"], "district": o.get("district"),
            "state": o["state"], "is_home": o["is_home"], "unit_price": o["unit_price"],
            "goods_total": o["goods_total"], "distance_km": None if o["is_home"] else o["distance_km"],
            "vs_home_per_unit": None if o["is_home"] or base is None else Decimal(o["unit_price"]) - Decimal(base),
            "actions": [{"label": "Book", "message": f"book option {o['option_no']}"}]})
    parts = proc.get("split_parts") or []
    covered = sum((Decimal(p["qty"]) for p in parts), Decimal(0))
    split = None
    if parts:
        split = {"complete": covered == Decimal(proc["qty"]), "covered_qty": covered,
                 "goods_total": sum((Decimal(p["goods_total"]) for p in parts), Decimal(0)),
                 "parts": [{"part_no": p["part_no"], "warehouse": p["warehouse"], "state": p["state"],
                            "is_home": p["is_home"], "qty": p["qty"], "unit_price": p["unit_price"],
                            "district": p.get("district"),
                            "distance_km": None if p["is_home"] or p.get("distance_km") is None else p["distance_km"],
                            "goods_total": p["goods_total"], "delivery_rs": p.get("delivery_rs") if own else None,
                            "delivered_total": delivered(p["goods_total"], p.get("delivery_rs")) if own else None}
                           for p in parts],
                 "actions": ([{"label": "Book split" if len(parts) > 1 else "Book", "message": "book split"}]
                             if covered == Decimal(proc["qty"])
                             # Short everywhere: a new quote for what is there (same words the officer
                             # could say; the Product Resolver keeps the pack and changes the quantity).
                             else [{"label": f"Quote the {qty_word(covered)} available",
                                    "message": f"{qty_word(covered)} {unit_names(proc['uom_code'], covered)[1]}"}]
                             if proc["status"] == "unavailable" and covered > 0 else [])}
        if own:
            dl = [p.get("delivery_rs") for p in parts]
            split["delivery_rs"] = None if any(d is None for d in dl) else sum((Decimal(d) for d in dl), Decimal(0))
            split["delivered_total"] = delivered(split["goods_total"], split["delivery_rs"])
    return {
        "type": "quote", "quote_id": proc["quote_id"], "status": proc["status"], "match": m,
        "product": proc["product"], "sku": proc["sku_code"], "pack": pack_text(proc["uom_code"], proc["pcs_per_unit"]),
        "qty": proc["qty"], "unit": unit, "units": units,
        "total_pieces": total_pieces(proc["uom_code"], proc["pcs_per_unit"], proc["qty"]),
        # Only a quote with a price to confirm has a validity time (not-enough-stock and similar do not).
        "expires_at": proc.get("expires_at") if (proc["options"] or (split and split["complete"])) else None,
        "home_warehouse": proc.get("home_warehouse"),
        "home": next((x for x in options if x["is_home"]), None),
        "nearby": [x for x in options if not x["is_home"]],
        "home_ref": None if ref is None else {"unit_price": ref, "qty": proc.get("home_ref_qty")},
        "total_sellable_qty": proc.get("total_sellable_qty"), "short_qty": proc.get("short_qty"),
        "split": split, "delivery_charge_status": "set" if own else "not set", "goods_only": not own,
        "deliver_to": proc.get("home_warehouse"),
        "policy_text": policy_text, "hint": booking_hint(proc),
        "refresh_message": m["change_text"] if m else None}


def question(resolver_out):
    o = resolver_out.get("options")
    if not o:
        return None
    card = {"type": "question", **{k: o[k] for k in ("ask", "product", "sku", "pack", "unit", "note", "in_area",
                                                     "where", "regions") if k in o}}
    if o["ask"] == "product":
        # "stock": the stock status next to each product ("In stock at your home warehouse", ...), or None.
        # "unavailable": the product asked for had no stock in the allowed area (the items are similar ones).
        card["items"] = [{"n": i["n"], "product": i["product"], "sku": i["sku"], "stock": i.get("stock"),
                          "actions": [{"label": "Choose", "message": str(i["n"])}]} for i in o["items"]]
        if o.get("unavailable"):
            card["unavailable"] = o["unavailable"]
    elif o["ask"] == "pack":
        card["items"] = [{"n": i["n"], "pack": i["pack"], "uom_code": i.get("uom_code"), "home_qty": i["home_qty"], "total_qty": i["total_qty"],
                          "actions": [{"label": "Choose", "message": str(i["n"])}]} for i in o["items"]]
    elif o["ask"] == "confirm":
        card["actions"] = [{"label": "Yes", "message": "yes"}, {"label": "No", "message": "no"}]
    return card


def add_actions(card):
    """Buttons for the Order agent's cards (same words the officer could type)."""
    if not card:
        return card
    if card["type"] == "confirm":
        yes = "Yes, book" if card["action"] == "book" else "Yes, cancel"
        card["actions"] = [{"label": yes, "message": "yes"}, {"label": "No", "message": "no"}]
    return card


def to_json(x):
    """Decimals as strings, UTC datetimes as ISO with Z. Refuses forbidden keys anywhere."""
    if isinstance(x, dict):
        bad = FORBIDDEN & set(x)
        if bad:
            raise ValueError(f"card carries a forbidden field: {sorted(bad)}")
        return {k: to_json(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [to_json(v) for v in x]
    if isinstance(x, Decimal):
        return format(x, "f")              # as the database gives it: "1810.08", "20.000"
    if isinstance(x, dt.datetime):
        return (x if x.tzinfo is None else x.astimezone(dt.timezone.utc).replace(tzinfo=None)).isoformat(
            timespec="seconds") + "Z"
    if isinstance(x, dt.date):
        return x.isoformat()
    return x
