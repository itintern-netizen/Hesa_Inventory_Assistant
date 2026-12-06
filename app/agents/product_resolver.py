"""Agent 1: Product Resolver (LangGraph).

Input: one officer message. Output, per turn, exactly one of:
  - a resolution: product (id, SKU, name), unit, pack size and quantity, every value from the database;
  - a question back to the officer (a numbered list, a yes/no confirmation, or "how many?").

Rules:
  - The database is searched first (SKU, name, alias: app.usp_product_search_index). The model only
    reads the message and ranks the candidates the search returned. A product can only be chosen
    from those candidates; a model answer naming anything else is ignored.
  - Nothing is picked unless every typed word matches the product exactly. A spelling-tolerant or
    model-ranked match is always shown to the officer to confirm.
  - Follow-ups ("the second one", "doosra", "haan", "make it 10", "10 kar do") work on the state
    kept per chat session by the checkpointer.
  - Models come only from app/models.py; this module names no provider and no model.
  - Stock in the officer's allowed area (app/stock_area.py, optional): only products that have sellable stock
    there are offered, in-stock ones first, each with its stock status. A matched product with no stock in the
    area is never offered as a choice: the reply says so in one line (finished everywhere, or only outside the
    area) and offers up to 3 similar products that are in stock (same brand or type, same pack).
"""
import re
import time
from decimal import Decimal
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

import matcher
import product_vectors
from stock_area import join_names
from extraction import message_product, parse_json, validate
from text import FILLER, NUMBER_WORDS, SIZE_UNITS, UNIT_WORDS, normalize

MAX_OFFER = 6
UNIT_NAMES = {"bx": "box", "bag": "bag", "gunny bag": "gunny bag", "pcs": "piece", "pk": "pack",
              "jar": "jar", "bucket": "bucket", "kg": "kg", "unit": "unit"}

ORDINALS = {
    "first": 1, "1st": 1, "pehla": 1, "pehli": 1, "pahla": 1, "pahli": 1, "pehle": 1,
    "second": 2, "2nd": 2, "doosra": 2, "dusra": 2, "doosri": 2, "dusri": 2, "dusre": 2, "doosre": 2,
    "third": 3, "3rd": 3, "teesra": 3, "tisra": 3, "teesri": 3, "tisri": 3, "teesre": 3,
    "fourth": 4, "4th": 4, "chautha": 4, "chauthi": 4, "fifth": 5, "5th": 5, "paanchva": 5, "panchva": 5,
    "sixth": 6, "6th": 6,
}
LAST = {"last", "aakhri", "akhri", "aakhiri"}
YES = {"yes", "y", "haan", "han", "ha", "haa", "ji", "sahi", "correct", "right", "ok", "okay", "theek", "thik",
       "yeah", "yep", "confirm", "confirmed", "bilkul", "same", "wahi"}
NO = {"no", "nahi", "nahin", "nai", "na", "galat", "wrong", "nope", "not"}
RESET = {"cancel", "reset", "new", "start", "clear", "rehne", "chhodo", "chodo"}
# Words that make a number a quantity ("2 chahiye" = I need 2), never a list choice.
WANT = {"chahiye", "chaiye", "chahie", "chaahiye", "chahiyein", "need", "needs", "want", "wanted", "order",
        "send", "bhejo", "bhej", "dena", "de", "do", "dijiye", "milega"}
CHOICE_FILLER = (FILLER - WANT) | {"one", "wala", "wali", "vala", "vali", "wale", "option", "number", "no", "choice",
                                   "pick", "select", "take", "lo", "le", "lunga", "lungi", "lena", "that", "this",
                                   "it", "item"}
QTY_WORDS = CHOICE_FILLER | WANT | {"make", "change", "kar", "karo", "kardo", "karna", "badal", "badlo", "instead",
                                    "qty", "quantity", "set", "to", "only", "sirf", "bas", "total", "mujhe", "muje"}

INTERPRET = """You read one message from a field officer in an ongoing chat about ordering goods.
Messages may be English, Hindi or Hinglish (Hindi in Latin letters) and may be misspelled.
Context: {context}
Return ONLY a JSON object with these keys:
  "intent": "new_product" if the message names a product, "choose" if it picks an item from the list shown,
            "set_quantity" if it only changes or gives the quantity, "confirm" for yes, "reject" for no,
            "other" for anything else
  "product": the product words exactly as typed (brand, item, size), or null
  "quantity": how many units, as an integer, or null
  "unit": the unit word used (box, bag, piece, packet, jar, bucket, kg), or null
  "pack_size": pieces per unit if stated ("box of 90" -> 90), or null
Copy product words as written; do not translate, correct or complete them. Do not invent anything.
A size such as "43 gm" or "1 kg" belongs to the product, not the quantity."""

