"""Chat flow: sign-in, then the Product Resolver agent (app/agents/product_resolver.py), then the
goods-only quote with the home price comparison.

Every number, product name and warehouse name in a reply comes from the app procedures.
No delivery charge is shown: no real delivery rate exists yet.
"""
import datetime as dt
import secrets
import time
from dataclasses import dataclass, field
from decimal import Decimal

import pymssql

from config import ROOT  # noqa: F401
from common import normalize_phone, verify_pin

IST = dt.timedelta(hours=5, minutes=30)
UNIT_NAMES = {"bx": "box", "bag": "bag", "gunny bag": "gunny bag", "pcs": "piece", "pk": "pack",
              "jar": "jar", "bucket": "bucket", "kg": "kg", "unit": "unit"}


@dataclass
class Session:
    user_id: int
    name: str
    home_warehouse: str
    thread_id: str = field(default_factory=lambda: secrets.token_hex(16))   # the agent's memory for this chat
    last_seen: float = field(default_factory=time.time)


@dataclass
class Reply:
    text: str
    choices: list = field(default_factory=list)
    resolved: dict | None = None        # what the Product Resolver confirmed, shown on screen
    trace: list = field(default_factory=list)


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


class ChatService:
    """Sign-in, then each message goes to the Product Resolver agent. A confirmed resolution goes
    to the existing goods-only quote step; anything else is the agent's question to the officer."""

    def __init__(self, repo, resolver):
        self.repo = repo
        self.resolver = resolver

    # ---------------------------------------------------------------- sign-in

    def sign_in(self, phone_text, pin):
        """Return (Session or None, message). Uses the existing officer procedures."""
        phone = normalize_phone(phone_text)
        if not phone or not (isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 8):
            return None, "Phone number or PIN not recognised."
        officer = self.repo.resolve_officer(phone)
        if not officer:
            return None, "Phone number or PIN not recognised."
        if officer["is_test"]:
            return None, "TEST officers cannot use this app."
        if officer["pin_hash"] is None:
            return None, "No PIN is set for this phone yet. Set one with db/set_officer_pin.py."
        locked = officer["pin_locked_until"]
        if locked and locked > dt.datetime.now(dt.timezone.utc).replace(tzinfo=None):
            return None, f"Too many wrong PINs. Try again after {(locked + IST):%H:%M} IST."
        ok = verify_pin(pin, officer["pin_hash"], officer["pin_salt"], officer["pin_iterations"])
        allowed = self.repo.record_pin_attempt(officer["user_id"], ok)
        if not (ok and allowed):
            return None, "Phone number or PIN not recognised."
        s = Session(user_id=officer["user_id"], name=officer["name"],
                    home_warehouse=officer["home_warehouse"])
        return s, f"Signed in as {officer['name']}. Home warehouse: {officer['home_warehouse']}."

    # ---------------------------------------------------------------- chat

    def handle(self, s, message):
        s.last_seen = time.time()
        out = self.resolver.turn(s.thread_id, message, s.user_id)
        if out["kind"] != "resolved":
            return Reply(out["text"], choices=out.get("choices") or [], trace=out.get("trace", []))
        r = out["resolution"]
        try:
            header, lines = self.repo.quote(s.user_id, r["product_id"], r["uom_code"], r["pcs_per_unit"], r["qty"])
        except pymssql.Error as e:
            code = e.args[0] if e.args else None
            text = ("The quantity must be a whole number above zero." if code == 50601
                    else "Sorry, I couldn't get a quote for that. Please try again.")
            return Reply(text, resolved=r, trace=out.get("trace", []))
        return Reply(format_quote(header, lines), resolved=r, trace=out.get("trace", []))


GOODS_ONLY = "Goods price only, delivery not included."


def _versus_home(price, qty, ref_price, unit):
    """Difference from the home price, in rupees. Never calls a warehouse a saving or better."""
    per_unit = Decimal(price) - Decimal(ref_price)
    total = per_unit * Decimal(qty)
    if per_unit == 0:
        return "Same price as home."
    word, more = ("costlier", "more") if per_unit > 0 else ("cheaper", "less")
    return (f"{money(abs(per_unit))} per {unit} {word} than home "
            f"({money(abs(total))} {more} on the goods total than the same quantity at the home price).")


def _other_line(n, l, unit, ref_price, qty):
    text = (f"{n}. {l['warehouse']} ({l['district']}, {l['state']}), about "
            f"{Decimal(l['distance_km']):,.1f} km away (straight line, approximate location): "
            f"{money(l['unit_price'])} per {unit}, goods total {money(l['goods_total'])}.")
    if ref_price is not None:
        text += " " + _versus_home(l["unit_price"], qty, ref_price, unit)
    return text


def format_quote(h, lines):
    unit = UNIT_NAMES.get(h["uom_code"], h["uom_code"])
    qty = h["requested_qty"]
    pack = f" ({pack_text(h['uom_code'], h['pcs_per_unit'])})" if Decimal(h["pcs_per_unit"]) > 0 else ""
    what = f"{h['product']} (SKU {h['sku_code']}), {qty_text(qty)} {plural(unit, qty)}{pack}"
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
            out.append("No other warehouse has the full quantity to compare with.")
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
        out.append("Delivery charge not set.")
        out.append(until)
        return "\n".join(out)
    tail = "" if ref_price is None else " " + home_note
    if status == "no_single_warehouse":
        return (f"No single warehouse has {what}. Across all warehouses there are "
                f"{qty_text(h['total_sellable_qty'])} sellable, but split across warehouses. "
                f"Split orders are not available yet.{tail}")
    if status == "unavailable":
        return (f"Not enough stock for {what}. Sellable across all warehouses: "
                f"{qty_text(h['total_sellable_qty'])}, short by {qty_text(h['short_qty'])}. "
                f"I've recorded this as unmet demand.{tail}")
    if status == "needs_manual_price":
        return (f"A warehouse holds {what}, but its price can't be worked out from the stock report. "
                f"It needs manual pricing, so I can't quote it now.{tail}")
    return "Sorry, I couldn't get a quote for that."
