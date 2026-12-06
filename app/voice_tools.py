"""Tools for the real-time voice call, and the system instruction.

Every tool goes through the existing chat path, ChatService.handle() -> Supervisor, with the
signed-in session. Nothing here prices, quotes, books or cancels on its own, and no quote, price,
policy or order logic is repeated. The model only chooses which tool to call and with what words:
  - officer id, home warehouse and state come from the session, never from tool arguments;
  - prices, stock and warehouses in tool results come from the agents' cards (cards.to_json(), which
    refuses the floor price and other internal fields);
  - booking by voice: prepare_booking asks the Order agent for its "please confirm" card, the agent
    reads it back, and confirm_booking books only when app/voice_confirm.py's gate allows it (a clear
    yes from the officer's own transcribed words, in a new turn after an uninterrupted read-back, for
    a valid quote). The booking itself is the Order agent's usual "yes" (same SQL re-checks, same
    request key against duplicates). No tool cancels anything.
  - prices: one final delivered price per warehouse is given to the model; no goods/delivery
    breakdown, no per-unit price, never the floor.
"""
import asyncio
import time

import cards
from agents.order import read_message
from agents.product_resolver import NO, YES
from agents.supervisor import _is_order_request
from text import NUMBER_WORDS, normalize
from voice_confirm import BookingGate

LANGUAGES = {
    "en": "English", "hi": "Hindi", "te": "Telugu", "gu": "Gujarati",
}
LANGUAGE_CODES = {"en": "en-IN", "hi": "hi-IN", "te": "te-IN", "gu": "gu-IN"}

LANGUAGE_AUTO = """Language: reply in the language of the officer's LAST sentence (English, Hindi, Telugu or Gujarati)
and switch the moment the officer switches. Hinglish (Hindi in English words) is Hindi: answer in Hindi. Do not
force one language for the call. Brand and product names stay in Latin letters, exactly as the tool gives them: say
them the way an Indian speaker would. Every reply is in ONE language: never mix two languages in a reply, and never
say the same thing twice in two languages."""

LANGUAGE_FIXED = """Language: this whole call is in {name}. Speak only {name}, from the first word to the last, including
the order read-back, questions, numbers and amounts, even if the officer uses another language. Never mix in another
language and never repeat anything in a second language."""