RANK = """A field officer typed: "{message}"
These products were found in the database:
{options}
Rank the products by how likely the officer means each one. Use only the numbers listed.
Return ONLY a JSON object: {{"ranking": [numbers, best first], "confident": true or false}}
"confident" is true only if the best one clearly matches every detail the officer typed."""


class State(TypedDict, total=False):
    message: str
    user_id: int
    home_id: int | None         # the officer's home warehouse (from the session), for the stock filter
    stage: str                  # idle | choose_product | confirm_product | choose_pack | need_qty | resolved
    candidates: list            # products offered (from the search only)
    product: dict | None
    packs: list
    pack: dict | None
    qty: int | None
    unit: str | None
    pack_size: float | None
    intent: str
    terms: list                 # search texts (officer's words)
    hints: dict                 # quantity / unit / pack size typed with a new product
    choice: int | None
    voice: bool                 # a live call: fewer questions, no model round trips for plain requests
    reply: dict                 # this turn's output
    trace: list                 # what happened this turn (model calls, timings), for the screen and tests


def _unit(code):
    return UNIT_NAMES.get(code, code)


def pack_label(uom, pcs):
    pcs = Decimal(pcs)
    return f"{_unit(uom)} of {pcs.normalize():f} pcs" if pcs > 0 else f"sold per {_unit(uom)}"


def _n(x):
    x = Decimal(x)
    return f"{x:,.0f}" if x == x.to_integral() else f"{x.normalize():,}"


def _plural(unit, n=2):
    return unit if n == 1 or unit.endswith("s") else unit + "es" if unit.endswith("x") else unit + "s"


def total_pieces(uom, pcs, qty):
    """Pieces in qty units of a pack ("10 boxes of 576" -> 5760), or None for loose pieces / no pack size."""
    if qty is None or uom == "pcs" or not pcs or Decimal(pcs) <= 0:
        return None
    return Decimal(pcs) * Decimal(qty)


def _has_product_words(text):
    """True if the text has a word that could name a product (not just yes/no, choice or quantity words)."""
    return any(not t.replace(".", "").isdigit() and t not in YES | NO | RESET | QTY_WORDS | set(ORDINALS) | LAST
               and t not in NUMBER_WORDS and t not in UNIT_WORDS for t in normalize(text or ""))


def follow_up(message, stage, offered):
    """Deterministic reading of short follow-ups. Returns (intent, value) or (None, None)."""
    toks = normalize(message)
    if not toks:
        return None, None
    words = set(toks)
    if words & RESET and len(toks) <= 3:
        return "reset", None
    if stage == "confirm_product":
        rest = words - CHOICE_FILLER - YES - NO
        if words & YES and not words & NO and not rest:
            return "confirm", None
        if words & NO and not rest - {"wo", "woh", "ye", "yeh"}:
            return "reject", None
    numbers = [t for t in toks if re.fullmatch(r"\d+", t)] + [t for t in toks if t in NUMBER_WORDS and t != "do"]
    if stage in ("choose_product", "choose_pack") and offered:
        picks = [ORDINALS[t] for t in toks if t in ORDINALS] + [offered for t in toks if t in LAST]
        numbers = [t for t in numbers if t not in CHOICE_FILLER]          # "the second one"
        rest = [t for t in toks if t not in CHOICE_FILLER and t not in ORDINALS and t not in LAST
                and not re.fullmatch(r"\d+", t)]
        if not rest:
            if len(picks) == 1 and not numbers:
                return "choose", picks[0]
            if not picks and len(numbers) == 1 and re.fullmatch(r"\d+", numbers[0]):
                return "choose", int(numbers[0])
    rest = [t for t in toks if t not in QTY_WORDS and t not in UNIT_WORDS and not re.fullmatch(r"\d+", t)
            and t not in NUMBER_WORDS]
    if not rest and len(numbers) == 1:
        v = int(numbers[0]) if numbers[0].isdigit() else NUMBER_WORDS[numbers[0]]
        if v > 0:
            units = {UNIT_WORDS[t] for t in toks if t in UNIT_WORDS}
            if len(units) == 1:
                # "10 pieces" / "8 boxes": the unit counts too, so 10 pieces is never read as 10 boxes.
                return "set_details", {"qty": v, "unit": units.pop()}
            return "set_quantity", v
    return None, None


