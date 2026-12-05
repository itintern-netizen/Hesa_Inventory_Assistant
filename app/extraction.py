"""Checks on what a language model extracted from an officer's message.

Nothing a model says is trusted: every field is checked against the officer's own words, and
anything that cannot be traced back to the message is dropped. Pure functions; no model calls.
"""
import json

from text import FILLER, NUMBER_WORDS, PRICE_PREFIX, quantity_before_unit, SIZE_UNITS, UNIT_WORDS, normalize, numbers_in, similar, units_in


def parse_json(raw):
    """A JSON object from a model reply; tolerates a ```json fence. None if there is none."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[4:] if text.lower().startswith("json") else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def validate(raw, message):
    """Keep only what the officer actually wrote. Returns a dict with all four keys (None if dropped)."""
    out = {"product": None, "quantity": None, "unit": None, "pack_size": None, "message_product": None}
    data = raw if isinstance(raw, dict) else parse_json(raw)
    if data is None:
        return out
    msg_tokens = normalize(message)
    qty_numbers, size_numbers = numbers_in(message)

    q = data.get("quantity")
    if isinstance(q, str) and q.strip().isdigit():
        q = int(q.strip())
    if isinstance(q, (int, float)) and not isinstance(q, bool) and q == int(q) and 0 < q <= 1_000_000:
        if float(q) in qty_numbers and (quantity_before_unit(message) == int(q) or _opens_request(message, int(q))):
            out["quantity"] = int(q)
    if out["quantity"] is None:
        # The model's number is not in the message, or could be part of the product name
        # ("santoor soap 41"): use the officer's own number only if exactly one number stands
        # directly before a unit word; otherwise the app asks.
        out["quantity"] = quantity_before_unit(message)

    unit = data.get("unit")
    if isinstance(unit, str):
        code = UNIT_WORDS.get(unit.strip().lower())
        if code and code in units_in(message):
            out["unit"] = code
    if out["unit"] is None and out["quantity"] is not None and quantity_before_unit(message) == out["quantity"]:
        # The model left the unit out, but the officer's own words have "<quantity> <unit word>"
        # ("10 pieces"): use that unit, so the number is never read in another pack.
        codes = units_in(message) - {"kg"}
        if len(codes) == 1:
            out["unit"] = codes.pop()

    pack = data.get("pack_size")
    if isinstance(pack, str):
        try:
            pack = float(pack)
        except ValueError:
            pack = None
    if isinstance(pack, (int, float)) and not isinstance(pack, bool) and 0 < pack <= 100_000:
        if float(pack) in size_numbers and float(pack) != out["quantity"]:
            out["pack_size"] = float(pack)

    product = data.get("product")
    if isinstance(product, str) and len(product) <= 120:
        kept = []
        for t in normalize(product):
            if t in FILLER or (t in UNIT_WORDS and t != "kg"):
                continue
            if (out["quantity"] is not None and t.isdigit() and int(t) == out["quantity"]
                    and not _is_size(t, message)):
                continue        # the quantity copied into the product words
            if any(similar(t, m) >= 0.8 for m in msg_tokens):
                kept.append(t)
        if any(not t.isdigit() for t in kept):
            out["product"] = " ".join(kept)
    if out["product"]:
        out["message_product"] = message_product(message, out["quantity"])
    return out


def message_product(message, quantity):
    """The officer's message without the quantity, unit and filler words: a second, deterministic
    reading of the product, used when the model shortened it."""
    kept, qty_dropped = [], False
    toks = normalize(message)
    for i, t in enumerate(toks):
        if t in FILLER or (t in UNIT_WORDS and t != "kg"):
            continue
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        is_qty = (quantity is not None and not qty_dropped and not _is_size(t, message)
                  and (t == str(quantity) or NUMBER_WORDS.get(t) == quantity))
        if is_qty and (nxt in UNIT_WORDS or nxt == "" or not _is_size(t, message)):
            qty_dropped = True
            continue
        kept.append(t)
    return " ".join(kept) if any(not t.replace(".", "").isdigit() for t in kept) else None


def _is_size(token, message):
    toks = normalize(message)
    for i, t in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        price_prefix = i > 0 and toks[i - 1] in PRICE_PREFIX and not (i > 1 and toks[i - 2].isdigit())
        if t == token and (nxt in SIZE_UNITS or price_prefix):
            return True
    return False


def _opens_request(message, quantity):
    """True if the quantity is the first word of the request, after filler ("10 santoor soap",
    "I need 10 santoor soap"). A number after product words may be part of the name."""
    for t in normalize(message):
        if t in FILLER:
            continue
        return t == str(quantity) or NUMBER_WORDS.get(t) == quantity
    return False
