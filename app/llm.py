"""The LLM's only job: pull product words, quantity, unit and pack size out of a message.

It is called through an OpenAI-compatible /chat/completions endpoint (Ollama locally).
Its answer is never trusted: every field is checked against the officer's own words, and
anything that cannot be traced back to the message is dropped. It never sees stock, prices,
distances or warehouse names, and nothing it says is shown to the officer.
"""
import json
import time
import urllib.error
import urllib.request

from text import FILLER, NUMBER_WORDS, PRICE_PREFIX, quantity_before_unit, SIZE_UNITS, UNIT_WORDS, normalize, numbers_in, similar, units_in

SYSTEM = """You read one message from a field officer who wants to order goods from a warehouse.
Messages may be in English, Hindi or Hinglish (Hindi in Latin letters) and may have spelling mistakes.
Return ONLY a JSON object with exactly these keys:
  "product": the product words exactly as the officer typed them (brand, item, size), or null
  "quantity": how many units they want, as an integer, or null if not said
  "unit": the unit word they used (box, bag, piece, packet, jar, bucket, kg), or null
  "pack_size": pieces per unit if they said it (e.g. "box of 90" -> 90), or null
Rules: copy the product words as written; do not translate, correct or complete them.
Do not invent anything that is not in the message. A size such as "43 gm" or "1 kg" belongs to the product, not the quantity.
If the message is not an order request, return all nulls."""

EXAMPLES = [
    ("5 box santoor soap 43 gm", {"product": "santoor soap 43 gm", "quantity": 5, "unit": "box", "pack_size": None}),
    ("mujhe teen bori aashirvad atta 10kg chahiye", {"product": "aashirvad atta 10kg", "quantity": 3, "unit": "bori", "pack_size": None}),
    ("horlicks 5/- ka 2 dabba of 720", {"product": "horlicks 5/-", "quantity": 2, "unit": "dabba", "pack_size": 720}),
    ("hello, how are you", {"product": None, "quantity": None, "unit": None, "pack_size": None}),
]


class LlmError(Exception):
    pass


class Extractor:
    def __init__(self, settings):
        self.s = settings

    def _call(self, message):
        msgs = [{"role": "system", "content": SYSTEM}]
        for user, answer in EXAMPLES:
            msgs += [{"role": "user", "content": user}, {"role": "assistant", "content": json.dumps(answer)}]
        msgs.append({"role": "user", "content": message})
        body = json.dumps({"model": self.s.llm_model, "messages": msgs, "temperature": 0,
                           "response_format": {"type": "json_object"}}).encode()
        req = urllib.request.Request(f"{self.s.llm_base_url}/chat/completions", data=body,
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {self.s.llm_api_key}"})
        try:
            with urllib.request.urlopen(req, timeout=self.s.llm_timeout) as r:
                data = json.load(r)
            return data["choices"][0]["message"]["content"]
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as e:
            raise LlmError(str(e)) from e

    def extract(self, message):
        """Return (validated fields, raw LLM text, seconds)."""
        t0 = time.perf_counter()
        raw = self._call(message)
        return validate(raw, message), raw, time.perf_counter() - t0


def validate(raw, message):
    """Keep only what the officer actually wrote. Returns a dict with all four keys (None if dropped)."""
    out = {"product": None, "quantity": None, "unit": None, "pack_size": None, "message_product": None}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    msg_tokens = normalize(message)
    qty_numbers, size_numbers = numbers_in(message)

    q = data.get("quantity")
    if isinstance(q, str) and q.strip().isdigit():
        q = int(q.strip())
    if isinstance(q, (int, float)) and not isinstance(q, bool) and q == int(q) and 0 < q <= 1_000_000:
        if float(q) in qty_numbers:
            out["quantity"] = int(q)
    if out["quantity"] is None:
        # The model's number is not in the message: use the officer's own number only if exactly
        # one number stands directly before a unit word; otherwise the app asks.
        out["quantity"] = quantity_before_unit(message)

    unit = data.get("unit")
    if isinstance(unit, str):
        code = UNIT_WORDS.get(unit.strip().lower())
        if code and code in units_in(message):
            out["unit"] = code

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
