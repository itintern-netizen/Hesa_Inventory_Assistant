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

import cards
from agents.order import read_message
from agents.product_resolver import NO, YES
from agents.supervisor import _is_order_request
from text import normalize
from voice_confirm import BookingGate

LANGUAGES = {
    "en": "English", "hi": "Hindi", "te": "Telugu", "gu": "Gujarati",
}
LANGUAGE_CODES = {"en": "en-IN", "hi": "hi-IN", "te": "te-IN", "gu": "gu-IN"}

LANGUAGE_AUTO = """Language: reply fully in the language the officer speaks: English, Hindi, Telugu or Gujarati.
Decide from the officer's own words (Hinglish counts as Hindi). If the officer switches language, switch with them
from your next reply. Every reply is in ONE language only: never mix two languages in a reply, and never say the
same thing twice in two languages."""

LANGUAGE_FIXED = """Language: this whole call is in {name}. Speak only {name}, from the first word to the last, including
the order read-back, questions, numbers and amounts, even if the officer uses another language. Never mix in another
language and never repeat anything in a second language."""

SYSTEM_INSTRUCTION = """You are the voice assistant of Hesaathi field officers, on a live phone-style call.
The officer is usually outdoors, with traffic, wind and people around. Speak in short, plain sentences.

{language}
Tool results and "[App]" notes are written in English: say their content in the call language. Product names,
SKUs and warehouse names stay exactly as the tool gives them (do not translate or change them). Say numbers and
rupee amounts exactly as given.

What you can do, only through your tools:
- find_product_and_quote: find a product and get its quote (stock, price, nearby warehouses). Also use it to
  answer the app's product questions: a choice number, a pack, a quantity, or yes/no to "is this the product?".
- prepare_booking: get the booking confirmation for the officer's chosen option (product, pack, quantity,
  warehouse(s) and final delivered price) to read back.
- confirm_booking: call it as soon as the officer answers the read-back (whatever they said). The app checks the
  officer's own words and books only on a clear yes; it tells you the order number or why nothing was booked.
- order_status: the officer's orders, or one order by number.

Speak everything (very important): most tool results have "say": the exact words for the officer. Say ALL of it,
in the call language, in the same order, keeping every product name, warehouse name and number exactly as written,
and end with its question. Never shorten it to a summary, never only say "not enough stock" or "short by", and
never say "check the screen" instead of saying the options. If there is no "say", speak the "reply" or the facts.
Do not add numbers that are not in the tool result.

Order of a quote: first the officer's HOME warehouse (facts.home_warehouse): whether it has the full quantity
and its delivered price, or how many it has (facts.home_has). Then the other warehouses in the order given
(cheapest delivered first), then the split order if there is one. The app has already applied the procurement
and policy rules; say what it gives, in that order.
Prices: say ONE final price per warehouse, the delivered price, as "Delivered to your location it will be
Rs X" (in the call language). Never speak a breakdown: no goods price, delivery charge or per-unit price. The
breakdown is on the officer's screen.

Strict rules:
- Never guess. If a product name, pack size, quantity or option number is unclear, or the line is noisy,
  ask the officer to repeat it. Repeat numbers back when you are not sure ("Did you say fifteen or fifty?").
- Pass the officer's words for the product and quantity to the tool as said (in English or Hinglish
  letters), WITH the unit word they used: "10 pieces" stays "10 pieces", "10 boxes" stays "10 boxes". Never turn
  pieces into boxes or boxes into pieces. Never invent or change a product, pack or quantity.
- Not enough stock anywhere: say where the stock is (from "say"), and offer a new quote for the available quantity.
  If the officer agrees, call find_product_and_quote with that quantity and unit (e.g. "8 boxes"). Never book it
  without the usual read-back and a clear yes.
- Every product, stock figure, price, total, warehouse and order status must come from a tool result. Never state
  a number that is not in a tool result. Never estimate or discount. If a value is missing, null or "not available"
  in the tool result, say it is not available (in the call language).
- Booking: when the officer wants to book, call prepare_booking. Then read back, in full and in one turn, the
  product, pack, quantity, warehouse(s) and the final delivered price, and ask "Shall I book it, yes or no?".
  Stop and wait. When the officer answers, call confirm_booking. If the officer interrupts the read-back,
  call prepare_booking again and read it all back again before asking. "No", "stop", "wait" or an unclear
  answer means no booking. Never say an order is booked unless confirm_booking returns an order number; then
  say the order number. Booked orders go to the warehouse manager for approval, then dispatch and delivery.
- You cannot cancel orders. To cancel, the officer uses the Orders screen.
- If a tool says something could not be done, tell the officer simply and suggest typing instead.
- Only stock, prices and orders of our products. Politely decline anything else.
- Messages that start with "[App]" are facts from the app (for example the officer tapped a button). They are
  not the officer speaking."""


