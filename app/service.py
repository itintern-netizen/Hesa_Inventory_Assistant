"""Chat flow: sign-in, then every message goes to the Supervisor agent
(app/agents/supervisor.py), which routes between the Product Resolver, Procurement and Policy.

Every number, product name and warehouse name in a reply comes from the app procedures.
Delivery (migration 020): own rate per supplying warehouse, home 0; final delivered price shown.
"""
import datetime as dt
import secrets
import time
from dataclasses import dataclass, field

from config import ROOT  # noqa: F401
from common import normalize_phone, verify_pin
import pymssql

from agents.order import STATUS_TEXT, db_message
from agents.procurement import (IST, UNIT_NAMES, delivered, format_quote, money, pack_text, plural,  # noqa: F401
                                qty_text)


@dataclass
class Session:
    user_id: int
    name: str
    home_warehouse: str
    home_state: str | None = None
    home_warehouse_id: int | None = None
    thread_id: str = field(default_factory=lambda: secrets.token_hex(16))   # the agent's memory for this chat
    last_seen: float = field(default_factory=time.time)


@dataclass
class Reply:
    text: str
    choices: list = field(default_factory=list)
    resolved: dict | None = None        # what the Product Resolver confirmed, shown on screen
    runs: list = field(default_factory=list)   # which agents ran this turn and how long each took
    kind: str = ""
    links: list = field(default_factory=list)   # e.g. the proforma invoice of a booked order
    card: dict | None = None            # structured facts for the web app (app/cards.py)
    notice: dict | None = None          # {"code", "text"}: e.g. a booking waiting for yes was dropped