# Voice mode (state["voice"], set by the Supervisor for a live call's tool) only changes HOW MANY questions are asked
# and skips the two model round trips for plain requests: it never relaxes a check (the quote, the area and the
# booking rules are untouched).
PRICE_NEXT = {"rupaye", "rupaya", "rupee", "rupees", "rupay", "rs", "mrp", "inr", "wala", "wali", "vala", "ka", "ki"}


def local_interpret(msg):
    """The officer's request read in code, for a live call (no model): the words as said, and a quantity only
    when the request opens with a number that is not a price or a size ("10 rupaye wala Lifebuoy" has none:
    the app asks once). extraction.validate() then keeps only what is really in the message."""
    toks = [t for t in normalize(msg) if t not in FILLER]
    if not toks or not any(not t.replace(".", "").isdigit() and t not in UNIT_WORDS and t not in NUMBER_WORDS
                           for t in toks):
        return None                                   # no product words (e.g. "yes"): the model path decides
    qty = None
    first, nxt = toks[0], (toks[1] if len(toks) > 1 else "")
    if nxt not in PRICE_NEXT and nxt not in SIZE_UNITS:
        if first.isdigit():
            qty = int(first)
        elif first in NUMBER_WORDS and first != "do":
            qty = NUMBER_WORDS[first]
    return {"product": msg, "quantity": qty, "unit": None, "pack_size": None, "intent": "new_product"}


