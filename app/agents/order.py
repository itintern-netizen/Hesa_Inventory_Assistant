"""Agent 5: Order (LangGraph). Plain code, no model.

Books what the officer picks from the last quote, but only after an explicit yes:
  "book option 2" / "book home" / "book split"  -> a summary and "reply yes to book"
  "yes"                                         -> app.usp_order_place (re-checks quote expiry,
                                                   price and stock; reserves all parts or none)
  "yes" again                                   -> the same request key again: the database returns
                                                   the same order, nothing new is booked
  "status of my order" / "order 12 status"      -> app.usp_order_list / app.usp_order_get
  "cancel my order" / "cancel order 12"         -> ask, then yes -> app.usp_order_cancel

The officer's id comes from the session. Every number and name in a reply comes from the quote
the Procurement agent returned or from the order procedures. Delivery (migration 020): the charge
per supplying warehouse comes from the quote (home 0); the order stores it and shows the final
delivered price. Older quotes and orders without it say "Delivery charge not set".
"""
import datetime as dt
import re
import time
import uuid
from decimal import Decimal
from typing import TypedDict

import pymssql
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from agents.procurement import IST, UNIT_NAMES, delivered, delivered_text, money, plural, qty_text
from agents.product_resolver import NO, ORDINALS, YES
from text import NUMBER_WORDS, normalize

BOOK_WORDS = {"book", "order", "select", "choose", "option", "take", "lo", "le", "lena", "lenge", "karo", "kardo",
              "kar", "confirm", "place", "reserve", "buy", "wala", "wali", "vala", "chahiye", "it", "this", "that",
              "do", "please", "pls", "the", "from", "go", "with", "ahead", "split", "home", "ghar", "number", "no",
              "my", "an", "a", "one", "now", "abhi"}
STATUS_WORDS = {"status", "track", "where", "kahan", "kaha", "kidhar", "update", "orders", "progress", "kya", "hua",
                "mera", "mere", "meri", "my", "is", "of", "the", "order", "check", "show", "list", "latest", "last"}
CANCEL_WORDS = {"cancel", "cancell", "radd", "band", "rok", "roko", "stop", "withdraw"}
STATUS_TEXT = {"pending_approval": "pending approval", "ready_for_delivery": "ready for delivery",
               "dispatched": "dispatched", "delivered": "delivered", "cancelled": "cancelled",
               "rejected": "rejected", "expired": "expired (not approved in time, stock released)"}
CANCELLABLE = ("pending_approval", "ready_for_delivery")


def read_message(message):
    """(intent, value): cancel / status / select, or (None, None). Code only."""
    toks = normalize(message)
    words = set(toks)
    nums = [int(t) for t in toks if t.isdigit()]
    if not toks:
        return None, None
    if words & CANCEL_WORDS:
        return "cancel", (nums[0] if len(nums) == 1 else None)
    if ("status" in words or "track" in words or words & {"where", "kahan", "kaha", "kidhar"} and "order" in words
            or toks in (["my", "orders"], ["orders"], ["mera", "order"], ["mere", "orders"], ["my", "order"])
            or ("order" in words and words & {"hua", "update", "progress"})):
        if not words - STATUS_WORDS - {str(n) for n in nums} - {"hai", "h", "ka", "ki", "ke", "number", "no", "please"}:
            return "status", (nums[0] if len(nums) == 1 else None)
    if words & {"book", "order", "option", "split", "select", "choose", "reserve", "place", "confirm", "buy"} or \
            (words & {"lo", "le", "lena", "lenge", "karo", "kardo"} and (nums or words & set(ORDINALS))):
        rest = [t for t in toks if t not in BOOK_WORDS and not t.isdigit() and t not in ORDINALS
                and t not in NUMBER_WORDS]
        if rest:
            return None, None                       # other words: probably a new product request
        picks = [ORDINALS[t] for t in toks if t in ORDINALS] + nums
        if "split" in words:
            return "select", "split"
        if words & {"home", "ghar"}:
            return "select", "home"
        if len(picks) == 1:
            return "select", picks[0]
        if not picks:
            return "select", None
    return None, None