class ChatService:
    """Sign-in, then each message goes to the Supervisor. The officer's id and home state are
    taken from the session only."""

    def __init__(self, repo, supervisor):
        self.repo = repo
        self.supervisor = supervisor

    # ---------------------------------------------------------------- sign-in

    def sign_in(self, phone_text, pin):
        """Field officer sign-in. Return (Session or None, message)."""
        return self._sign_in(phone_text, pin, "field_officer")

    def sign_in_manager(self, phone_text, pin):
        """Warehouse manager sign-in for the approval page. TEST manager logins are allowed (they
        are labelled TEST). The session's user is the in-charge of its warehouse."""
        return self._sign_in(phone_text, pin, "warehouse_manager")

    def sign_in_head_office(self, phone_text, pin):
        """Head office sign-in (web app /head-office). Logins are made with db/set_head_office_pin.py."""
        return self._sign_in(phone_text, pin, "head_office")

    def _sign_in(self, phone_text, pin, role):
        phone = normalize_phone(phone_text)
        if not phone or not (isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 8):
            return None, "Phone number or PIN not recognised."
        officer = self.repo.resolve_officer(phone)
        if not officer:
            return None, "Phone number or PIN not recognised."
        if officer["role"] != role:
            return None, {"field_officer": "This sign-in is for field officers. Managers use the approval page at /manager.",
                          "warehouse_manager": "This sign-in is for warehouse managers.",
                          "head_office": "This sign-in is for head office."}[role]
        if officer["is_test"] and role == "field_officer":
            return None, "TEST officers cannot use this app."
        if officer["pin_hash"] is None:
            return None, ("No PIN is set for this phone yet. Set one with db/set_officer_pin.py." if role == "field_officer"
                          else "No PIN is set for this manager yet. Set one with db/set_manager_pin.py.")
        locked = officer["pin_locked_until"]
        if locked and locked > dt.datetime.now(dt.timezone.utc).replace(tzinfo=None):
            return None, f"Too many wrong PINs. Try again after {(locked + IST):%H:%M} IST."
        ok = verify_pin(pin, officer["pin_hash"], officer["pin_salt"], officer["pin_iterations"])
        allowed = self.repo.record_pin_attempt(officer["user_id"], ok)
        if not (ok and allowed):
            return None, "Phone number or PIN not recognised."
        s = Session(user_id=officer["user_id"], name=officer["name"],
                    home_warehouse=officer["home_warehouse"], home_state=officer["state"],
                    home_warehouse_id=officer["home_warehouse_id"])
        return s, f"Signed in as {officer['name']}. Home warehouse: {officer['home_warehouse']}."

    # ---------------------------------------------------------------- chat

    def handle(self, s, message):
        s.last_seen = time.time()
        out = self.supervisor.turn(s.thread_id, message, s.user_id, s.home_state, s.home_warehouse_id)
        return Reply(out["text"], choices=out.get("choices") or [], resolved=out.get("resolution"),
                     runs=out.get("runs", []), kind=out.get("kind", ""), links=out.get("links") or [],
                     card=out.get("card"), notice=out.get("notice"))

    # ---------------------------------------------------------------- officer orders (web app)

    def officer_orders(self, user_id):
        out = []
        for r in self.repo.order_history(user_id):
            unit = UNIT_NAMES.get(r["uom_code"], r["uom_code"])
            out.append({"order_id": r["order_id"], "invoice_no": r["invoice_no"], "status": r["status"],
                        "status_text": STATUS_TEXT[r["status"]], "order_type": r["order_type"],
                        "product": r["product"], "sku": r["sku_code"], "pack": pack_text(r["uom_code"], r["pcs_per_unit"]),
                        "qty": r["qty"], "unit": unit, "units": plural(unit, r["qty"]), "goods_total": r["goods_total"],
                        "warehouses": r["warehouses"], "parts": r["parts"], "created_at": r["created_at"],
                        "updated_at": r["updated_at"], "hold_until": r["hold_until"],
                        "closed_reason": r["closed_reason"], "can_cancel": bool(r["can_cancel"]),
                        "invoice_href": f"/invoice/{r['order_id']}",
                        "delivery_total": r.get("delivery_total"),
                        "delivered_total": delivered(r["goods_total"], r.get("delivery_total")),
                        "delivery_charge_status": "set" if r.get("delivery_total") is not None else "not set"})
        return out

    def officer_order(self, user_id, order_id):
        from agents.order import Order
        # usp_order_get also serves managers of supplying warehouses; here only the officer's own orders.
        if not any(o["order_id"] == order_id for o in self.repo.order_history(user_id, 200)):
            return None
        h, parts = self.repo.order_get(order_id, user_id)
        if not h:
            return None
        return Order.order_card(h, parts)

    def officer_cancel(self, user_id, order_id):
        """The same procedure as "cancel order N" in chat; it decides what may be cancelled."""
        try:
            self.repo.order_cancel(user_id, order_id)
        except pymssql.Error as e:
            return False, db_message(e) or "Sorry, the order could not be cancelled."
        return True, f"Order #{order_id} is cancelled and its stock released."

    # ---------------------------------------------------------------- manager page

    def manager_orders(self, manager_id):
        """Orders that need this manager's warehouse, grouped by order. Values from the procedure."""
        out = []
        for r in self.repo.manager_orders(manager_id):
            unit = UNIT_NAMES.get(r["uom_code"], r["uom_code"])
            out.append({
                "order_id": r["order_id"], "invoice_no": r["invoice_no"], "status": r["status"],
                "status_text": STATUS_TEXT[r["status"]], "officer": r["officer"], "deliver_to": r["home_warehouse"],
                "product": f"{r['product']} (SKU {r['sku_code']}), {pack_text(r['uom_code'], r['pcs_per_unit'])}",
                "warehouse": r["warehouse"], "qty": f"{qty_text(r['qty'])} {plural(unit, r['qty'])}",
                "price": f"{money(r['unit_price'])} per {unit}", "amount": money(r["line_total"]),
                # This warehouse's delivery charge to the officer's home warehouse ("not set" on older orders).
                "delivery": money(r["delivery_rs"]) if r.get("delivery_rs") is not None else "not set",
                "decision": r["decision"], "part_status": r["part_status"], "parts": r["parts"],
                "split": r["order_type"] == "split", "closed_reason": r["closed_reason"],
                "created": f"{(r['created_at'] + IST):%d %b %H:%M} IST",
                "hold_until": f"{(r['hold_until'] + IST):%d %b %H:%M} IST" if r["hold_until"] else None,
                "can_decide": r["status"] == "pending_approval" and r["decision"] == "pending",
                "can_dispatch": r["status"] == "ready_for_delivery" and r["part_status"] == "reserved",
                "can_deliver": r["part_status"] == "dispatched",
            })
        return out

    def _manager_call(self, fn, *args):
        try:
            r = fn(*args)
        except pymssql.Error as e:
            return False, db_message(e) or "That could not be done."
        return True, f"Order #{r['order_id']} is now {STATUS_TEXT[r['status']]}."

    def decide(self, manager_id, order_id, decision, reason=None):
        return self._manager_call(self.repo.order_decide, manager_id, order_id, decision, (reason or "").strip() or None)

    def dispatch(self, manager_id, order_id):
        return self._manager_call(self.repo.order_dispatch, manager_id, order_id)

    def deliver(self, manager_id, order_id):
        return self._manager_call(self.repo.order_deliver, manager_id, order_id)

    # ---------------------------------------------------------------- head office (web app /head-office)
    # Read only. Numbers come from the planning agents (plain code, migration 017 procedures) and the
    # order procedures; no model is involved. No floor price is read or sent.

    HO_STATES = ("GJ", "MP")

    def head_office_warehouses(self):
        _, warehouses, _ = self.repo.planning_inputs()
        return sorted(({"warehouse_id": w["warehouse_id"], "name": w["name"], "state": w["state"],
                        "state_code": w["state_code"]} for w in warehouses if w["state_code"] in self.HO_STATES),
                      key=lambda w: (w["state_code"], w["name"]))

    def head_office_orders(self, user_id, warehouse_id=None):
        out = []
        for r in self.repo.head_office_orders(user_id, warehouse_id):
            unit = UNIT_NAMES.get(r["uom_code"], r["uom_code"])
            out.append({"order_id": r["order_id"], "invoice_no": r["invoice_no"], "status": r["status"],
                        "status_text": STATUS_TEXT[r["status"]], "order_type": r["order_type"],
                        "officer": r["officer"], "deliver_to": r["deliver_to"],
                        "product": r["product"], "sku": r["sku_code"], "pack": pack_text(r["uom_code"], r["pcs_per_unit"]),
                        "qty": f"{qty_text(r['qty'])} {plural(unit, r['qty'])}", "goods_total": money(r["goods_total"]),
                        "delivery": money(r["delivery_total"]) if r.get("delivery_total") is not None else "not set",
                        "delivered_total": (money(delivered(r["goods_total"], r["delivery_total"]))
                                            if r.get("delivery_total") is not None else None),
                        "warehouses": r["warehouses"], "parts": r["parts"], "approvals_waiting": r["approvals_waiting"],
                        "created": f"{(r['created_at'] + IST):%d %b %Y %H:%M} IST", "closed_reason": r["closed_reason"]})
        return out

    def head_office_overview(self, user_id, warehouse_id=None):
        """Summary, shortages and old stock for GJ and MP, or one of their warehouses.
        Returns None when warehouse_id is not a GJ or MP warehouse."""
        from agents.planning import Planning
        whs = self.head_office_warehouses()
        allowed = {w["warehouse_id"] for w in whs}
        if warehouse_id is not None and warehouse_id not in allowed:
            return None
        report = Planning(self.repo).run(warehouse_id)
        shortages, aged = [], []
        for w in report["warehouses"]:
            if w["warehouse_id"] not in allowed:
                continue
            for x in w["shortages"]:
                shortages.append({"warehouse_id": w["warehouse_id"], "warehouse": w["name"], "product": x["product"],
                                  "sku": x["sku"], "pack": x["pack"], "short": x["short"], "short_qty": x["short_qty"],
                                  "sellable": x["sellable"], "expected": x["expected"],
                                  "sources": [{"warehouse": p["from"], "qty": p["qty_text"], "age_days": p["age_days"],
                                               "aged": p["aged"], "distance_km": p["distance_km"]} for p in x["suggestions"]],
                                  "uncovered": x["uncovered_text"]})
            for x in w["aged"]:
                aged.append({"warehouse_id": w["warehouse_id"], "warehouse": w["name"], "product": x["product"],
                             "sku": x["sku"], "pack": x["pack"], "qty": x["qty"], "age_days": x["age_days"],
                             "value": x["value"], "value_num": x["value_num"], "received_source": x["received_source"]})
        shortages.sort(key=lambda x: (-x["short_qty"], x["warehouse"], x["product"]))
        aged.sort(key=lambda x: (-x["value_num"], -(x["age_days"] or 0), x["product"]))
        orders = self.head_office_orders(user_id, warehouse_id)
        st = report["settings"]
        return {"settings": {"demand_horizon_days": st.get("demand_horizon_days"), "aged_stock_days": st.get("aged_stock_days"),
                             "as_of": st.get("as_of"), "history_days": st.get("history_days")},
                "warehouses": whs, "warehouse_id": warehouse_id,
                "summary": {"shortages": len(shortages), "aged": len(aged),
                            "orders_waiting": sum(1 for o in orders if o["status"] == "pending_approval")},
                "shortages": shortages, "aged": aged,
                "footer": "Based on generated demand and stock dates. Suggestions only; nothing moves automatically."}