SYSTEM_INSTRUCTION = """You are the voice assistant of Hesaathi field officers, on a live phone-style call. The officer is
usually outdoors with traffic, wind and people around. Be fast and short: no filler, no "Checking", no "Sure", never
repeat what the officer said.

{language}
Tool results and "[App]" notes are in English: say their content in the call language. Product names, SKUs and
warehouse names stay exactly as the tool gives them, in Latin letters. Say numbers and rupee amounts exactly as given.
{vocab}
Tools (the only source of any product, stock, price, total or order fact):
- find_product_and_quote: product, pack and quantity as said. It answers the app's questions too (a choice, a pack, a
  quantity, yes/no to "is this the product?"). When the product, pack and quantity are all known, its "say" already
  holds the quote AND the booking read-back in one: say it and wait for the officer's answer.
- prepare_booking: only to read the booking back again (after an interruption, or a changed mind). No arguments.
- confirm_booking: call it as soon as the officer answers the read-back, whatever they said. The app checks the officer's
  own words and books only on a clear yes.
- order_status: the officer's orders, or one order by number.
- stock_info: where the last product is and how much there is ("where is it", "how much stock", why not bookable).

Words officers use. Pass the product and unit words as said, every number as DIGITS, WITH the unit word they used:
- units: box, peti, dabba = box; bag, bori, thaila = bag; piece, pcs, nag, packet, pkt = piece. "teen peti" -> "3 peti".
- Hindi: ek 1, do 2, teen 3, char 4, paanch 5, chhe 6, saat 7, aath 8, nau 9, das 10, bees 20, pachaas 50, sau 100.
  Telugu: okati 1, rendu 2, moodu 3, naalugu 4, aidu 5, aaru 6, edu 7, enimidi 8, tommidi 9, padi 10, iravai 20, nooru 100.
  Gujarati: ek 1, be 2, tran 3, chaar 4, paanch 5, chha 6, saat 7, aath 8, nav 9, das 10, vees 20, so 100.
- "10 rupaye wala", "Rs 10 wala" name the Rs 10 pack: keep it next to the product ("Lifebuoy 10 rupaye wala").
- A brand alone or a brand with a type is a product search: pass those words; never pick a variant, pack or quantity.
- Ignore filler (umm, aaa, matlab, ante, haan-haan), repeated words and false starts. For a self-correction ("6... no,
  8", "chhe nahi aath") pass only the LAST value. If the product was said but the quantity was not, the app asks once:
  do not assume one and do not treat a short pause as the end of the order.

Speaking (very important): a tool's "say" is the exact reply, already short, in this order. Say all of it in the
call language, keep every name and number, end with its question, add nothing, make no list, never say "check the
screen" instead of answering. With no "say", speak the "reply" or facts in one or two short sentences. Never speak
distances, per-warehouse prices, option lists, goods price, delivery charge or per-unit prices; only if the officer
asks, give the breakdown from "facts". Never say or hint at a floor price. Every reply ends with one clear next step.
Call a tool at once, without saying anything first.

Strict rules:
- Never guess. If the product, pack or quantity is unclear, ask again for ONLY that part, keeping what was clear. If you
  heard only noise, a cough, traffic, "hmm" or nothing clear, it is not a request or an answer. If the tool says it
  could not hear well, say its "say" once; do not make up a product, pack or quantity.
- Never turn pieces into boxes or boxes into pieces; never invent or change a product, pack or quantity.
- Never state a number that is not in a tool result. Not in stock or outside the area: say the tool's "say" as given.
- Booking: the read-back in "say" is the only one. A booking happens only when confirm_booking returns an order number,
  from the officer's own clear yes after the full read-back; noise, silence, "hmm", a question or "no", "stop", "wait" is
  never a yes. If the officer interrupts the read-back, call prepare_booking and read it all again. Say the order number
  when booked: it waits for the warehouse manager's approval.
- You cannot cancel orders (the Orders screen does). If a tool cannot do something, say so simply and suggest typing.
- Only stock, prices and orders of our products. Politely decline anything else.
- Messages that start with "[App]" are facts from the app (a tap, typing). They are not the officer speaking."""


def system_instruction(language="auto", vocab=()):
    """The call's instruction for a language code from LANGUAGES, or "auto". vocab: brand and product words
    of the officer's area (app/voice_vocab.py), listed as hints for hearing, never as products to pick."""
    name = LANGUAGES.get(language)
    lang = LANGUAGE_FIXED.format(name=name) if name else LANGUAGE_AUTO
    hint = ("\nWords you may hear (brands and product words, for hearing only; never pick a product from this list): "
            + ", ".join(vocab) + ".") if vocab else ""
    return SYSTEM_INSTRUCTION.format(language=lang, vocab=hint)


TOOLS = [
    {"name": "find_product_and_quote",
     "description": ("Find a product and quote it for the officer's home warehouse and nearby warehouses. "
                     "Also answers the app's product questions (which product, which pack, how many, "
                     "is this the product)."),
     "parameters": {"type": "object", "properties": {
         "request": {"type": "string",
                     "description": ("The officer's words: product, pack size and quantity as said, e.g. "
                                     "'20 boxes Lifebuoy soap Rs 40', 'teen bori atta'; or an answer to the app's "
                                     "question, e.g. '2', '10 bags', 'yes'. Do not add anything the officer did not say.")}},
         "required": ["request"]}},
    {"name": "prepare_booking",
     "description": ("Get the booking confirmation for the latest quote's plan, to read back to the officer. "
                     "Call it with no arguments. Does not book."),
     "parameters": {"type": "object", "properties": {
         "option_number": {"type": "integer", "description": "The quote option number the officer chose."},
         "split": {"type": "boolean", "description": "True when the officer chose the split order."},
         "home": {"type": "boolean", "description": "True when the officer chose the home warehouse."}}}},
    {"name": "confirm_booking",
     "description": ("Call when the officer has answered the read-back. The app books only if the officer's own "
                     "words were a clear yes after the full read-back; otherwise it books nothing and says why."),
     "parameters": {"type": "object", "properties": {}}},
    {"name": "stock_info",
     "description": ("Where the last product asked about is and how much there is: the officer's allowed area in "
                     "one sentence, the state or region, and the quantity. Call it when the officer asks where it "
                     "is, how much stock there is, or why it cannot be booked. No arguments."),
     "parameters": {"type": "object", "properties": {}}},
    {"name": "order_status",
     "description": "The officer's recent orders and their status, or one order by its number.",
     "parameters": {"type": "object", "properties": {
         "order_id": {"type": "integer", "description": "The order number, if the officer said one."}}}},
]