def db_message(e):
    raw = e.args[1] if len(e.args) > 1 else b""
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
    return text.split("DB-Lib")[0].strip()


class State(TypedDict, total=False):
    message: str
    user_id: int
    quote: dict | None          # the last quote, from the Supervisor's context (Procurement result)
    intent: str
    value: object
    pending: dict | None        # waiting for yes: {"kind": "book"|"cancel", ...}
    last_key: str | None        # request key of the last booking, so a repeated yes books nothing new
    last_order_id: int | None
    reply: dict


class Order:
    name = "Order"

    def __init__(self, repo, checkpointer=None, base_url=""):
        self.repo = repo
        self.base_url = base_url
        self.graph = self._build().compile(checkpointer=checkpointer or InMemorySaver())

    # ------------------------------------------------------------------ public

    def pending(self, thread_id):
        try:
            v = self.graph.get_state({"configurable": {"thread_id": thread_id}}).values or {}
        except Exception:
            return None, None
        return v.get("pending"), v.get("last_key")

    def drop_pending(self, thread_id):
        """Drop the booking or cancel waiting for yes (the officer moved on). Returns what was dropped."""
        pending, _ = self.pending(thread_id)
        if pending:
            self.graph.update_state({"configurable": {"thread_id": thread_id}}, {"pending": None})
        return pending

    def turn(self, thread_id, message, user_id, quote):
        out = self.graph.invoke({"message": message, "user_id": user_id, "quote": quote},
                                config={"configurable": {"thread_id": thread_id}})
        return out["reply"]

    # ------------------------------------------------------------------ graph

    def _build(self):
        g = StateGraph(State)
        g.add_node("read", self._read)
        for n in ("ask_book", "book", "ask_cancel", "cancel", "status", "explain"):
            g.add_node(n, getattr(self, "_" + n))
        g.add_edge(START, "read")
        g.add_conditional_edges("read", lambda s: s["intent"],
                                ["ask_book", "book", "ask_cancel", "cancel", "status", "explain"])
        for n in ("ask_book", "book", "ask_cancel", "cancel", "status", "explain"):
            g.add_edge(n, END)
        return g

    def _read(self, s):
        toks = set(normalize(s["message"]))
        pending = s.get("pending")
        q = s.get("quote") or {}
        if pending and pending["kind"] == "book" and q.get("quote_id") != pending["quote_id"]:
            pending = None                      # a newer quote replaced the one waiting for yes
        yes, no = bool(toks & YES) and not toks & NO, bool(toks & NO) and not toks & YES
        intent, value = read_message(s["message"])
        if pending and yes and not intent:
            return {"intent": "book" if pending["kind"] == "book" else "cancel", "value": None}
        if pending and no and not intent:
            return {"intent": "explain", "value": "dropped", "pending": None}
        if not pending and s.get("pending"):
            return {"pending": None, **self._read({**s, "pending": None})}
        if not intent and yes and s.get("last_key"):
            return {"intent": "book", "value": "repeat"}
        return {"intent": {"select": "ask_book", "cancel": "ask_cancel", "status": "status"}.get(intent, "explain"),
                "value": value}

    @staticmethod
    def _reply(text, kind="order", choices=(), links=(), card=None):
        out = {"kind": kind, "text": text, "choices": list(choices), "links": list(links), "resolution": None}
        if card:
            out["card"] = card      # the same facts as the text, structured for the web app
        return out

    @staticmethod
    def _error(code, text):
        return Order._reply(text, card={"type": "error", "code": code})

    # ---- booking

    def _ask_book(self, s):
        q, pick = s.get("quote"), s.get("value")
        if not q or not q.get("quote_id"):
            return {"pending": None, "reply": self._reply(
                card={"type": "error", "code": "no_quote"}, text=
                "There is no quote to book from yet. Tell me the product and quantity first; then say "
                "\"book option 1\".")}
        if q["expires_at"] <= dt.datetime.now(dt.timezone.utc).replace(tzinfo=None):
            return {"pending": None, "reply": self._reply(
                f"The quote for {q['product']} has expired. Ask for it again to get a fresh quote, then book.",
                card={"type": "error", "code": "quote_expired", "product": q["product"]})}
        unit = UNIT_NAMES.get(q["uom_code"], q["uom_code"])
        hold = self._hold_hours()
        hold_text = (f"The stock will be held for {hold} hours for the warehouse manager's approval."
                     if hold else "The stock will be held for the warehouse manager's approval.")
        if q["status"] == "quoted":
            opts = q["options"]
            chosen = None
            if pick == "home":
                chosen = next((o for o in opts if o["is_home"]), None)
                if not chosen:
                    return {"reply": self._reply("Your home warehouse is not one of the options in this quote. "
                                                 + self._which(opts))}
            elif isinstance(pick, int):
                chosen = next((o for o in opts if o["option_no"] == pick), None)
                if not chosen:
                    return {"reply": self._reply(f"There is no option {pick}. " + self._which(opts))}
            elif pick is None and len(opts) == 1:
                chosen = opts[0]
            elif pick == "split":
                return {"reply": self._reply("This quote has no split. " + self._which(opts))}
            if not chosen:
                return {"reply": self._reply(self._which(opts), choices=[f"book option {o['option_no']}" for o in opts])}
            where = "your home warehouse " + chosen["warehouse"] if chosen["is_home"] else chosen["warehouse"]
            own = q.get("delivery_mode") == "own_rate"
            dl = chosen.get("delivery_rs") if own else None
            if own and dl is None and chosen["is_home"]:
                dl = Decimal(0)                      # delivery from the home warehouse is Rs 0 by rule
            price = (f"{delivered_text(chosen['goods_total'], dl)} to your home warehouse {q.get('home_warehouse') or ''}.".replace(" .", ".") if own
                     else f"goods total {money(chosen['goods_total'])}. Delivery charge not set.")
            text = (f"Please confirm: book {qty_text(q['qty'])} {plural(unit, q['qty'])} of {q['product']} "
                    f"(SKU {q['sku_code']}) from {where} at {money(chosen['unit_price'])} per {unit}. "
                    f"{price} {hold_text}\nReply yes to book, or no.")
            pending = {"kind": "book", "quote_id": q["quote_id"], "option_no": chosen["option_no"], "parts": None,
                       "request_key": str(uuid.uuid4())}
            card = {"type": "confirm", "action": "book", "quote_id": q["quote_id"], "order_type": "single",
                    "product": q["product"], "sku": q["sku_code"], "uom_code": q["uom_code"],
                    "pcs_per_unit": q["pcs_per_unit"], "qty": q["qty"], "goods_total": chosen["goods_total"],
                    "delivery_rs": dl, "delivered_total": delivered(chosen["goods_total"], dl) if own else None,
                    "deliver_to": q.get("home_warehouse"),
                    "hold_hours": hold, "expires_at": q["expires_at"],
                    "parts": [{"warehouse": chosen["warehouse"], "is_home": chosen["is_home"], "qty": q["qty"],
                               "unit_price": chosen["unit_price"], "goods_total": chosen["goods_total"],
                               "delivery_rs": dl}]}
            return {"pending": pending, "reply": self._reply(text, choices=["Yes", "No"], card=card)}
        parts = q.get("split_parts") or []
        covered = sum(Decimal(p["qty"]) for p in parts)
        if q["status"] in ("split_plan", "no_single_warehouse", "outside_policy") and parts \
                and covered == Decimal(q["qty"]):
            # split_plan: the one home-first plan of this quote; whatever the officer picked ("book", "home",
            # "split", "option 1") books that plan.
            if q["status"] != "split_plan" and (isinstance(pick, int) or pick == "home"):
                return {"reply": self._reply("No single warehouse has the full quantity, so only the split can be "
                                             "booked. Say \"book split\".", choices=["book split"])}
            own = q.get("delivery_mode") == "own_rate"
            if own:                                  # home part: Rs 0 by rule
                parts = [dict(p, delivery_rs=Decimal(0)) if p["is_home"] and p.get("delivery_rs") is None else p for p in parts]
            lines = [f"{p['part_no']}. {p['warehouse']}: {qty_text(p['qty'])} {plural(unit, p['qty'])} at "
                     f"{money(p['unit_price'])} per {unit}, "
                     + (delivered_text(p["goods_total"], p.get("delivery_rs")) if own else f"goods {money(p['goods_total'])}")
                     for p in parts]
            total = sum(Decimal(p["goods_total"]) for p in parts)
            dsum = None
            if own and all(p.get("delivery_rs") is not None for p in parts):
                dsum = sum(Decimal(p["delivery_rs"]) for p in parts)
            price = (f"All parts: {delivered_text(total, dsum)} to your home warehouse {q.get('home_warehouse') or ''}.".replace(" .", ".") if own
                     else f"Combined goods total {money(total)}. Delivery charge not set.")
            text = (f"Please confirm: book {qty_text(q['qty'])} {plural(unit, q['qty'])} of {q['product']} "
                    f"(SKU {q['sku_code']})" + (" as a split order (all parts or none)" if len(parts) > 1 else "")
                    + ":\n" + "\n".join(lines)
                    + f"\n{price} {hold_text}"
                    + (" Every supplying warehouse's manager must approve; if one rejects, the whole order is "
                       "cancelled." if len(parts) > 1 else "")
                    + "\nReply yes to book, or no.")
            pending = {"kind": "book", "quote_id": q["quote_id"], "option_no": None,
                       "parts": [{"warehouse_id": p["warehouse_id"], "qty": float(p["qty"]),
                                  "unit_price": float(p["unit_price"])} for p in parts],
                       "request_key": str(uuid.uuid4())}
            card = {"type": "confirm", "action": "book", "quote_id": q["quote_id"],
                    "order_type": "split" if len(parts) > 1 else "single",
                    "product": q["product"], "sku": q["sku_code"], "uom_code": q["uom_code"],
                    "pcs_per_unit": q["pcs_per_unit"], "qty": q["qty"], "goods_total": total,
                    "delivery_rs": dsum, "delivered_total": delivered(total, dsum) if own else None,
                    "deliver_to": q.get("home_warehouse"),
                    "hold_hours": hold, "expires_at": q["expires_at"],
                    "parts": [{"warehouse": p["warehouse"], "is_home": p["is_home"], "qty": p["qty"],
                               "unit_price": p["unit_price"], "goods_total": p["goods_total"],
                               "delivery_rs": p.get("delivery_rs") if own else None} for p in parts]}
            return {"pending": pending, "reply": self._reply(text, choices=["Yes", "No"], card=card)}
        return {"pending": None, "reply": self._reply("There is nothing in the last quote that can be booked "
                                                      "in full. Ask for another product or quantity.")}

    @staticmethod
    def _which(opts):
        nums = [str(o["option_no"]) for o in opts]
        listed = nums[0] if len(nums) == 1 else ", ".join(nums[:-1]) + " or " + nums[-1]
        return f"Which option do you want to book? Say \"book option {nums[0]}\" (options {listed})."

    def _hold_hours(self):
        try:
            return {r["rule_key"]: r["rule_value"] for r in self.repo.policy()}.get("order_hold_hours")
        except Exception:
            return None

    def _book(self, s):
        import json
        pending = s.get("pending")
        if s.get("value") == "repeat" or not pending:
            key = s.get("last_key")
            if not key:
                return {"reply": self._error("nothing_pending", "There is nothing waiting for your yes.")}
            try:
                r = self.repo.order_place(s["user_id"], key, (s.get("quote") or {}).get("quote_id") or 0)
            except pymssql.Error as e:
                return {"reply": self._error("db", db_message(e) or "Nothing new was booked.")}
            return {"reply": self._booked_text(r["order_id"], s["user_id"], again=True)}
        try:
            r = self.repo.order_place(s["user_id"], pending["request_key"], pending["quote_id"], pending["option_no"],
                                      json.dumps(pending["parts"]) if pending["parts"] else None)
        except pymssql.Error as e:
            code = e.args[0] if e.args else None
            msg = {50711: "The quote has expired, so nothing was booked. Ask for the product again for a fresh "
                          "quote.",
                   50712: "That quote has already been booked. Nothing new was booked.",
                   50713: "Prices or the allowed area changed since the quote, so nothing was booked. Ask again for "
                          "a fresh quote."}.get(code) or db_message(e) or "Sorry, the booking failed. Nothing was booked."
            name = {50711: "quote_expired", 50712: "already_booked", 50713: "quote_changed",
                    50714: "not_enough_stock"}.get(code, "booking_failed")
            return {"pending": None, "reply": self._error(name, msg)}
        return {"pending": None, "last_key": pending["request_key"], "last_order_id": r["order_id"],
                "reply": self._booked_text(r["order_id"], s["user_id"], again=bool(r["already_booked"]))}

    def _booked_text(self, order_id, user_id, again=False):
        h, parts = self.repo.order_get(order_id, user_id)
        unit = UNIT_NAMES.get(h["uom_code"], h["uom_code"])
        approvers = ", ".join(f"{p['incharge_name'] or 'manager'} ({p['warehouse']})" for p in parts)
        head = (f"Order #{order_id} is already booked (proforma {h['invoice_no']}); nothing new was booked."
                if again else f"Booked order #{order_id} (proforma {h['invoice_no']}).")
        price = (f"{delivered_text(h['goods_total'], h['delivery_total'])} to {h['home_warehouse']}."
                 if h.get("delivery_total") is not None
                 else f"goods total {money(h['goods_total'])}. Delivery charge not set.")
        text = (f"{head} {qty_text(h['qty'])} {plural(unit, h['qty'])} of {h['product']}, {price}"
                f"\nStatus: {STATUS_TEXT[h['status']]}.")
        if h["status"] == "pending_approval":
            text += (f" Waiting for approval from {approvers}. Stock is held until "
                     f"{(h['hold_until'] + IST):%d %b %H:%M} IST; without approval by then it is released.")
        return self._reply(text, links=[{"text": f"Proforma invoice {h['invoice_no']}",
                                         "href": f"{self.base_url}/invoice/{order_id}"}],
                           card={"type": "order", "event": "already_booked" if again else "booked",
                                 "order": self.order_card(h, parts)})

    @staticmethod
    def order_card(h, parts):
        """One order, structured: the officer's view. Fields are listed one by one (no floor price)."""
        return {"order_id": h["order_id"], "invoice_no": h["invoice_no"], "status": h["status"],
                "status_text": STATUS_TEXT[h["status"]], "order_type": h["order_type"], "product": h["product"],
                "sku": h["sku_code"], "uom_code": h["uom_code"], "pcs_per_unit": h["pcs_per_unit"], "qty": h["qty"],
                "goods_total": h["goods_total"], "delivery_total": h.get("delivery_total"),
                "delivered_total": delivered(h["goods_total"], h.get("delivery_total")),
                "created_at": h["created_at"], "hold_until": h["hold_until"],
                "closed_reason": h["closed_reason"], "home_warehouse": h["home_warehouse"],
                "can_cancel": h["status"] in CANCELLABLE and not any(
                    p["part_status"] in ("dispatched", "delivered") for p in parts),
                "invoice_href": f"/invoice/{h['order_id']}",
                "parts": [{"part_no": p["part_no"], "warehouse": p["warehouse"], "district": p["district"],
                           "state": p["state"], "qty": p["qty"], "unit_price": p["unit_price"],
                           "line_total": p["line_total"], "delivery_rs": p.get("delivery_rs"),
                           "decision": p["decision"], "part_status": p["part_status"],
                           "approver": p["incharge_name"], "reason": p["reason"]} for p in parts]}

    # ---- cancel

    def _ask_cancel(self, s):
        orders = self.repo.order_list(s["user_id"])
        n = s.get("value")
        target = (next((o for o in orders if o["order_id"] == n), None) if n
                  else next((o for o in orders if o["status"] in CANCELLABLE), None))
        if n and not target:
            h, _ = self.repo.order_get(n, s["user_id"])
            target = h if h else None
        if not target:
            return {"pending": None, "reply": self._error("order_not_found" if n else "nothing_to_cancel",
                f"I can't find order #{n} for you." if n else "You have no order that can be cancelled.")}
        if target["status"] not in CANCELLABLE:
            return {"pending": None, "reply": self._error("cannot_cancel",
                f"Order #{target['order_id']} can't be cancelled: it is {STATUS_TEXT[target['status']]}.")}
        unit = UNIT_NAMES.get(target["uom_code"], target["uom_code"])
        return {"pending": {"kind": "cancel", "order_id": target["order_id"]}, "reply": self._reply(
            f"Cancel order #{target['order_id']} ({qty_text(target['qty'])} {plural(unit, target['qty'])} of "
            f"{target['product']}, {STATUS_TEXT[target['status']]})? The held stock will be released. "
            "Reply yes to cancel, or no.", choices=["Yes", "No"],
            card={"type": "confirm", "action": "cancel", "order_id": target["order_id"], "product": target["product"],
                  "uom_code": target["uom_code"], "qty": target["qty"], "status": target["status"],
                  "status_text": STATUS_TEXT[target["status"]]})}

    def _cancel(self, s):
        pending = s.get("pending") or {}
        try:
            self.repo.order_cancel(s["user_id"], pending["order_id"])
        except pymssql.Error as e:
            return {"pending": None, "reply": self._error("cancel_failed",
                                                          db_message(e) or "Sorry, the order could not be cancelled.")}
        return {"pending": None, "reply": self._reply(
            f"Order #{pending['order_id']} is cancelled and its stock released.",
            card={"type": "cancelled", "order_id": pending["order_id"]})}

    # ---- status

    def _status(self, s):
        n = s.get("value")
        if n:
            h, parts = self.repo.order_get(n, s["user_id"])
            if not h:
                return {"reply": self._error("order_not_found", f"I can't find order #{n} for you.")}
            unit = UNIT_NAMES.get(h["uom_code"], h["uom_code"])
            lines = [f"Order #{n} ({h['invoice_no']}): {qty_text(h['qty'])} {plural(unit, h['qty'])} of {h['product']}, "
                     + (f"{delivered_text(h['goods_total'], h['delivery_total'])}." if h.get("delivery_total") is not None
                        else f"goods total {money(h['goods_total'])}.")
                     + f" Status: {STATUS_TEXT[h['status']]}."]
            if h["closed_reason"]:
                lines.append(h["closed_reason"])
            for p in parts:
                state = {"pending": "waiting for approval", "approved": "approved", "rejected": "rejected"}.get(
                    p["decision"], p["decision"])
                if p["part_status"] in ("dispatched", "delivered", "released"):
                    state = p["part_status"]
                lines.append(f"- {p['warehouse']}: {qty_text(p['qty'])} {plural(unit, p['qty'])}, {state}.")
            if h["status"] == "pending_approval":
                lines.append(f"Stock held until {(h['hold_until'] + IST):%d %b %H:%M} IST.")
            return {"reply": self._reply("\n".join(lines), links=[{"text": f"Proforma invoice {h['invoice_no']}",
                                                                    "href": f"{self.base_url}/invoice/{n}"}],
                                         card={"type": "order", "event": "status", "order": self.order_card(h, parts)})}
        orders = self.repo.order_list(s["user_id"])
        if not orders:
            return {"reply": self._reply("You have no orders yet.")}
        lines = ["Your latest orders:"]
        for o in orders:
            unit = UNIT_NAMES.get(o["uom_code"], o["uom_code"])
            lines.append(f"#{o['order_id']} ({o['invoice_no']}): {qty_text(o['qty'])} {plural(unit, o['qty'])} of "
                         f"{o['product']}, "
                         + (f"{money(delivered(o['goods_total'], o['delivery_total']))} delivered"
                            if o.get("delivery_total") is not None else money(o["goods_total"]))
                         + f", {STATUS_TEXT[o['status']]}.")
        lines.append("Say \"order 12 status\" for one order's details.")
        return {"reply": self._reply("\n".join(lines), card={"type": "orders_link"})}

    # ---- anything else about orders

    def _explain(self, s):
        if s.get("value") == "dropped":
            return {"reply": self._reply("Okay, nothing was booked or cancelled.", card={"type": "dropped"})}
        return {"reply": self._reply(
            "To book, first ask for a product and quantity, then say \"book option 1\" (or \"book split\"), and "
            "reply yes. You can also say \"my orders\" or \"cancel order 12\".")}