def system_instruction(language="auto"):
    """The call's instruction for a language code from LANGUAGES, or "auto"."""
    name = LANGUAGES.get(language)
    lang = LANGUAGE_FIXED.format(name=name) if name else LANGUAGE_AUTO
    return SYSTEM_INSTRUCTION.format(language=lang)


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
     "description": ("Get the booking confirmation for one option of the latest quote (or the split), to read back "
                     "to the officer. Does not book."),
     "parameters": {"type": "object", "properties": {
         "option_number": {"type": "integer", "description": "The quote option number the officer chose."},
         "split": {"type": "boolean", "description": "True when the officer chose the split order."},
         "home": {"type": "boolean", "description": "True when the officer chose the home warehouse."}}}},
    {"name": "confirm_booking",
     "description": ("Call when the officer has answered the read-back. The app books only if the officer's own "
                     "words were a clear yes after the full read-back; otherwise it books nothing and says why."),
     "parameters": {"type": "object", "properties": {}}},
    {"name": "order_status",
     "description": "The officer's recent orders and their status, or one order by its number.",
     "parameters": {"type": "object", "properties": {
         "order_id": {"type": "integer", "description": "The order number, if the officer said one."}}}},
]

CONFIRM_BY_TAP = ("A booking is waiting for the officer's answer. Use confirm_booking for the officer's yes or no; "
                  "it checks the officer's own words.")


def message_for(name, args, waiting):
    """Tool call -> (chat message for ChatService.handle, or None and a refusal text).
    waiting: a booking or cancel is waiting for a yes in this chat."""
    if name == "find_product_and_quote":
        text = " ".join(str(args.get("request") or "").split())[:300]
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
        return None, "Which option number? Ask the officer."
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
        if ask == "product":
            listed = " ".join(f"{i['n']}. {i['product']}." for i in items[:MAX_SPOKEN])
            return f"I found {len(items)} matching products. {listed}{_more(items)} Which one is it? Say the number."
        if ask == "pack":
            note = (card.get("note") + " ") if card.get("note") else ""
            listed = " ".join(f"{i['n']}. {i['pack']}: {_n(i['home_qty'])} at your home warehouse, "
                              f"{_n(i['total_qty'])} across all warehouses." for i in items[:MAX_SPOKEN])
            head = (f"{card['product']} comes in {len(items)} packs." if len(items) > 1
                    else f"{card['product']} comes in one pack.")
            return f"{note}{head} {listed}{_more(items)} Which pack? Say the number, then how many."
        if ask == "confirm":
            return f"Is it {card['product']}? Yes or no?"
        if ask == "qty":
            unit = card.get("unit") or "unit"
            return f"{card['product']}, {card.get('pack') or ''}. How many {unit}s do you need?".replace(", .", ".")
        return None
    if t == "confirm" and card.get("action") == "book":
        unit, units = cards.unit_names(card["uom_code"], card["qty"])
        from agents.procurement import pack_text
        from cards import total_pieces
        pieces = total_pieces(card["uom_code"], card["pcs_per_unit"], card["qty"])
        parts = card.get("parts") or []
        def from_(p):
            return f"{_n(p['qty'])} from {p['warehouse']}" + (" (your home warehouse)" if p.get("is_home") else "")
        src = (f"from {parts[0]['warehouse']}" + (" (your home warehouse)" if parts[0].get("is_home") else "")
               if len(parts) == 1 else "split: " + ", ".join(from_(p) for p in parts))
        return (f"Booking: {card['product']}, {pack_text(card['uom_code'], card['pcs_per_unit'])}, "
                f"{_n(card['qty'])} {units}" + (f", that is {_n(pieces)} pieces in all" if pieces is not None else "")
                + f", {src}. {_final(card.get('delivered_total')).capitalize()}. Shall I book it, yes or no?")
    return None


