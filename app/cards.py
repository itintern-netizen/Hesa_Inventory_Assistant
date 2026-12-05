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

from agents.procurement import UNIT_NAMES, booking_hint, pack_text, plural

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


def quote(proc, resolution, policy_text):
    """The Procurement result as a card. Options keep the quote's own option numbers."""
    m = match(resolution)
    if not proc or not proc.get("quote_id"):
        return {"type": "error", "code": "quote_failed", "match": m}
    unit, units = unit_names(proc["uom_code"], proc["qty"])
    home = next((o for o in proc["options"] if o["is_home"]), None)
    ref = proc.get("home_ref_unit_price")
    options = []
    for o in proc["options"]:
        base = home["unit_price"] if home else ref
        options.append({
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
                            "goods_total": p["goods_total"]} for p in parts],
                 "actions": [{"label": "Book split", "message": "book split"}]
                 if covered == Decimal(proc["qty"]) else []}
    return {
        "type": "quote", "quote_id": proc["quote_id"], "status": proc["status"], "match": m,
        "product": proc["product"], "sku": proc["sku_code"], "pack": pack_text(proc["uom_code"], proc["pcs_per_unit"]),
        "qty": proc["qty"], "unit": unit, "units": units, "expires_at": proc.get("expires_at"),
        "home_warehouse": proc.get("home_warehouse"),
        "home": next((x for x in options if x["is_home"]), None),
        "nearby": [x for x in options if not x["is_home"]],
        "home_ref": None if ref is None else {"unit_price": ref, "qty": proc.get("home_ref_qty")},
        "total_sellable_qty": proc.get("total_sellable_qty"), "short_qty": proc.get("short_qty"),
        "split": split, "delivery_charge_status": "not set", "goods_only": True,
        "policy_text": policy_text, "hint": booking_hint(proc),
        "refresh_message": m["change_text"] if m else None}


def question(resolver_out):
    o = resolver_out.get("options")
    if not o:
        return None
    card = {"type": "question", **{k: o[k] for k in ("ask", "product", "sku", "pack", "unit") if k in o}}
    if o["ask"] == "product":
        card["items"] = [{"n": i["n"], "product": i["product"], "sku": i["sku"],
                          "actions": [{"label": "Choose", "message": str(i["n"])}]} for i in o["items"]]
    elif o["ask"] == "pack":
        card["items"] = [{"n": i["n"], "pack": i["pack"], "home_qty": i["home_qty"], "total_qty": i["total_qty"],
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