class ProductResolver:
    """Build once per app; call turn() for each message. The model comes from app/models.py."""

    def __init__(self, repo, model, checkpointer=None, area=None):
        self.repo = repo
        self.model = model
        self.area = area                    # stock_area.AreaStock, or None: no stock filter
        self.graph = self._build().compile(checkpointer=checkpointer or InMemorySaver())

    # ------------------------------------------------------------------ public

    def turn(self, thread_id, message, user_id, home_warehouse_id=None, voice=False):
        """One officer message -> this turn's reply dict:
        {"kind": "resolved"|"question"|"not_found"|"no_stock"|"help"|"error", "text": str,
         "choices": [str], "resolution": {...} or None, "trace": [...]}"""
        out = self.graph.invoke({"message": (message or "").strip()[:500], "user_id": user_id,
                                 "home_id": home_warehouse_id, "voice": bool(voice)},
                                config={"configurable": {"thread_id": thread_id}})
        reply = dict(out["reply"])
        reply["trace"] = out.get("trace", [])
        return reply

    def drop_yes_no_question(self, thread_id):
        """A newer question (a booking or cancel waiting for yes) replaces "is this the product?",
        so a later yes can only answer the newest question."""
        config = {"configurable": {"thread_id": thread_id}}
        try:
            if (self.graph.get_state(config).values or {}).get("stage") == "confirm_product":
                self.graph.update_state(config, self._cleared())
        except Exception:
            pass

    # ------------------------------------------------------------------ graph

    def _build(self):
        g = StateGraph(State)
        for name in ("understand", "apply_follow_up", "search", "rank", "choose_pack", "ask_quantity", "resolve"):
            g.add_node(name, getattr(self, "_" + name))
        g.add_edge(START, "understand")
        g.add_conditional_edges("understand", self._after_understand,
                                ["apply_follow_up", "search", END])
        g.add_conditional_edges("apply_follow_up", self._next_step, ["choose_pack", "ask_quantity", "resolve", END])
        g.add_conditional_edges("search", lambda s: "rank" if s.get("candidates") and not s.get("reply") else END,
                                ["rank", END])
        g.add_conditional_edges("rank", self._next_step, ["choose_pack", "ask_quantity", "resolve", END])
        g.add_conditional_edges("choose_pack", self._next_step, ["ask_quantity", "resolve", END])
        g.add_edge("ask_quantity", END)
        g.add_edge("resolve", END)
        return g

    def _model_json(self, prompt, user_text, trace, step):
        t0 = time.perf_counter()
        msgs = [SystemMessage(prompt)] + ([HumanMessage(user_text)] if user_text else [HumanMessage("Answer now.")])
        try:
            raw = self.model.invoke(msgs).content
        except Exception as e:                       # model unreachable or failed: fall back, never guess
            trace.append({"step": step, "ok": False, "error": type(e).__name__,
                          "seconds": round(time.perf_counter() - t0, 2)})
            return None
        trace.append({"step": step, "ok": True, "seconds": round(time.perf_counter() - t0, 2)})
        return parse_json(raw if isinstance(raw, str) else str(raw))

    # ---- understand: deterministic follow-ups first, then the model

    def _understand(self, s):
        trace, msg = [], s["message"]
        upd = {"reply": {}, "trace": trace, "intent": "other", "terms": [], "choice": None}
        stage = s.get("stage") or "idle"
        offered = len(s.get("candidates") or []) if stage == "choose_product" else len(s.get("packs") or [])
        if not msg:
            upd["reply"] = self._help()
            return upd
        if re.fullmatch(r"\d{1,10}", msg) and not s.get("product") and stage not in ("choose_product", "choose_pack"):
            trace.append({"step": "follow_up", "intent": "sku_lookup"})
            upd.update(intent="new_product", terms=[msg], hints={})
            return upd
        intent, value = follow_up(msg, stage, offered)
        if intent:
            trace.append({"step": "follow_up", "intent": intent, "value": value})
            upd["intent"] = intent
            if intent == "choose":
                upd["choice"] = value
            if intent == "set_quantity":
                upd["qty"] = value
            if intent == "set_details":
                upd["qty"], upd["unit"] = value["qty"], value["unit"]
            if intent == "reset":
                upd.update(self._cleared())
                upd["reply"] = {"kind": "help", "text": "Okay, starting over. " + self._help()["text"], "choices": []}
            return upd

        context = {"idle": "no product chosen yet", "resolved": "a product was resolved already",
                   "choose_product": f"a list of {offered} products was shown",
                   "choose_pack": f"a list of {offered} packs was shown",
                   "confirm_product": "the officer was asked to confirm one product",
                   "need_qty": "the officer was asked how many"}[stage]
        data = local_interpret(msg) if s.get("voice") else None
        if data is not None:
            trace.append({"step": "interpret", "local": True})
        else:
            data = self._model_json(INTERPRET.format(context=context), msg, trace, "interpret") or {}
        fields = validate(data, msg)                 # only what the officer actually wrote
        mp = message_product(msg, fields["quantity"])
        model_intent = data.get("intent") if isinstance(data.get("intent"), str) else ""
        trace.append({"step": "interpret_checked", "intent": model_intent,
                      "model_json": bool(data), "model_quantity": data.get("quantity"),
                      "model_product": data.get("product"),
                      **{k: fields[k] for k in ("product", "quantity", "unit", "pack_size")}})

        terms = [t for t in (fields["product"], mp) if t and _has_product_words(t)]
        if terms:
            upd.update(intent="new_product", terms=terms,
                       hints={"qty": fields["quantity"], "unit": fields["unit"], "pack_size": fields["pack_size"]})
            return upd
        if model_intent == "confirm" and stage == "confirm_product":
            upd["intent"] = "confirm"
            return upd
        if model_intent == "reject" and stage == "confirm_product":
            upd["intent"] = "reject"
            return upd
        if s.get("product") and (fields["quantity"] or fields["unit"] or fields["pack_size"]):
            upd.update(intent="set_details", qty=fields["quantity"] or s.get("qty"),
                       unit=fields["unit"] or s.get("unit"), pack_size=fields["pack_size"] or s.get("pack_size"))
            return upd
        upd["reply"] = self._repeat_question(s)
        return upd

    def _after_understand(self, s):  # noqa: D401
        if s.get("reply"):
            return END
        return "search" if s["intent"] == "new_product" else "apply_follow_up"

    @staticmethod
    def _cleared():
        return {"stage": "idle", "candidates": [], "product": None, "packs": [], "pack": None,
                "qty": None, "unit": None, "pack_size": None}

    # ---- follow-ups on the current state

    def _apply_follow_up(self, s):
        intent, stage = s["intent"], s.get("stage") or "idle"
        if intent == "choose" and stage == "choose_product":
            cands = s["candidates"]
            if not 1 <= s["choice"] <= len(cands):
                return {"reply": self._ask_product(cands, prefix=f"Please pick a number from 1 to {len(cands)}.",
                                                   home=s.get("home_id"))}
            return {"product": cands[s["choice"] - 1], "candidates": [], "packs": [], "pack": None}
        if intent == "choose" and stage == "choose_pack":
            packs = s["packs"]
            if not 1 <= s["choice"] <= len(packs):
                return {"reply": self._ask_pack(s["product"], packs, prefix=f"Please pick a number from 1 to {len(packs)}.")}
            return {"pack": packs[s["choice"] - 1]}
        if intent == "confirm" and stage == "confirm_product":
            return {"product": s["candidates"][0], "candidates": [], "packs": [], "pack": None}
        if intent == "reject" and stage == "confirm_product":
            return {**self._cleared(), "reply": {"kind": "help", "choices": [],
                    "text": "Okay. Please type the product name again, or its SKU."}}
        if intent == "set_details" and s.get("product"):
            pk = s.get("pack")
            if pk and (not s.get("unit") or s["unit"] == pk["uom_code"]) and not s.get("pack_size"):
                return {}                            # same unit as the chosen pack: only the quantity changes
            return {"pack": None, "packs": []}       # unit or pack changed: choose the pack again
        if intent == "set_details":
            intent = "set_quantity"                  # no product yet: same as a bare quantity
        if intent == "set_quantity":
            if s.get("product"):
                return {}
            if stage == "choose_product":
                return {"reply": self._ask_product(s["candidates"], prefix=f"Noted: {s['qty']}.", home=s.get("home_id"))}
            return {"reply": {"kind": "help", "choices": [],
                              "text": f"Which product do you want {s['qty']} of? " + self._help()["text"]}}
        return {"reply": self._repeat_question(s)}

    def _next_step(self, s):
        if s.get("reply"):
            return END
        if not s.get("product"):
            return END
        if not s.get("pack"):
            return "choose_pack"
        if not s.get("qty"):
            return "ask_quantity"
        return "resolve"

    # ---- search (database) and rank (model)

    def _search(self, s):
        trace = list(s.get("trace") or [])
        index = self.repo.search_index()
        found, seen = [], set()
        # The most complete text first (usually the officer's own words), so a shorter reading by the
        # model cannot make a product look like it matches every detail typed.
        for n, term in enumerate(sorted(s["terms"], key=lambda t: -len(normalize(t)))):
            for h in matcher.search(term, index, limit=12):
                if h.product["product_id"] not in seen:
                    seen.add(h.product["product_id"])
                    if n:                            # found only by a shorter text: never an exact match
                        h.exact = h.near = False
                    found.append(h)
        found.sort(key=lambda h: (not h.exact, not h.full, -h.score))
        # No exact and no spelling-tolerant match: add the nearest GJ/MP catalog products by embedding
        # (only once the vectors are built; app/product_vectors.py). Never exact, so always shown to
        # confirm. Skipped when a word match exists: the embedding call is a network round trip.
        by_vector = []
        if not any(h.exact or h.full or h.near for h in found):
            longest = max(s["terms"], key=lambda t: len(normalize(t)))
            for score, p in product_vectors.nearest(longest, index):
                if p["product_id"] not in seen:
                    seen.add(p["product_id"])
                    by_vector.append(matcher.Hit(p, False, False, score, False, "embedding"))
            if by_vector:
                full = [h for h in found if h.full]
                found = full + by_vector + [h for h in found if not h.full]
        trace.append({"step": "search", "terms": s["terms"], "found": len(found),
                      "exact": sum(h.exact for h in found), "by_embedding": len(by_vector)})
        if not found:
            text = (f"I couldn't find a product matching \"{s['terms'][0]}\" by name, alias or SKU. "
                    "Please check the name, or give the SKU.")
            if (s.get("stage") or "idle") in ("choose_product", "choose_pack", "confirm_product", "need_qty"):
                again = self._repeat_question(s)          # keep the open question and its list
                again["text"] = again["text"].replace("I didn't get that. ", "")
                return {"trace": trace, "reply": {**again, "text": text + "\n" + again["text"]}}
            return {**self._cleared(), "trace": trace, "reply": {"kind": "not_found", "choices": [], "text": text}}
        exact = [h for h in found if h.exact]
        pool = exact if exact else found
        hints = s.get("hints") or {}
        if self._stock_on(s):
            home = s["home_id"]
            where = {h.product["product_id"]: self.area.where(home, h.product["product_id"]) for h in pool}
            ok = [h for h in pool if where[h.product["product_id"]] == "in_area"]
            best = pool[0]
            # Nothing in stock, or the product the officer named is out of stock: say so, offer similar ones.
            # (A brand search such as "Dove" just lists the in-stock products.)
            if not ok or (best.exact and where[best.product["product_id"]] != "in_area"
                          and not any(h.exact for h in ok)):
                trace.append({"step": "stock_filter", "decision": "none_in_area", "searched": len(pool)})
                return {**self._cleared(), "trace": trace, "qty": hints.get("qty"), "unit": hints.get("unit"),
                        "pack_size": hints.get("pack_size"), **self._unavailable(s, best.product)}
            trace.append({"step": "stock_filter", "kept": len(ok), "dropped": len(pool) - len(ok)})
            pool = ok
        return {**self._cleared(), "trace": trace, "qty": hints.get("qty"), "unit": hints.get("unit"),
                "pack_size": hints.get("pack_size"),
                "candidates": [dict(h.product, _exact=h.exact, _full=h.full, _near=h.near, _score=h.score) for h in pool[:12]]}

    def _rank(self, s):
        trace = list(s.get("trace") or [])
        cands = s["candidates"]
        exact = [c for c in cands if c["_exact"]]
        if len(exact) == 1:                          # every typed word matches this one product
            trace.append({"step": "rank", "decision": "exact_match"})
            return {"trace": trace, "product": self._clean(exact[0]), "candidates": []}
        if s.get("voice"):
            best = self._voice_best(cands, s)
            if best is not None:                     # one clear winner with stock at home: take it, no question
                trace.append({"step": "rank", "decision": "voice_clear_best"})
                return {"trace": trace, "product": self._clean(best), "candidates": []}
        order, confident = list(range(len(cands))), False
        if len(cands) > 1:
            listing = "\n".join(f"{i}. {c['name']}" for i, c in enumerate(cands, 1))
            data = self._model_json(RANK.format(message=s["message"].replace('"', "'"), options=listing),
                                    None, trace, "rank") or {}
            ranking = data.get("ranking") if isinstance(data.get("ranking"), list) else []
            picked = []
            for r in ranking:                         # only numbers that were listed; nothing else
                if isinstance(r, int) and not isinstance(r, bool) and 1 <= r <= len(cands) and r - 1 not in picked:
                    picked.append(r - 1)
            order = picked + [i for i in range(len(cands)) if i not in picked]
            confident = data.get("confident") is True and bool(picked)
            trace.append({"step": "rank_checked", "model_json": bool(data), "valid_picks": len(picked),
                          "model_top_sku": cands[picked[0]]["sku_code"] if picked else None,
                          "candidate_skus": [c["sku_code"] for c in cands], "confident": confident})
        ranked = [self._clean(cands[i]) for i in order][:MAX_OFFER]
        top = cands[order[0]]
        unique_full = top["_full"] and sum(c["_full"] for c in cands) == 1
        near = [c for c in cands if c["_near"]]
        if len(near) == 1 and near[0] is not top and not confident:
            ranked = [self._clean(near[0])] + [r for r in ranked if r["product_id"] != near[0]["product_id"]]
            top = near[0]
        if len(cands) == 1 or (confident and unique_full) or (len(near) == 1 and top is near[0]):
            trace.append({"step": "decide", "decision": "confirm_one"})
            return {"trace": trace, "stage": "confirm_product", "candidates": [ranked[0]], "reply": {
                "kind": "question", "choices": ["Yes", "No"],
                "options": {"ask": "confirm", "product": ranked[0]["name"], "sku": ranked[0]["sku_code"]},
                "text": f"Did you mean {ranked[0]['name']} (SKU {ranked[0]['sku_code']})? Reply yes or no."}}
        trace.append({"step": "decide", "decision": "ask_list", "offered": len(ranked)})
        return {"trace": trace, "stage": "choose_product", "candidates": ranked,
                "reply": self._ask_product(ranked, home=s.get("home_id"))}

    def _voice_best(self, cands, s):
        """A live call asks only when two or more products are close. The winner must match every word strongly and
        have stock at the home warehouse; strong rivals with a similar score make it a question, unless exactly one
        of the close products has stock at home (the others cannot be supplied from home)."""
        top = cands[0]
        if not (top.get("_full") or top.get("_exact")) or not (self.area and s.get("home_id")
                                                               and self.area.available(s["home_id"])):
            return None
        close = [top] + [c for c in cands[1:] if (c.get("_full") or c.get("_exact"))
                         and c.get("_score", 0) >= top.get("_score", 0) - 0.08]
        try:
            at_home = [c for c in close
                       if Decimal(self.area.product(s["home_id"], c["product_id"])["home"] or 0) > 0]
        except Exception:
            return None
        return at_home[0] if len(at_home) == 1 else None

    @staticmethod
    def _clean(c):
        return {k: c[k] for k in ("product_id", "sku_code", "name")}

    # ---- pack, quantity, result

    def _choose_pack(self, s):
        product = s["product"]
        packs = [{k: v[k] for k in ("uom_code", "pcs_per_unit", "home_sellable_qty", "total_sellable_qty")}
                 for v in self.repo.variants(product["product_id"], product["sku_code"], s["user_id"])]
        stock_note = None
        if packs and self._stock_on(s):
            # Only packs with sellable stock in the allowed area; the quantity shown is the area's, not all warehouses'.
            inside = self.area.product(s["home_id"], product["product_id"])["packs"]
            kept = [dict(p, total_sellable_qty=inside[(p["uom_code"], Decimal(p["pcs_per_unit"]))], in_area=True)
                    for p in packs if (p["uom_code"], Decimal(p["pcs_per_unit"])) in inside]
            if not kept:
                return {**self._cleared(), **self._unavailable(s, product)}
            if s.get("unit") and not any(p["uom_code"] == s["unit"] for p in kept) \
                    and any(p["uom_code"] == s["unit"] for p in packs):
                stock_note = f"{product['name']} has no stock in that pack in your area."
                return {"stage": "choose_pack", "packs": kept, "qty": None, "unit": None,
                        "reply": self._ask_pack(product, kept, prefix=stock_note)}
            packs = kept
        if not packs:
            return {"stage": "idle", "reply": {"kind": "no_stock", "choices": [], "resolution": None,
                    "text": f"{product['name']} (SKU {product['sku_code']}) has no stock record in any warehouse."}}
        options = packs
        if s.get("unit"):
            same = [p for p in options if p["uom_code"] == s["unit"]]
            if not same:
                # e.g. "10 pieces" but only boxes of 576: never read 10 as 10 boxes. Ask for the pack,
                # then how many of it.
                word = _unit(s["unit"])
                note = f"{product['name']} is not sold per {word}."
                return {"stage": "choose_pack", "packs": options, "qty": None, "unit": None,
                        "reply": self._ask_pack(product, options, prefix=note)}
            options = same
        if s.get("pack_size"):
            options = [p for p in options if Decimal(p["pcs_per_unit"]) == Decimal(str(s["pack_size"]))] or options
        if len(options) == 1:
            return {"pack": options[0], "packs": options}
        if s.get("voice"):
            # Use the pack that has stock at the home warehouse; ask only when two packs both have it.
            at_home = [p for p in options if Decimal(p.get("home_sellable_qty") or 0) > 0]
            if len(at_home) == 1:
                return {"pack": at_home[0], "packs": options}
        return {"stage": "choose_pack", "packs": options, "reply": self._ask_pack(product, options)}

    def _ask_quantity(self, s):
        unit = _unit(s["pack"]["uom_code"])
        return {"stage": "need_qty", "reply": {
            "kind": "question", "choices": [],
            "options": {"ask": "qty", "product": s["product"]["name"], "sku": s["product"]["sku_code"],
                        "pack": pack_label(s["pack"]["uom_code"], s["pack"]["pcs_per_unit"]), "unit": unit},
            "text": f"{s['product']['name']}, {pack_label(s['pack']['uom_code'], s['pack']['pcs_per_unit'])}. "
                    f"How many {_plural(unit)} do you need?"}}

    def _resolve(self, s):
        p, pk = s["product"], s["pack"]
        res = {"product_id": p["product_id"], "sku_code": p["sku_code"], "product": p["name"],
               "uom_code": pk["uom_code"], "pcs_per_unit": pk["pcs_per_unit"], "qty": s["qty"]}
        unit = _unit(pk["uom_code"])
        pieces = total_pieces(pk["uom_code"], pk["pcs_per_unit"], s["qty"])
        text = (f"Resolved: {p['name']} (SKU {p['sku_code']}), {pack_label(pk['uom_code'], pk['pcs_per_unit'])}, "
                f"quantity {s['qty']} {_plural(unit, s['qty'])}"
                + (f" ({_n(pieces)} pieces)" if pieces is not None else "") + ".")
        return {"stage": "resolved", "reply": {"kind": "resolved", "text": text, "choices": [], "resolution": res}}

    # ---- questions

    def _stock_label(self, home, product_id):
        """'In stock at your home warehouse' / 'In stock in your area', or None when stock is not checked."""
        if not (self.area and home and self.area.available(home)):
            return None
        st = self.area.product(home, product_id)
        return ("In stock at your home warehouse" if st["home"] > 0 else "In stock in your area") if st["area"] > 0 \
            else "No stock in your area"

    def _stock_on(self, s):
        return bool(self.area and s.get("home_id") and self.area.available(s["home_id"]))

    def _unavailable(self, s, product):
        """The matched product has no sellable stock in the officer's area. One short line (finished in all
        warehouses, or only outside the area, never a price), up to 3 similar products that are in stock, and a
        next step. With similar products the officer picks one (the list is the open question)."""
        home, name = s["home_id"], product["name"]
        where = self.area.where(home, product["product_id"])
        regions = self.area.product(home, product["product_id"])["regions"][:3] if where == "outside" else []
        alts = self.area.similar(home, product, self.repo.search_index())
        if where == "outside":
            line = (f"{name} is available only in warehouses outside your area, so I can't book it from here. "
                    f"It is in {join_names(regions)}. Ask your manager or head office.")
            ask = " Want a similar one that is in stock? " + join_names(a["name"] for a in alts) + "." if alts else ""
        else:
            line = f"{name} is finished in all your warehouses."
            ask = (" Same type in stock: " + ", ".join(a["name"] for a in alts) + ". Which one?") if alts else ""
        info = {"product": name, "sku": product["sku_code"], "where": where, "regions": regions}
        if not alts:
            return {"stage": "idle", "reply": {"kind": "no_stock", "choices": [], "resolution": None,
                    "options": {"ask": "no_stock", **info}, "text": line + " Tell me another product."}}
        listing = "\n".join(f"{i}. {a['name']} (SKU {a['sku_code']}), {self._stock_label(home, a['product_id'])}"
                            for i, a in enumerate(alts, 1))
        return {"stage": "choose_product", "candidates": alts, "reply": {
            "kind": "question", "choices": [str(i) for i in range(1, len(alts) + 1)], "resolution": None,
            "text": line + ask + "\n" + listing,
            "options": {"ask": "product", "unavailable": info,
                        "items": [{"n": i, "product": a["name"], "sku": a["sku_code"],
                                   "stock": self._stock_label(home, a["product_id"])} for i, a in enumerate(alts, 1)]}}}

    def _ask_product(self, products, prefix="", home=None):
        lines = [f"{i}. {p['name']} (SKU {p['sku_code']})" for i, p in enumerate(products, 1)]
        head = (prefix + " " if prefix else "") + "These products match. Which one do you mean? Reply with the number."
        return {"kind": "question", "text": head + "\n" + "\n".join(lines),
                "choices": [str(i) for i in range(1, len(lines) + 1)],
                "options": {"ask": "product", "items": [
                    {"n": i, "product": p["name"], "sku": p["sku_code"],
                     "stock": self._stock_label(home, p["product_id"])} for i, p in enumerate(products, 1)]}}

    def _ask_pack(self, product, packs, prefix=""):
        scope = "in your area" if packs and packs[0].get("in_area") else "across all warehouses"
        lines = [f"{i}. {pack_label(p['uom_code'], p['pcs_per_unit'])}: {_n(p['home_sellable_qty'] or 0)} at your "
                 f"home warehouse, {_n(p['total_sellable_qty'])} {scope}" for i, p in enumerate(packs, 1)]
        ask = ("comes in more than one pack. Which one? Reply with the number." if len(packs) > 1
               else "comes in this pack. Reply 1 to choose it, then say how many.")
        head = (prefix + " " if prefix else "") + f"{product['name']} {ask}"
        return {"kind": "question", "text": head + "\n" + "\n".join(lines),
                "choices": [str(i) for i in range(1, len(lines) + 1)],
                "options": {"ask": "pack", "product": product["name"], "sku": product["sku_code"], "note": prefix or None,
                            "in_area": scope == "in your area",
                            "items": [{"n": i, "pack": pack_label(p["uom_code"], p["pcs_per_unit"]), "uom_code": p["uom_code"],
                                       "home_qty": p["home_sellable_qty"] or 0, "total_qty": p["total_sellable_qty"]}
                                      for i, p in enumerate(packs, 1)]}}

    @staticmethod
    def _help():
        return {"kind": "help", "choices": [],
                "text": "Tell me the product and how many you need, for example \"5 boxes of Santoor soap 43 gm\" "
                        "or \"teen bori atta\". Say \"new\" to start over."}

    def _repeat_question(self, s):
        stage = s.get("stage") or "idle"
        if stage == "choose_product":
            return self._ask_product(s["candidates"], prefix="I didn't get that.", home=s.get("home_id"))
        if stage == "choose_pack":
            return self._ask_pack(s["product"], s["packs"], prefix="I didn't get that.")
        if stage == "confirm_product":
            c = s["candidates"][0]
            return {"kind": "question", "choices": ["Yes", "No"],
                    "options": {"ask": "confirm", "product": c["name"], "sku": c["sku_code"]},
                    "text": f"Did you mean {c['name']} (SKU {c['sku_code']})? Reply yes or no."}
        if stage == "need_qty":
            return {"kind": "question", "choices": [], "text": "How many do you need? Reply with a number."}
        h = self._help()
        h["text"] = "I didn't get the product or quantity. " + h["text"]
        return h