def _quote_speech(c):
    status = c.get("status")
    home_name = c.get("home_warehouse") or "your home warehouse"
    home, nearby, ref = c.get("home"), c.get("nearby") or [], c.get("home_ref")
    out = [f"{_what(c)}."]
    if home:
        out.append(f"Your home warehouse {home_name} has the full quantity; {_final(home.get('delivered_total'))}.")
    elif ref and ref.get("qty") is not None:
        out.append(f"Your home warehouse {home_name} has only {_n(ref['qty'])} {c['units']}.")
    else:
        out.append(f"Your home warehouse {home_name} has none of this in sellable stock.")
    if status == "quoted":
        if nearby:
            out.append("Other warehouses with the full quantity:" if home else "Warehouses with the full quantity:")
            for o in nearby[:MAX_SPOKEN]:
                out.append(f"Option {o['option_no']}, {o['warehouse']}"
                           + (f", {_km(o['distance_km'])}" if o.get("distance_km") is not None else "")
                           + f": {_final(o.get('delivered_total'))}.")
            if _more(nearby):
                out.append(_more(nearby).strip())
        nums = ([home["option_no"]] if home else []) + [o["option_no"] for o in nearby]
        out.append("Which option do you want to book?" if len(nums) > 1 else
                   f"Shall I prepare option {nums[0]} for booking?" if nums else "")
        return " ".join(x for x in out if x)
    sp = c.get("split")
    if status == "unavailable":
        out.append(f"Not enough stock: all warehouses together have {_n(c.get('total_sellable_qty') or 0)} {c['units']}, "
                   f"short by {_n(c.get('short_qty') or 0)}.")
    elif status == "no_single_warehouse":
        out.append("No single warehouse in your allowed area has the full quantity.")
    elif status == "outside_policy":
        out.append("Only warehouses outside your allowed area have the full quantity.")
    elif status == "needs_manual_price":
        out.append("A warehouse holds it, but it needs manual pricing, so there is no price now.")
        return " ".join(out)
    if sp and sp.get("parts"):
        parts = sp["parts"]
        out.append("Where the stock is in your allowed area:")
        for p in parts[:MAX_SPOKEN]:
            out.append(f"{p['warehouse']}" + (" (home)" if p.get("is_home") else
                                               f", {_km(p['distance_km'])}" if p.get("distance_km") is not None else "")
                       + f", {_n(p['qty'])} {c['units']}; {_final(p.get('delivered_total'))}.")
        if _more(parts):
            out.append(_more(parts).strip())
        covered = sp.get("covered_qty")
        if sp.get("complete"):
            out.append(f"Together they cover all {_n(c['qty'])}. For the split, {_final(sp.get('delivered_total'))}. "
                       "Shall I prepare the split for booking?")
        elif status == "unavailable":
            out.append(f"Together {_n(covered)} {c['units']} are available. Shall I get a new quote for those "
                       f"{_n(covered)}? Nothing is booked without your yes.")
        else:
            out.append(f"Together they cover only {_n(covered)} of {_n(c['qty'])}.")
    else:
        out.append("No warehouse in your allowed area has priced stock of this.")
    return " ".join(out)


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
                    "parts": [{"warehouse": p["warehouse"], "qty": p["qty"], "distance_km": p.get("distance_km"),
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
        refusal = {}

        def check(sess):
            msg, why = message_for(name, args, self._waiting_for_yes(sess))
            refusal["text"] = why
            return msg

        asked, reply = await asyncio.to_thread(self.run_turn, session, check)
        if reply is None:
            return {"refused": refusal.get("text") or "Not possible by voice."}
        if reply.card and reply.card.get("type") == "order" and reply.card.get("event") == "booked":
            logging.getLogger("voice").error("a voice tool other than confirm_booking reached a booking")
        card = reply.card or {}
        if name == "prepare_booking" and card.get("type") == "confirm" and card.get("action") == "book":
            # The agent's next turn is the read-back; a yes counts only after it ends uninterrupted.
            self.gate.readback_started(card.get("quote_id"), card.get("expires_at"))
        elif self.gate.state != "idle" and not self._pending_book(session):
            self.gate.clear()                     # the booking was dropped (the officer moved on)
        await send_json({"type": "reply", "asked": asked, "reply": self.payload(reply)})
        return tool_result(reply)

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
            return {"booked": False, "reason": why}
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
        self.gate.event(kind)

    @staticmethod
    def screen_note(text):
        return ("[App] The officer used the screen (a tap or typing). Say this to the officer, all of it, in the "
                "call language, keeping every name and number exactly: " + text)
