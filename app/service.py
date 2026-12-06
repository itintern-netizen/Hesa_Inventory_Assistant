"""Chat flow: sign-in, then every message goes to the Supervisor agent
(app/agents/supervisor.py), which routes between the Product Resolver, Procurement and Policy.

Every number, product name and warehouse name in a reply comes from the app procedures.
Delivery (migration 020): own rate per supplying warehouse, home 0; final delivered price shown.
"""
import datetime as dt
import re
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


PART_TEXT = {"dispatched": "dispatched", "delivered": "delivered", "released": "stock released (order closed)"}
DECISION_TEXT = {"pending": "waiting for approval", "approved": "approved", "rejected": "rejected"}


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
        if not phone or not (isinstance(pin, str) and 6 <= len(pin) <= 128):
            return None, "Phone number or password not recognised."
        officer = self.repo.resolve_officer(phone)
        if not officer:
            return None, "Phone number or password not recognised."
        if officer["role"] != role:
            return None, {"field_officer": "This sign-in is for field officers. Managers use the approval page at /manager.",
                          "warehouse_manager": "This sign-in is for warehouse managers.",
                          "head_office": "This sign-in is for head office."}[role]
        if officer["is_test"] and role == "field_officer":
            return None, "TEST officers cannot use this app."
        if officer["pin_hash"] is None:
            return None, ("No password is set for this phone yet. Set one with db/seed_users.py or db/set_officer_pin.py." if role == "field_officer"
                          else "No password is set for this manager yet. Set one with db/seed_users.py.")
        locked = officer["pin_locked_until"]
        if locked and locked > dt.datetime.now(dt.timezone.utc).replace(tzinfo=None):
            return None, f"Too many wrong passwords. Try again after {(locked + IST):%H:%M} IST."
        ok = verify_pin(pin, officer["pin_hash"], officer["pin_salt"], officer["pin_iterations"])
        allowed = self.repo.record_pin_attempt(officer["user_id"], ok)
        if not (ok and allowed):
            return None, "Phone number or password not recognised."
        s = Session(user_id=officer["user_id"], name=officer["name"],
                    home_warehouse=officer["home_warehouse"], home_state=officer["state"],
                    home_warehouse_id=officer["home_warehouse_id"])
        return s, f"Signed in as {officer['name']}. Home warehouse: {officer['home_warehouse']}."

    # ---------------------------------------------------------------- chat

    def handle(self, s, message, route_hint=None):
        s.last_seen = time.time()
        out = self.supervisor.turn(s.thread_id, message, s.user_id, s.home_state, s.home_warehouse_id,
                                   route_hint=route_hint)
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
                "delivered": (money(delivered(r["line_total"], r["delivery_rs"]))
                              if r.get("delivery_rs") is not None else None),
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

    # ---------------------------------------------------------------- stock transfers (migration 021)
    # Suggestions come from app.usp_transfer_run (plain SQL, no model): real unmet demand only, never the
    # generated demand history. Head office approves / rejects / cancels; managers dispatch and receive.

    TRANSFER_STATUS = {"suggested": "Suggested", "approved": "Approved, stock held at source",
                       "dispatched": "Dispatched", "received": "Received", "rejected": "Rejected",
                       "cancelled": "Cancelled"}

    def _transfer_row(self, r):
        unit = UNIT_NAMES.get(r["uom_code"], r["uom_code"])
        q = lambda n: None if n is None else f"{qty_text(n)} {plural(unit, n)}"  # noqa: E731
        when = lambda t: f"{(t + IST):%d %b %H:%M} IST" if t else None  # noqa: E731
        moving = r["approved_qty"] if r["approved_qty"] is not None else r["suggested_qty"]
        pieces = (f"{qty_text(moving * r['pcs_per_unit'])} pieces"
                  if r["uom_code"] != "pcs" and r["pcs_per_unit"] and r["pcs_per_unit"] > 0 else None)
        return {"transfer_id": r["transfer_id"], "status": r["status"], "status_text": self.TRANSFER_STATUS[r["status"]],
                "product": r["product"], "sku": r["sku_code"], "pack": pack_text(r["uom_code"], r["pcs_per_unit"]),
                "from_warehouse_id": r["from_warehouse_id"], "from_warehouse": r["from_warehouse"],
                "to_warehouse_id": r["to_warehouse_id"], "to_warehouse": r["to_warehouse"],
                "distance": f"about {r['distance_km']:,.0f} km",
                "suggested_qty": int(r["suggested_qty"]), "approved_qty": None if r["approved_qty"] is None else int(r["approved_qty"]),
                "received_qty": None if r["received_qty"] is None else int(r["received_qty"]),
                "qty_text": q(moving), "pieces": pieces, "suggested_text": q(r["suggested_qty"]),
                "received_text": q(r["received_qty"]), "unit": unit,
                "why": {"asked": q(r["units_asked"]), "short": q(r["units_short"]), "requests": r["requests"],
                        "ordered_elsewhere": r["ordered_elsewhere"], "dest_sellable": q(r["dest_sellable"]),
                        "need": q(r["need_qty"])},
                "created": when(r["created_at"]), "decided": when(r["decided_at"]), "decided_by": r["decided_by"],
                "dispatched": when(r["dispatched_at"]), "received": when(r["received_at"]),
                "closed": when(r["closed_at"]), "note": r["closed_reason"], "direction": r.get("direction")}

    def head_office_transfers(self, user_id, warehouse_id=None):
        rows, last, settings = self.repo.transfer_list_head_office(user_id, warehouse_id)
        out = []
        for r in rows:
            x = self._transfer_row(r)
            x.update(can_decide=r["status"] == "suggested", can_cancel=r["status"] == "approved")
            out.append(x)
        return {"transfers": out, "settings": settings,
                "last_check": None if not last else {
                    "at": f"{(last['finished_at'] + IST):%d %b %H:%M} IST", "by": last["trigger_kind"],
                    "created": last["created_count"], "cancelled": last["cancelled_count"]}}

    def _transfer_call(self, fn, *args):
        try:
            r = fn(*args)
        except pymssql.Error as e:
            return False, db_message(e) or "That could not be done."
        state = self.TRANSFER_STATUS[r["status"]].lower()
        return True, (f"Transfer #{r['transfer_id']} was already {state}; nothing changed." if r["unchanged"]
                      else f"Transfer #{r['transfer_id']} is now {state}.")

    def transfer_decide(self, user_id, transfer_id, action, qty=None, reason=None):
        return self._transfer_call(self.repo.transfer_decide, user_id, transfer_id, action, qty,
                                   (reason or "").strip() or None)

    def transfer_check_now(self, user_id):
        try:
            r = self.repo.transfer_run("head_office", user_id)
        except pymssql.Error as e:
            return False, db_message(e) or "The check could not run."
        return True, (f"Checked: {r['created_count']} new suggestion{'s' if r['created_count'] != 1 else ''}, "
                      f"{r['cancelled_count']} cancelled because they no longer apply.")

    def manager_transfers(self, manager_id):
        out = []
        for r in self.repo.transfer_list_manager(manager_id):
            x = self._transfer_row(r)
            x.update(can_dispatch=x["direction"] == "outgoing" and r["status"] == "approved",
                     can_receive=x["direction"] == "incoming" and r["status"] == "dispatched")
            out.append(x)
        return out

    def transfer_dispatch(self, manager_id, transfer_id):
        return self._transfer_call(self.repo.transfer_dispatch, manager_id, transfer_id)

    def transfer_receive(self, manager_id, transfer_id, qty):
        return self._transfer_call(self.repo.transfer_receive, manager_id, transfer_id, qty)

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

    # ---------------------------------------------------------------- head office: pilot (migration 022)

    END_TEXT = {"ended": "Ended by the officer", "hangup": "Connection closed by the browser",
                "connection_lost": "Connection lost", "call_limit": "Call time limit", "session_timeout": "Session timed out",
                "provider_unavailable": "Voice service unreachable", "no_key": "Voice not set up",
                "signed_out": "Signed out"}
    REVIEW_TEXT = {"correct": "Correct", "wrong_product": "Wrong product", "wrong_quantity": "Wrong quantity",
                   "not_understood": "Not understood"}
    NO_DATA = "no data"

    @staticmethod
    def _secs(ms):
        return f"{ms / 1000:.1f} s" if ms is not None else None

    def pilot_report(self, user_id, date_from, date_to):
        """-> (ok, report | message). Every figure from real records; "no data" where there is none."""
        if date_to < date_from:
            return False, "The start date must be on or before the end date."
        try:
            r, calls = self.repo.pilot_report(user_id, date_from, date_to)
        except pymssql.Error as e:
            return False, db_message(e) or "The report could not be built."
        nd = self.NO_DATA
        has_orders, has_calls = bool(r["orders_booked"]), bool(r["calls"])

        def count(v, base=True):
            return str(v) if base and v is not None else nd

        def accuracy(correct, reviewed):
            return f"{correct} of {reviewed} reviewed calls" if reviewed else nd

        metrics = [
            ("calls", "Voice calls", count(r["calls"])),
            ("officers", "Officers on calls", count(r["officers"])),
            ("warehouses", "Warehouses involved (calls and orders)", count(r["warehouses"])),
            ("median_reply", "Median reply time (end of speech to first audio)",
             f"{self._secs(r['median_reply_ms'])} ({r['timed_turns']} timed turns)" if r["timed_turns"] else nd),
            ("slowest_reply", "Slowest reply time", self._secs(r["slowest_reply_ms"]) or nd),
            ("orders_booked", "Orders booked (chat and voice)", count(r["orders_booked"])),
            ("voice_orders", "Orders booked by voice", count(r["voice_orders"], has_calls)),
            ("approved", "Approved by every supplying warehouse", count(r["approved"], has_orders)),
            ("delivered", "Delivered", count(r["delivered"], has_orders)),
            ("rejected", "Rejected", count(r["rejected"], has_orders)),
            ("waiting", "Waiting for approval", count(r["waiting_approval"], has_orders)),
            ("cancelled_expired", "Cancelled or expired", count(r["cancelled_or_expired"], has_orders)),
            ("split_orders", "Split orders", count(r["split_orders"], has_orders)),
            ("non_home", "Orders filled (fully or partly) from a non-home warehouse", count(r["non_home_orders"], has_orders)),
            ("accuracy_quiet", "Accuracy, quiet calls", accuracy(r["correct_quiet"], r["reviewed_quiet"])),
            ("accuracy_noisy", "Accuracy, noisy calls", accuracy(r["correct_noisy"], r["reviewed_noisy"])),
            ("not_reviewed", "Calls not yet reviewed", count(r["not_reviewed"], has_calls)),
        ]
        out_calls = []
        for c in calls:
            out_calls.append({
                "call_id": c["call_id"], "officer": c["officer"], "home_warehouse": c["home_warehouse"] or nd,
                "language": c["language"] or "auto",
                "started": f"{(c['started_at'] + IST):%d %b %Y %H:%M} IST",
                "duration": (f"{c['seconds'] // 60}:{c['seconds'] % 60:02d}" if c["seconds"] is not None else nd),
                "ended": self.END_TEXT.get(c["end_reason"], c["end_reason"]) if c["end_reason"]
                         else "Not recorded (still open, or the server stopped)",
                "reconnects": c["reconnects"],
                "turns": c["turns"] or 0,
                "median_reply": self._secs(c["median_ms"]) or nd, "slowest_reply": self._secs(c["slowest_ms"]) or nd,
                "products": c["products"] or "none quoted", "orders": c["orders"] or "none",
                # Audio measurements (migration 024): levels in dBFS, counts; "no data" when not measured.
                "input_level": (f"avg {c['input_level_avg_db']} / lowest {c['input_level_min_db']} dBFS"
                                if c.get("input_level_avg_db") is not None and c.get("input_level_min_db") is not None else nd),
                "noise_level": f"{c['noise_db']} dBFS" if c.get("noise_db") is not None else nd,
                "noisy_mode": nd if c.get("noisy_mode") is None else ("on" if c["noisy_mode"] else "off"),
                "asked_again": nd if c.get("asked_again") is None else c["asked_again"],
                "interruptions": nd if c.get("interruptions") is None else c["interruptions"],
                "review_result": c["review_result"], "review_noise": c["review_noise"],
                "review_text": (self.REVIEW_TEXT.get(c["review_result"], "not reviewed")
                                + (f", {c['review_noise']}" if c["review_noise"] else "")),
            })
        return True, {"from": str(date_from), "to": str(date_to),
                      "metrics": [{"key": k, "label": l, "value": v} for k, l, v in metrics], "calls": out_calls}

    def pilot_csv(self, report):
        """The same figures as the screen, as CSV text."""
        import csv
        import io

        def cell(v):
            v = "" if v is None else str(v)
            if re.fullmatch(r"-\d+(\.\d+)?( dBFS)?", v):
                return v                                                # a plain negative level, not a formula
            return "'" + v if v[:1] in ("=", "+", "-", "@") else v      # never a spreadsheet formula
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Pilot report", f"{report['from']} to {report['to']} (IST)"])
        w.writerow([])
        w.writerow(["Measure", "Value"])
        for m in report["metrics"]:
            w.writerow([cell(m["label"]), cell(m["value"])])
        w.writerow([])
        cols = [("call_id", "Call"), ("started", "Started"), ("officer", "Officer"), ("home_warehouse", "Home warehouse"),
                ("language", "Language"), ("duration", "Duration"), ("ended", "How it ended"), ("reconnects", "Reconnects"),
                ("turns", "Timed turns"), ("median_reply", "Median reply"), ("slowest_reply", "Slowest reply"),
                ("products", "Products quoted"), ("orders", "Orders booked by voice"),
                ("input_level", "Mic level (avg / lowest)"), ("noise_level", "Background noise"),
                ("noisy_mode", "Noisy mode"), ("asked_again", "Times asked again"), ("interruptions", "Interruptions"),
                ("review_text", "Review")]
        w.writerow([c[1] for c in cols])
        for c in report["calls"]:
            w.writerow([cell(c[k]) for k, _ in cols])
        if not report["calls"]:
            w.writerow([self.NO_DATA])
        return buf.getvalue()

    def call_review(self, user_id, call_id, result=None, noise=None):
        try:
            self.repo.voice_call_review(user_id, call_id, result or None, noise or None)
        except pymssql.Error as e:
            return False, db_message(e) or "The review could not be saved."
        return True, "Review saved."

    def head_office_order_parts(self, user_id, order_id):
        out = []
        for p in self.repo.head_office_order_parts(user_id, order_id):
            unit = UNIT_NAMES.get(p["uom_code"], p["uom_code"])
            out.append({"part_no": p["part_no"], "warehouse": p["warehouse"],
                        "qty": f"{qty_text(p['qty'])} {plural(unit, p['qty'])}",
                        "delivered": (money(delivered(p["line_total"], p["delivery_rs"]))
                                      if p["delivery_rs"] is not None else None),
                        "goods": money(p["line_total"]),
                        "state": PART_TEXT.get(p["part_status"]) or DECISION_TEXT.get(p["decision"], p["decision"]),
                        "reason": p["reason"]})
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
