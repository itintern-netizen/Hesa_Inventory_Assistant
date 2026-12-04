"""Chat flow: sign-in, then product -> pack -> quantity -> goods quote.

Every number, product name and warehouse name in a reply comes from the app procedures.
The LLM only turns the officer's words into search text, quantity, unit and pack size.
No delivery charge is shown: no real delivery rate exists yet.
"""
import datetime as dt
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal

import pymssql

from config import ROOT  # noqa: F401
from common import normalize_phone, verify_pin
import matcher
from llm import LlmError
from text import UNIT_WORDS, normalize

IST = dt.timedelta(hours=5, minutes=30)
UNIT_NAMES = {"bx": "box", "bag": "bag", "gunny bag": "gunny bag", "pcs": "piece", "pk": "pack",
              "jar": "jar", "bucket": "bucket", "kg": "kg", "unit": "unit"}
RESET_WORDS = {"cancel", "reset", "new", "start", "clear", "nahi", "rehne"}
HELP = ("Tell me the product and how many you need, for example \"5 boxes of Santoor soap 43 gm\" "
        "or \"teen bori atta\". Say \"new\" to start over.")


@dataclass
class Session:
    user_id: int
    name: str
    home_warehouse: str
    stage: str = "idle"                 # idle | choose_product | choose_variant | need_qty
    product: dict | None = None
    choices: list = field(default_factory=list)
    variants: list = field(default_factory=list)
    variant: dict | None = None
    qty: int | None = None
    unit: str | None = None
    pack: float | None = None
    last_seen: float = field(default_factory=time.time)

    def reset(self):
        self.stage, self.product, self.choices, self.variants = "idle", None, [], []
        self.variant, self.qty, self.unit, self.pack = None, None, None, None


@dataclass
class Reply:
    text: str
    choices: list = field(default_factory=list)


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
    def __init__(self, repo, extractor):
        self.repo = repo
        self.llm = extractor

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
        message = (message or "").strip()[:500]
        if not message:
            return Reply(HELP)
        words = set(normalize(message))
        if words & RESET_WORDS and len(words) <= 3:
            s.reset()
            return Reply("Okay, starting over. " + HELP)

        choice = self._choice_number(message)
        if s.stage == "choose_product" and choice is not None:
            if not 1 <= choice <= len(s.choices):
                return self._ask_product_choice(s, prefix=f"Please pick a number from 1 to {len(s.choices)}.")
            return self._set_product(s, s.choices[choice - 1])
        if s.stage == "choose_variant" and choice is not None:
            if not 1 <= choice <= len(s.variants):
                return self._ask_variant_choice(s, prefix=f"Please pick a number from 1 to {len(s.variants)}.")
            s.variant = s.variants[choice - 1]
            return self._next(s)
        if s.stage == "need_qty" and choice is not None:
            s.qty = choice
            return self._next(s)

        try:
            fields, _, _ = self.llm.extract(message)
        except LlmError:
            return Reply("I couldn't reach the language model just now. Please try again.")

        if fields["product"]:
            qty, unit, pack = fields["quantity"], fields["unit"], fields["pack_size"]
            s.reset()
            s.qty, s.unit, s.pack = qty, unit, pack
            kind, products = matcher.match(fields["product"], self.repo.catalog())
            if kind != "exact" and fields.get("message_product"):
                # The model may have shortened the name; the officer's full words may pin it down.
                kind2, products2 = matcher.match(fields["message_product"], self.repo.catalog())
                if kind2 == "exact":
                    kind, products = kind2, products2
            if kind == "none":
                return Reply(f"I couldn't find a product matching \"{fields['product']}\". "
                             "Please check the name, or give the SKU.")
            if kind == "exact":
                return self._set_product(s, products[0])
            s.stage, s.choices = "choose_product", products
            return self._ask_product_choice(s)

        if s.product and (fields["quantity"] or fields["unit"] or fields["pack_size"]):
            s.qty = fields["quantity"] or s.qty
            s.unit = fields["unit"] or s.unit
            s.pack = fields["pack_size"] or s.pack
            if fields["unit"] or fields["pack_size"]:
                s.variant = None
            return self._set_product(s, s.product, keep=True)

        return Reply("I didn't get the product or quantity. " + HELP)

    @staticmethod
    def _choice_number(message):
        m = re.fullmatch(r"\s*(?:no\.?|number|option|#)?\s*(\d{1,6})\s*\.?\s*", message, re.I)
        return int(m.group(1)) if m else None

    def _set_product(self, s, product, keep=False):
        s.product, s.choices = product, []
        s.variants = self.repo.variants(product["product_id"], product["sku_code"], s.user_id)
        if not s.variants:
            s.stage = "idle"
            return Reply(f"{product['name']} (SKU {product['sku_code']}) has no stock record in any warehouse.")
        options = s.variants
        if s.unit:
            options = [v for v in options if v["uom_code"] == s.unit] or options
        if s.pack:
            options = [v for v in options if Decimal(v["pcs_per_unit"]) == Decimal(str(s.pack))] or options
        if len(options) == 1:
            s.variant = options[0]
        elif not (keep and s.variant in options):
            s.variant, s.variants = None, options
        return self._next(s)

    def _next(self, s):
        if s.variant is None:
            s.stage = "choose_variant"
            return self._ask_variant_choice(s)
        if not s.qty:
            s.stage = "need_qty"
            unit = UNIT_NAMES.get(s.variant["uom_code"], s.variant["uom_code"])
            return Reply(f"{s.product['name']}, {pack_text(s.variant['uom_code'], s.variant['pcs_per_unit'])}. "
                         f"How many {plural(unit, 2)} do you need?")
        return self._quote(s)

    def _ask_product_choice(self, s, prefix=""):
        lines = [f"{i}. {p['name']} (SKU {p['sku_code']})" for i, p in enumerate(s.choices, 1)]
        head = (prefix + " " if prefix else "") + "Several products match. Which one do you mean? Reply with the number."
        return Reply(head + "\n" + "\n".join(lines), choices=[str(i) for i in range(1, len(lines) + 1)])

    def _ask_variant_choice(self, s, prefix=""):
        lines = []
        for i, v in enumerate(s.variants, 1):
            home = v["home_sellable_qty"]
            lines.append(f"{i}. {pack_text(v['uom_code'], v['pcs_per_unit'])}: "
                         f"{qty_text(home or 0)} at your home warehouse, "
                         f"{qty_text(v['total_sellable_qty'])} across all warehouses")
        head = ((prefix + " ") if prefix else "") + \
            f"{s.product['name']} comes in more than one pack. Which one? Reply with the number."
        return Reply(head + "\n" + "\n".join(lines), choices=[str(i) for i in range(1, len(lines) + 1)])

    def _quote(self, s):
        v, qty = s.variant, s.qty
        try:
            header, lines = self.repo.quote(s.user_id, s.product["product_id"], v["uom_code"],
                                            v["pcs_per_unit"], qty)
        except pymssql.Error as e:
            code = e.args[0] if e.args else None
            s.qty = None
            if code == 50601:
                s.stage = "need_qty"
                return Reply("The quantity must be a whole number above zero. How many do you need?")
            return Reply("Sorry, I couldn't get a quote for that. Please try again.")
        s.stage = "idle"
        return Reply(format_quote(header, lines))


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