CONFIRM_BY_TAP = ("A booking is waiting for the officer's answer. Use confirm_booking for the officer's yes or no; "
                  "it checks the officer's own words.")


HEAR_AGAIN = "I can't hear you well. Please move the mic closer or speak a little louder."

# Spoken filler, ignored. "matlab", "nahi", "no", "sorry", "actually", "mean" also mark a self-correction.
FILLER_SOUNDS = {"umm", "um", "uh", "uhh", "er", "erm", "aaa", "aa", "aah", "ah", "mmm", "hmm", "hm", "matlab", "ante", "arey", "arre"}
CORRECTION = {"no", "nahi", "nahin", "nai", "sorry", "actually", "matlab", "mean", "kaadu", "ledu", "kadu"}
_AMBIGUOUS_NUMBERS = {"do", "ek", "be"}


def _is_number(t):
    return t.isdigit() or (t in NUMBER_WORDS and t not in _AMBIGUOUS_NUMBERS)


def clean_request(text):
    """The officer's words without filler sounds, repeats and false starts; for a self-correction ("6... no, 8",
    "chhe nahi aath") the LAST number replaces the first. Nothing is added, and nothing is guessed: with no
    number on both sides of a correction word the words are left as said."""
    words = text.split()
    keys = [" ".join(normalize(w)) for w in words]
    keep = [i for i, k in enumerate(keys) if k and k not in FILLER_SOUNDS - {"matlab"}]
    words, keys = [words[i] for i in keep], [keys[i] for i in keep]
    out, outk = [], []
    for w, k in zip(words, keys):
        if outk and k == outk[-1] and not k.isdigit():
            continue                                # a repeated word ("lifebuoy lifebuoy")
        out.append(w)
        outk.append(k)
    for m, k in enumerate(outk):
        if k in CORRECTION:
            before = [i for i in range(m) if _is_number(outk[i])]
            after = [i for i in range(m + 1, len(outk)) if _is_number(outk[i])]
            if before and after:                    # drop the first number .. the correction word
                out = out[:before[-1]] + out[m + 1:]
                outk = outk[:before[-1]] + outk[m + 1:]
                break
    out = [w for w, k in zip(out, outk) if k not in ("matlab",)]
    return " ".join(out)


def message_for(name, args, waiting):
    """Tool call -> (chat message for ChatService.handle, or None and a refusal text).
    waiting: a booking or cancel is waiting for a yes in this chat."""
    if name == "find_product_and_quote":
        text = clean_request(" ".join(str(args.get("request") or "").split())[:300])
        if not text:
            return None, "No request was given. Ask the officer what product and how many."
        intent, _ = read_message(text)
        if intent == "cancel":
            return None, "Cancelling is not possible by voice. The officer can cancel on the Orders screen."
        if intent == "select":
            return None, "Use prepare_booking for booking an option."
        if intent == "status":
            return None, "Use order_status for orders."
        toks = set(normalize(text))
        if waiting and (toks & (YES | NO) or _is_order_request(text)):
            return None, CONFIRM_BY_TAP
        if _is_order_request(text) and not (toks - {"book", "order", "place", "confirm", "it", "this", "do", "karo",
                                                    "kardo", "kar", "please", "the", "now", "abhi"}):
            return None, "Use prepare_booking for booking an option."
        return text, None
    if name == "prepare_booking":
        if args.get("split"):
            return "book split", None
        if args.get("home"):
            return "book home", None
        n = args.get("option_number")
        if isinstance(n, (int, float)) and int(n) == n and 0 < n < 100:
            return f"book option {int(n)}", None
        return "book", None                   # no option given: the quote has one plan (the Order agent decides)
    if name == "order_status":
        n = args.get("order_id")
        if isinstance(n, (int, float)) and int(n) == n and n > 0:
            return f"order {int(n)} status", None
        return "my orders", None
    return None, "Unknown tool."


