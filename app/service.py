"""Chat flow: sign-in, then every message goes to the Supervisor agent
(app/agents/supervisor.py), which routes between the Product Resolver, Procurement and Policy.

Every number, product name and warehouse name in a reply comes from the app procedures.
No delivery charge is shown: no real delivery rate exists yet. Nothing is ordered or reserved.
"""
import datetime as dt
import secrets
import time
from dataclasses import dataclass, field

from config import ROOT  # noqa: F401
from common import normalize_phone, verify_pin
import pymssql

from agents.order import STATUS_TEXT, db_message
from agents.procurement import (IST, UNIT_NAMES, format_quote, money, pack_text, plural,  # noqa: F401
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

    def _sign_in(self, phone_text, pin, role):
        phone = normalize_phone(phone_text)
        if not phone or not (isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 8):
            return None, "Phone number or PIN not recognised."
        officer = self.repo.resolve_officer(phone)
        if not officer:
            return None, "Phone number or PIN not recognised."
        if officer["role"] != role:
            return None, ("This sign-in is for field officers. Managers use the approval page at /manager."
                          if role == "field_officer" else "This sign-in is for warehouse managers.")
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
                     runs=out.get("runs", []), kind=out.get("kind", ""), links=out.get("links") or [])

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