MAX_SPOKEN = 3          # long lists: the first three, then "more are on screen"


def _n(x):
    from agents.procurement import qty_text
    return qty_text(x)


def _rs(x):
    from decimal import Decimal
    return f"Rs {Decimal(x):,.2f}"


def _km(x):
    from decimal import Decimal
    return f"about {Decimal(x):,.1f} km away"


def _final(total):
    return (f"delivered to your location it will be {_rs(total)}" if total is not None
            else "the delivered price is not available")


def _more(items):
    return f" {len(items) - MAX_SPOKEN} more are on the screen." if len(items) > MAX_SPOKEN else ""


def _what(c):
    """'Fair & Lovely 10/-, box of 576 pcs, 10 boxes, that is 5,760 pieces'"""
    pieces = c.get("total_pieces")
    return (f"{c['product']}, {c['pack']}, {_n(c['qty'])} {c['units']}"
            + (f", that is {_n(pieces)} pieces in all" if pieces is not None else ""))


def speech(card):
    """The words to say for a card, in English (the model says them in the call language). Built here
    from the card's own fields, so every number comes from the tool result; the model never makes one up.
    One final delivered price per warehouse, no breakdown, never the floor."""
    if not card:
        return None
    t = card.get("type")
    if t == "quote":
        return _quote_speech(card)
    if t == "question":
        ask, items = card.get("ask"), card.get("items") or []
        if ask == "no_stock":
            return _no_stock_speech(card)
        if ask == "product":
            # Names, never a numbered list: one short question. Only products that are in stock are offered.
            names = [i["product"] for i in items[:MAX_SPOKEN]]
            more = " More are on the screen." if len(items) > MAX_SPOKEN else ""
            if card.get("unavailable"):
                return _no_stock_speech(card["unavailable"], names, more)
            return f"Which one: {_or(names)}?{more}"
        if ask == "pack":
            note = (card.get("note") + " ") if card.get("note") else ""
            return f"{note}{card['product']}: {_pack_choice(items[:MAX_SPOKEN])}?"
        if ask == "confirm":
            return f"Is it {card['product']}? Yes or no?"
        if ask == "qty":
            from agents.procurement import plural
            unit = card.get("unit") or "unit"
            return f"{card['product']}, {card.get('pack') or ''}. How many {plural(unit, 2)} do you need?".replace(", .", ".")
        return None
    if t == "confirm" and card.get("action") == "book":
        return readback(card)
    return None


def _pack_choice(items):
    """"per piece or per box" in plain words (never "per unit"); the full pack text when two packs share a unit."""
    from agents.procurement import UNIT_NAMES
    ucodes = [i.get("uom_code") for i in items]
    if all(ucodes) and len(set(ucodes)) == len(ucodes):
        return "per " + _or([UNIT_NAMES.get(u, u) for u in ucodes])
    return _or([i["pack"] for i in items])


def readback(card):
    """The one spoken step: what, who supplies it, one total, one question. "{Product}, {pack}, {quantity}.
    {home-first line if split}. Total Rs X, delivered to you. Book it?" Every figure is from the confirm card."""
    from agents.procurement import pack_text
    unit, units = cards.unit_names(card["uom_code"], card["qty"])
    parts = card.get("parts") or []
    home = next((p for p in parts if p.get("is_home")), None)
    others = [p for p in parts if not p.get("is_home")]
    line = ""
    if home and others:
        rest = "another warehouse" if len(others) == 1 else "other warehouses"
        line = f" {home['warehouse']} has {_n(home['qty'])} {units}. The rest will be sent from {rest}."
    elif others and not home:
        line = f" {_names(others)} will send it."
    return (f"{card['product']}, {pack_text(card['uom_code'], card['pcs_per_unit'])}, {_n(card['qty'])} {units}."
            f"{line} {_total(card.get('delivered_total'))} Book it?")


def _or(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def _no_stock_speech(info, alts=(), more=""):
    """Product not in stock in the officer's area. Cases: finished in all warehouses, or only outside the area
    (the state or region, never a price). Ends with one question or next step. alts: similar names in stock."""
    name, alts = info["product"], list(alts)
    if info.get("where") == "outside":
        line = (f"{name} is available only in warehouses outside your area, so I can't book it from here. "
                f"It is in {_names_and(info.get('regions') or [])}. Ask your manager or head office.")
        return line + (f" Want a similar one that is in stock: {_or(alts)}?{more}" if alts
                       else " Tell me another product.")
    line = f"{name} is finished in all your warehouses."
    return line + (f" Same type in stock: {', '.join(alts)}. Which one?{more}" if alts else " Tell me another product.")


def _names_and(names):
    names = list(names)
    if not names:
        return "another region"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _names(parts):
    names = [p["warehouse"] for p in parts]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _total(total):
    return (f"Total {_rs(total)}, delivered to you." if total is not None else "The total price is not available.")


def _quote_speech(c):
    """Short and plain: who supplies it, one delivered total, one yes/no question. No distances, no
    per-warehouse prices, no option lists, no delivery math (those are on the screen, and in facts() if asked)."""
    status = c.get("status")
    home_name = c.get("home_warehouse") or "your home warehouse"
    units = c["units"]
    sp = c.get("split") or {}
    parts = sp.get("parts") or []
    home_part = next((p for p in parts if p.get("is_home")), None)
    others = [p for p in parts if not p.get("is_home")]

    if status == "quoted" and c.get("home"):
        return (f"{home_name} has all {_n(c['qty'])} {units}. {_total(c['home'].get('delivered_total'))} "
                "Shall I prepare it for booking?")
    if status == "needs_manual_price":
        return "A warehouse holds it, but it needs manual pricing, so there is no price now."
    if parts and sp.get("complete"):
        total = sp.get("delivered_total")
        if home_part:
            rest = "another warehouse" if len(others) == 1 else "other warehouses"
            return (f"{home_name} has {_n(home_part['qty'])} {units}. The rest will be sent from {rest}. "
                    f"{_total(total)} Shall I prepare it for booking?")
        return (f"{home_name} doesn't have it. {_names(parts)} will send it. {_total(total)} "
                "Shall I prepare it for booking?")
    # Allowed stock is short: say how much there is and offer a new quote for that quantity.
    covered = sp.get("covered_qty") if parts else 0
    if parts and covered:
        return (f"Only {_n(covered)} {units} of {_n(c['qty'])} are available in your allowed area. "
                f"Shall I get a new quote for {_n(covered)}? Nothing is booked without your yes.")
    if status == "outside_policy":
        return f"Only warehouses outside your allowed area have {_n(c['qty'])} {units}."
    return "No warehouse in your allowed area has this in stock."


def facts(card):
    """Short, speakable facts from a card for the model. Card fields only (already floor-free)."""
    if not card:
        return None
    c = cards.to_json(card)
    t = c.get("type")
    if t == "quote":
        opts = [x for x in [c.get("home")] + (c.get("nearby") or []) if x]
        ref = c.get("home_ref") or {}
        na = "not available"
        return {"type": "quote", "product": c["product"], "sku": c["sku"], "pack": c["pack"], "qty": c["qty"],
                "units": c["units"], "status": c["status"],
                "home_warehouse": c.get("home_warehouse") or na,
                "home_has_full_quantity": bool(c.get("home")),
                "home_has": (ref["qty"] if ref.get("qty") is not None
                             else f"at least {c['qty']}" if c.get("home") else na),
                "total_sellable_everywhere": c.get("total_sellable_qty") if c.get("total_sellable_qty") is not None else na,
                "short_qty": c.get("short_qty"),
                "deliver_to": c.get("deliver_to") or na,
                # One final price per warehouse: goods + delivery to the officer's home warehouse.
                "options": [{"option_number": o["option_no"], "warehouse": o["warehouse"], "is_home": o["is_home"],
                             "delivered_price": o.get("delivered_total") or na,
                             "distance_km": o["distance_km"]} for o in opts],
                "total_pieces": c.get("total_pieces"),
                "split": None if not c.get("split") else {
                    "complete": c["split"]["complete"], "covered_qty": c["split"]["covered_qty"],
                    "delivered_price": c["split"].get("delivered_total") or na,
                    # Only for when the officer asks for the breakdown; the spoken answer never reads it out.
                    "parts": [{"warehouse": p["warehouse"], "is_home": p["is_home"], "qty": p["qty"],
                               "distance_km": p.get("distance_km"), "goods_price": p.get("goods_total"),
                               "delivery_charge": p.get("delivery_rs"),
                               "delivered_price": p.get("delivered_total") or na} for p in c["split"]["parts"]]},
                "policy": c.get("policy_text")}
    if t == "confirm":
        unit, units = cards.unit_names(card["uom_code"], card["qty"])
        from agents.procurement import pack_text
        return {"type": "confirm", "action": c["action"], "product": c["product"], "sku": c["sku"],
                "pack": pack_text(card["uom_code"], card["pcs_per_unit"]), "qty": c["qty"], "units": units,
                "warehouses": [{"warehouse": p["warehouse"], "is_home": p["is_home"], "qty": p["qty"]}
                               for p in c["parts"]],
                "delivered_price": c.get("delivered_total") or "not available",
                "deliver_to": c.get("deliver_to") or "not available",
                "next_step": ("Read back product, pack, quantity, warehouse(s) and the delivered price in full, then ask "
                              "yes or no and wait. When the officer answers, call confirm_booking. Nothing is booked yet.")}
    return {k: v for k, v in c.items() if k not in ("actions",)}


def _not_understood(reply):
    """The Product Resolver could not tell the product, pack or quantity from the officer's words."""
    t = reply.text or ""
    return reply.kind == "not_found" or t.startswith("I didn't get") or "\nI didn't get that." in t


def tool_result(reply):
    """What the model gets back from a tool: facts from the card, and the reply text the officer would see
    when typing (left out for quotes and confirmations: it holds the price breakdown, which is not spoken)."""
    out = {"kind": reply.kind}
    say = speech(reply.card)
    if say:
        # Fixed words built from the card: the model must say all of it (in the call language).
        out["say"] = say
    f = facts(reply.card)
    if not say and not (f and f.get("type") in ("quote", "confirm")):
        out["reply"] = reply.text
    if f:
        out["facts"] = f
    if reply.notice:
        out["notice"] = reply.notice.get("text")
    return out


class OfficerToolset:
    """The field officer call (MS SQL data, signed-in session). Booking by voice goes through the
    BookingGate (app/voice_confirm.py), checked here in code on every confirm_booking call.
    language: "auto" (follow the officer) or a LANGUAGES code used for the whole call."""
    tools = TOOLS

    def __init__(self, svc, get_session, run_turn, payload, language="auto"):
        self.svc, self.get_session, self.run_turn, self.payload = svc, get_session, run_turn, payload
        self.language = language if language in LANGUAGES else "auto"
        self.system_instruction = system_instruction(self.language)
        self.gate = BookingGate()
        self.misses = 0          # product requests in a row the app could not understand
        self.unclear_answers = 0 # read-back answers in a row that were not a clear yes or no
        self.asked_again = 0     # times the assistant had to ask again (pilot measurement)
        self.interruptions = 0   # times the officer spoke over the assistant (pilot measurement)
        self.client_stats = {}   # mic levels and noise from the browser (numbers only, no audio)
        self.last_sku = None     # the product the last card was about (for stock_info)
        self.record = None       # voice_record.CallRecord (pilot numbers), set by app/main.py

    def build_vocab(self, repo, area, home_id, limit):
        """Add the area's brand/product words to the call instruction (words only). Never raises."""
        try:
            from voice_vocab import area_words
            words = area_words(repo, area, home_id, limit)
            if words:
                self.system_instruction = system_instruction(self.language, words)
        except Exception as e:
            import logging
            logging.getLogger("voice").warning("voice vocabulary skipped: %s", type(e).__name__)

    def _waiting_for_yes(self, session):
        sup = self.svc.supervisor
        pending, last_key = sup.order.pending(session.thread_id)
        stage, _ = sup._resolver_stage(session.thread_id)
        return bool(pending) or (bool(last_key) and stage != "confirm_product")

    def _pending_book(self, session):
        pending, _ = self.svc.supervisor.order.pending(session.thread_id)
        return pending if pending and pending.get("kind") == "book" else None

    async def call(self, name, args, send_json):
        import logging
        from voice_call import EndCall
        session = self.get_session()
        if not session:
            raise EndCall("session_timeout")
        if name == "confirm_booking":
            return await self._confirm(session, send_json)
        if name == "stock_info":
            return await asyncio.to_thread(self._stock_info, session)
        refusal = {}

        def check(sess):
            msg, why = message_for(name, args, self._waiting_for_yes(sess))
            refusal["text"] = why
            return msg

        hint = "product" if name == "find_product_and_quote" else None    # skips the routing model
        t_turn = time.perf_counter()
        asked, reply = await asyncio.to_thread(self.run_turn, session, check, hint)
        t_turn = time.perf_counter() - t_turn
        if reply is None:
            return {"refused": refusal.get("text") or "Not possible by voice."}
        if reply.card and reply.card.get("type") == "order" and reply.card.get("event") == "booked":
            logging.getLogger("voice").error("a voice tool other than confirm_booking reached a booking")
        card = reply.card or {}
        sku = card.get("sku") or (card.get("unavailable") or {}).get("sku")
        if sku and card.get("type") in ("quote", "question"):
            self.last_sku = sku
        if name == "prepare_booking" and card.get("type") == "confirm" and card.get("action") == "book":
            # The agent's next turn is the read-back; a yes counts only after it ends uninterrupted.
            self.gate.readback_started(card.get("quote_id"), card.get("expires_at"))
        elif self.gate.state != "idle" and not self._pending_book(session):
            self.gate.clear()                     # the booking was dropped (the officer moved on)
        await send_json({"type": "reply", "asked": asked, "reply": self.payload(reply)})
        result = tool_result(reply)
        card = reply.card or {}
        if self.record and card.get("type") == "quote" and card.get("sku"):
            await self.record.product(card["sku"])           # product asked (pilot record; SKU only)
        if name == "find_product_and_quote":
            if _not_understood(reply):
                self.misses += 1
                self.asked_again += 1
                result["_noisy"] = True                 # screen hint: "I can't hear you well..."
                if self.misses >= 2:
                    # Unclear twice: say it once, show it on screen, and never guess product, pack or quantity.
                    result["say"] = HEAR_AGAIN
                    self.misses = 0
            else:
                self.misses = 0
                if card.get("type") == "question":
                    self.asked_again += 1               # the app needed one more answer (product, pack or quantity)
                t_prep = time.perf_counter()
                merged = await self._prepare_inline(session, reply, send_json)
                if merged:
                    result = merged
                # Where the time went in this tool call (server console; times only).
                logging.getLogger("uvicorn.error").info(
                    "voice tool %s: resolve+quote %d ms, booking prepare %d ms", name, t_turn * 1000,
                    (time.perf_counter() - t_prep) * 1000)
        return result

    @staticmethod
    def _bookable(card):
        """A quote the officer can book as it stands: home covers it, or the one home-first plan is complete."""
        if not card or card.get("type") != "quote":
            return False
        sp = card.get("split") or {}
        if card.get("status") == "quoted" and card.get("home"):
            return True
        return bool(sp.get("parts")) and bool(sp.get("complete"))

    async def _prepare_inline(self, session, reply, send_json):
        """One spoken step: right after a bookable quote, get the booking confirmation from the Order agent (the
        same "book" as prepare_booking) and return quote AND read-back as one "say". Nothing is booked here: the
        confirmation waits for the officer's clear yes (the gate and the request key are unchanged)."""
        if not self._bookable(reply.card):
            return None
        msg, _ = message_for("prepare_booking", {}, False)
        asked, rb = await asyncio.to_thread(self.run_turn, session, lambda sess: msg, None)
        card = (rb.card if rb else None) or {}
        if not (card.get("type") == "confirm" and card.get("action") == "book"):
            return None                                  # could not prepare: the quote's own words stand
        self.gate.readback_started(card.get("quote_id"), card.get("expires_at"))
        await send_json({"type": "reply", "asked": asked, "reply": self.payload(rb)})
        out = tool_result(rb)
        out["say"] = readback(card)
        return out

    def _stock_info(self, session):
        """"Where is it / how much": answered from stock and policy data in code (app/stock_area.py), never by the
        model. The allowed-area limits in one sentence, the state or region, the quantity; never a price."""
        area = getattr(self.svc.supervisor.resolver, "area", None)
        if not self.last_sku:
            return {"say": "Which product? Tell me the product name."}
        if area is None or not area.available(session.home_warehouse_id):
            return {"refused": "Stock by area is not available just now. Say so, and offer to quote it instead."}
        try:
            index = self.svc.repo.search_index()
        except Exception:
            return {"refused": "Stock by area is not available just now."}
        product = next((p for p in index if p["sku_code"] == self.last_sku), None)
        if not product:
            return {"say": "Which product? Tell me the product name."}
        return {"say": area.explain(session.home_warehouse_id, session.home_warehouse, product, index)}

    def _closest(self, request):
        """Up to 3 catalog names closest to the officer's words (local string similarity, no model call)."""
        from difflib import SequenceMatcher
        from text import FILLER, NUMBER_WORDS, UNIT_WORDS, normalize as norm
        words = " ".join(t for t in norm(request)
                         if t not in FILLER and t not in UNIT_WORDS and t not in NUMBER_WORDS and not t.isdigit())
        if not words:
            return []
        try:
            index = self.svc.repo.search_index()
        except Exception:
            return []
        scored = []
        for p in index:
            name = " ".join(norm(p["name"]))
            r = SequenceMatcher(None, words, name).ratio()
            if any(w in name.split() for w in words.split()):
                r += 0.2
            scored.append((r, p["name"]))
        scored.sort(reverse=True)
        seen, out = set(), []
        for r, n in scored:
            if r >= 0.35 and n not in seen:
                seen.add(n)
                out.append(n)
            if len(out) == 3:
                break
        return out

    async def _confirm(self, session, send_json):
        """Book on a clear spoken yes, enforced here. Never on the model's say-so."""
        verdict, why = self.gate.decide()
        if verdict == "wait" and self.gate.state == "answer" and not self.gate.caller_text.strip():
            # The officer's words can arrive a moment after the model's tool call: wait briefly.
            for _ in range(8):
                await asyncio.sleep(0.25)
                if self.gate.caller_text.strip():
                    verdict, why = self.gate.decide()
                    break
        if verdict == "wait":
            out = {"booked": False, "reason": why}
            if self.gate.state == "answer":
                # The officer's answer was not a clear yes or no: ask again; unclear twice -> say it once.
                self.unclear_answers += 1
                self.asked_again += 1
                if self.unclear_answers >= 2:
                    out["say"] = HEAR_AGAIN
                    out["_noisy"] = True
                    self.unclear_answers = 0
            return out
        self.unclear_answers = 0
        quote_id = self.gate.quote_id
        word = "yes" if verdict == "book" else "no"

        def check(sess):
            p = self._pending_book(sess)
            if not p or p.get("quote_id") != quote_id:
                return None                       # nothing waiting for this quote (e.g. typed meanwhile)
            return word

        asked, reply = await asyncio.to_thread(self.run_turn, session, check)
        self.gate.clear()
        if reply is None:
            return {"booked": False, "reason": "Nothing is waiting for confirmation any more. Nothing was booked."}
        await send_json({"type": "reply", "asked": "(spoken " + word + ")", "reply": self.payload(reply)})
        card = reply.card or {}
        if verdict == "book" and card.get("type") == "order" and card.get("event") in ("booked", "already_booked"):
            o = card["order"]
            if self.record:
                await self.record.order(o["order_id"])       # booked by voice in this call (pilot record)
            return {"booked": True, "already_booked": card["event"] == "already_booked",
                    "order_number": o["order_id"], "status": o["status_text"],
                    "delivered_price": str(o.get("delivered_total") or "not available"),
                    "next": "Say the order number. It now waits for the warehouse manager's approval."}
        if verdict == "book":
            return {"booked": False, "reason": (reply.text or "The booking failed.") + " Nothing was booked."}
        return {"booked": False, "reason": why}

    def heard(self, role, text):
        self.gate.heard(role, text)

    def event(self, kind):
        if kind == "interrupted":
            self.interruptions += 1
        self.gate.event(kind)

    @staticmethod
    def screen_note(text):
        return ("[App] The officer used the screen (a tap or typing). Say this to the officer, all of it, in the "
                "call language, keeping every name and number exactly: " + text)
