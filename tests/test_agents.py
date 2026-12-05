"""Agents 2-4 (Procurement, Policy, Supervisor) with a scripted model and a fake repo.
No database and no real model. Stock and price rows here are made up for the test only."""
import datetime as dt
import json
import sys
import time
from decimal import Decimal as D
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from agents.policy import Policy  # noqa: E402
from agents.product_resolver import ProductResolver  # noqa: E402
from agents.supervisor import Supervisor  # noqa: E402
from test_product_resolver import FakeRepo as ResolverRepo, echo  # noqa: E402

SETTINGS = {"max_delivery_km": "300", "enabled_states": "GJ,MP", "quote_valid_minutes": "15",
            "min_order_qty": None, "approval_limit_rs": None, "delivery_time_days": None,
            "allow_interstate_transfer": None}
EXPIRES = dt.datetime(2030, 1, 1, 6, 30)     # far ahead, so test quotes never expire


def header(status="quoted", **kw):
    h = dict(quote_id=77, status=status, home_warehouse="GJ-Dahod", product="Santoor Soap 43 gm", sku_code="1182",
             uom_code="bx", pcs_per_unit=D(72), requested_qty=D(5), total_sellable_qty=D(9), short_qty=None,
             home_ref_qty=D(9), home_ref_unit_price=D("100.00"), expires_at=EXPIRES,
             policy_max_km=D(300), policy_states="GJ,MP")
    h.update(kw)
    return h


def line(n, name, state, home, price, km, qty=5):
    return dict(option_no=n, warehouse_id=100 + n, warehouse=name, district="D", state=state, is_home=home, unit_price=D(price),
                goods_total=D(price) * qty, distance_km=D(km), qty=D(qty))


class Repo(ResolverRepo):
    def __init__(self, settings=None, quote=None, split=None, delay=0.0):
        self.settings = dict(SETTINGS, **(settings or {}))
        self._quote = quote or (header(), [line(1, "GJ-Dahod", "Gujarat", True, "100.00", 0),
                                           line(2, "MP-Jhabua-Kishanpuri", "Madhya Pradesh", False, "104.00", 52.9)])
        self._split = split
        self.delay = delay
        self.calls = []

    def policy(self):
        time.sleep(self.delay)
        self.calls.append("policy")
        return [{"rule_key": k, "rule_value": v} for k, v in self.settings.items()]

    def quote(self, user_id, product_id, uom, pcs, qty):
        time.sleep(self.delay)
        self.calls.append(("quote", user_id, product_id, uom, pcs, qty))
        h, lines = self._quote
        self.n_quotes = getattr(self, "n_quotes", 0) + 1          # each quote gets a new id, as in the database
        return dict(h, requested_qty=D(qty), quote_id=76 + self.n_quotes), lines

    def split(self, user_id, product_id, uom, pcs, qty):
        self.calls.append(("split", user_id, qty))
        return self._split

    # orders (fake): a request key books once; the same key again returns the same order
    orders: dict = {}

    def order_place(self, user_id, key, quote_id, option_no=None, parts_json=None):
        self.calls.append(("place", user_id, key, quote_id, option_no, parts_json))
        if not hasattr(self, "by_key"):
            self.by_key = {}
        if key in self.by_key:
            return {"order_id": self.by_key[key], "already_booked": True}
        self.by_key[key] = 501 + len(self.by_key)
        return {"order_id": self.by_key[key], "already_booked": False}

    def order_get(self, order_id, user_id):
        # the columns app.usp_order_get returns (migration 015)
        h = dict(order_id=order_id, invoice_no=f"PF-{order_id:06d}", uom_code="bx", pcs_per_unit=D(12), qty=D(5),
                 product="Santoor Soap 43 gm", sku_code="S43", order_type="single", goods_total=D("520.00"),
                 status=getattr(self, "status", "pending_approval"), created_at=dt.datetime(2026, 12, 5, 6, 30),
                 updated_at=dt.datetime(2026, 12, 5, 6, 30), hold_until=dt.datetime(2026, 12, 6, 6, 30),
                 closed_reason=None, quote_id=1, officer="Officer", officer_phone="+910000000000",
                 home_warehouse="GJ-Dahod", home_district="Dahod", home_state="Gujarat")
        return h, [dict(part_no=1, warehouse_id=36, warehouse="MP-Jhabua-Kishanpuri", district="Jhabua",
                        state="Madhya Pradesh", incharge_name="In-charge J", qty=D(5), unit_price=D("104.00"),
                        line_total=D("520.00"), decision="pending", reason=None, part_status="reserved")]

    def order_list(self, user_id):
        return [dict(order_id=501, invoice_no="PF-000501", uom_code="bx", qty=D(5), product="Santoor Soap 43 gm",
                     goods_total=D("520.00"), status=getattr(self, "status", "pending_approval"))]

    def order_cancel(self, user_id, order_id):
        self.calls.append(("cancel", user_id, order_id))
        return {"order_id": order_id, "status": "cancelled"}


class Model(BaseChatModel):
    """Routes with `route`; answers the resolver's prompts like a well-behaved model."""
    route: object = "product"
    calls: list = []

    @property
    def _llm_type(self):
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        system = messages[0].content
        if "You route messages" in system:
            self.calls.append("route")
            r = self.route
            if isinstance(r, Exception):
                raise r
            content = json.dumps({"route": r, "text": "MODEL WROTE THIS: Rs 1.00 at Mars warehouse"})
        else:
            kind = "rank" if "Rank the products" in system else "interpret"
            self.calls.append(kind)
            content = json.dumps(echo(kind, messages[-1].content if kind == "interpret" else system))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])


def build(route="product", **repo_kw):
    repo = Repo(**repo_kw)
    model = Model(route=route, calls=[])
    return Supervisor(repo, model, ProductResolver(repo, model)), repo, model


def say(sup, *msgs, thread="t", user=29, state="Gujarat"):
    out = None
    for m in msgs:
        out = sup.turn(thread, m, user, state)
    return out


def agents(out):
    return [r["agent"] for r in out["runs"]]


# ---- Supervisor routing -------------------------------------------------------------------------

def test_product_request_runs_all_four_agents():
    sup, repo, _ = build()
    out = say(sup, "5 box santoor soap 43 gm")
    assert out["kind"] == "quote"
    assert agents(out)[:2] == ["Supervisor", "Product Resolver"]
    assert {"Procurement", "Policy"} <= set(agents(out))
    assert "Price comparison for Santoor Soap 43 gm (SKU 1182), 5 boxes" in out["text"]
    assert "Policy: other warehouses within 300 km (straight line); states GJ, MP; quote valid 15 minutes." in out["text"]
    assert ("Not configured: minimum order quantity, approval limit, delivery time, interstate transfer."
            in out["text"])
    assert all(r["seconds"] >= 0 for r in out["runs"])


def test_procurement_and_policy_run_in_parallel():
    sup, repo, _ = build(delay=0.3)
    t0 = time.perf_counter()
    out = say(sup, "5 box santoor soap 43 gm")
    took = time.perf_counter() - t0
    proc = next(r for r in out["runs"] if r["agent"] == "Procurement")
    pol = next(r for r in out["runs"] if r["agent"] == "Policy" and r.get("step") == "check")
    assert pol["start"] < proc["start"] + proc["seconds"] and proc["start"] < pol["start"] + pol["seconds"]
    assert took < 0.55, took                                 # two 0.3 s calls, overlapped


def test_model_never_writes_reply_text():
    for route in ("product", "other", "order", "greeting"):
        sup, _, _ = build(route=route)
        for msg in ("5 box santoor soap 43 gm", "what is the weather in delhi", "tell me a joke"):
            out = say(sup, msg, thread=f"{route}-{msg}")
            assert "MODEL WROTE THIS" not in out["text"] and "Mars" not in out["text"]


def test_order_wording_without_a_quote_goes_to_the_order_agent_without_the_model():
    sup, repo, model = build()
    for msg in ("place the order", "confirm my order", "order kar do", "book it", "go ahead"):
        out = say(sup, msg, thread=msg)
        assert out["kind"] == "order", (msg, out)
        assert agents(out) == ["Supervisor", "Order", "Supervisor"], msg
    assert model.calls == [] and not [c for c in repo.calls if c != "policy"]


def test_order_wording_with_a_product_quotes_first_and_books_nothing():
    sup, repo, _ = build()
    out = say(sup, "5 box santoor soap 43 gm order kar do")
    assert out["kind"] == "quote" and out["text"].startswith("Here is the quote first")
    assert 'To book, reply "book option 1" (or 2)' in out["text"]
    assert not [c for c in repo.calls if c[0] == "place"]


def test_unrelated_request_is_refused():
    sup, repo, _ = build(route="other")
    out = say(sup, "who won the cricket match yesterday")
    assert out["kind"] == "refused" and "only help with stock and prices" in out["text"]
    assert "Product Resolver" not in agents(out)


def test_model_saying_other_is_overruled_when_the_product_search_matches():
    sup, _, _ = build(route="other")
    out = say(sup, "5 box santoor soap 43 gm")
    assert out["kind"] == "quote"


def test_greeting_gets_help():
    sup, _, model = build()
    out = say(sup, "hello")
    assert out["kind"] == "help" and "book option 1" in out["text"] and model.calls == []


def test_model_failure_falls_back_to_the_resolver():
    sup, _, _ = build(route=RuntimeError("model down"))
    out = say(sup, "5 box santoor soap 43 gm")
    assert out["kind"] == "quote"


def test_follow_ups_keep_context_and_skip_the_router():
    sup, repo, model = build()
    out = say(sup, "santoor soap")                    # a list of products
    assert out["kind"] == "question" and out["choices"]
    model.calls.clear()
    out = say(sup, "3")                               # Santoor Soap 43 gm (third in the list)
    assert "route" not in model.calls
    out = say(sup, "5")                               # quantity
    assert out["kind"] == "quote"
    out = say(sup, "make it 10")                      # changes only the quantity, quotes again
    assert out["kind"] == "quote" and [c for c in repo.calls if c[0] == "quote"][-1][-1] == 10


def test_identity_comes_from_the_session_only():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm", thread="a", user=29)
    say(sup, "5 box santoor soap 43 gm", thread="b", user=31)
    say(sup, "make it 6", thread="a", user=29)
    assert [c[1] for c in repo.calls if c[0] == "quote"] == [29, 31, 29]


def test_split_is_shown_when_no_single_warehouse_has_it():
    h = header("no_single_warehouse", home_ref_qty=D(2), total_sellable_qty=D(6))
    s = dict(requested_qty=D(5), covered_qty=D(5), parts=2, outside_policy_qty=D(0), unpriced_qty=D(0))
    parts = [dict(part_no=1, warehouse_id=12, warehouse="GJ-Dahod", district="Dahod", state="Gujarat", is_home=True, distance_km=D(0),
                  qty=D(2), unit_price=D("100.00"), goods_total=D("200.00")),
             dict(part_no=2, warehouse_id=36, warehouse="MP-Jhabua-Kishanpuri", district="Jhabua",
                  state="Madhya Pradesh", is_home=False, distance_km=D("52.91"), qty=D(3), unit_price=D("104.00"), goods_total=D("312.00"))]
    sup, repo, _ = build(quote=(h, []), split=(s, parts))
    out = say(sup, "5 box santoor soap 43 gm")
    t = out["text"]
    assert "No single warehouse within your allowed area has" in t
    assert "nothing reserved" in t and "1. Home, GJ-Dahod: 2 boxes at Rs 100.00 per box, goods Rs 200.00." in t
    assert "Combined: 5 boxes, goods total Rs 512.00. Delivery charge not set." in t
    for word in ("floor", "saving", "better", "best"):
        assert word not in t.lower()


def test_supervisor_names_no_provider_and_no_model():
    for f in ("supervisor.py", "procurement.py", "policy.py"):
        src = (ROOT / "app" / "agents" / f).read_text().lower()
        for word in ("langchain_openai", "chatopenai", "ollama", "google", "gemini", "qwen", "gemma", "openai"):
            assert word not in src, (f, word)


# ---- Policy agent -----------------------------------------------------------------------------

def _review(settings, options, split_parts=(), qty=5, home_state="Gujarat"):
    p = Policy(Repo(settings=settings))
    c = p.check({"qty": qty})
    return p.review(c, {"status": "quoted", "options": options, "split_parts": list(split_parts)}, home_state)


OPTS = [line(1, "GJ-Dahod", "Gujarat", True, "100.00", 0), line(2, "MP-Jhabua", "Madhya Pradesh", False, "104.00", 52)]


def test_unset_settings_are_not_configured_and_never_block():
    r = _review({}, OPTS)
    assert r["flags"] == [] and r["approval"] is None
    assert r["not_configured"] == ["min_order_qty", "approval_limit_rs", "delivery_time_days",
                                   "allow_interstate_transfer"]


def test_approval_reported_only_when_limit_is_set():
    r = _review({"approval_limit_rs": "510"}, OPTS)
    assert r["approval"]["needed_for"] == ["option 2 (Rs 520.00)"]
    assert "Manager approval needed above Rs 510.00: option 2 (Rs 520.00)." in Policy.text(r)
    r = _review({"approval_limit_rs": "1000"}, OPTS)
    assert r["approval"]["needed_for"] == [] and "no approval needed" in Policy.text(r)
    assert "approval" not in Policy.text(_review({}, OPTS)).lower().replace("approval limit", "")


def test_min_order_qty_and_delivery_time_when_set():
    r = _review({"min_order_qty": "10", "delivery_time_days": "3"}, OPTS, qty=5)
    assert "Below the minimum order quantity of 10 units of this pack." in r["flags"]
    assert "delivery time 3 days" in Policy.text(r)


def test_interstate_transfer_false_flags_other_state_options():
    r = _review({"allow_interstate_transfer": "false"}, OPTS)
    assert r["flags"] == ["Interstate transfer is not allowed by policy: option 2 (MP-Jhabua) is in another state."]
    assert _review({"allow_interstate_transfer": "true"}, OPTS)["flags"] == []


def test_policy_change_applies_on_the_next_message_without_restart():
    sup, repo, _ = build()
    assert "within 300 km" in say(sup, "5 box santoor soap 43 gm", thread="a")["text"]
    repo.settings["max_delivery_km"] = "250"
    assert "within 250 km" in say(sup, "5 box santoor soap 43 gm", thread="b")["text"]


# ---- Order agent (through the Supervisor) ------------------------------------------------------

def places(repo):
    return [c for c in repo.calls if c[0] == "place"]


def test_nothing_is_booked_before_yes():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm")
    out = say(sup, "book option 2")
    assert "Please confirm: book 5 boxes of Santoor Soap 43 gm (SKU 1182) from MP-Jhabua-Kishanpuri" in out["text"]
    assert "goods total Rs 520.00. Delivery charge not set." in out["text"] and "held for 24 hours" not in out["text"]
    assert places(repo) == [] and out["choices"] == ["Yes", "No"]
    out = say(sup, "yes")
    assert len(places(repo)) == 1 and places(repo)[0][4] == 2 and places(repo)[0][1] == 29
    assert out["text"].startswith("Booked order #501 (proforma PF-000501).")
    assert out["links"] == [{"text": "Proforma invoice PF-000501", "href": "/invoice/501"}]


def test_repeated_yes_never_books_twice():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm", "book option 1", "yes")
    out = say(sup, "yes")
    p = places(repo)
    assert len(p) == 2 and p[0][2] == p[1][2]                  # the same request key, so the same order
    assert "already booked" in out["text"] and "nothing new was booked" in out["text"]
    assert len(repo.by_key) == 1


def test_no_books_nothing():
    sup, repo, _ = build()
    out = say(sup, "5 box santoor soap 43 gm", "book option 1", "no")
    assert "nothing was booked" in out["text"].lower() and places(repo) == []


def test_a_new_quote_drops_the_waiting_booking():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm", "book option 2", "5 box santoor soap 43 gm")
    say(sup, "yes")
    assert places(repo) == []


def test_expired_quote_is_not_offered_for_booking():
    sup, repo, _ = build(quote=(header(expires_at=dt.datetime(2020, 1, 1)),
                                [line(1, "GJ-Dahod", "Gujarat", True, "100.00", 0)]))
    say(sup, "5 box santoor soap 43 gm")
    out = say(sup, "book option 1")
    assert "has expired" in out["text"] and places(repo) == []


def test_several_options_and_no_number_asks_which():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm")
    out = say(sup, "book it")
    assert "Which option" in out["text"] and places(repo) == []


def test_split_booking_sends_every_part():
    h = header("no_single_warehouse", home_ref_qty=D(2), total_sellable_qty=D(6))
    s = dict(requested_qty=D(5), covered_qty=D(5), parts=2, outside_policy_qty=D(0), unpriced_qty=D(0))
    parts = [dict(part_no=1, warehouse_id=12, warehouse="GJ-Dahod", district="Dahod", state="Gujarat", is_home=True,
                  distance_km=D(0), qty=D(2), unit_price=D("100.00"), goods_total=D("200.00")),
             dict(part_no=2, warehouse_id=36, warehouse="MP-Jhabua-Kishanpuri", district="Jhabua",
                  state="Madhya Pradesh", is_home=False, distance_km=D("52.91"), qty=D(3), unit_price=D("104.00"),
                  goods_total=D("312.00"))]
    sup, repo, _ = build(quote=(h, []), split=(s, parts))
    out = say(sup, "5 box santoor soap 43 gm")
    assert 'To book this split, reply "book split"' in out["text"]
    out = say(sup, "book split")
    assert "as a split order (all parts or none)" in out["text"] and "Combined goods total Rs 512.00" in out["text"]
    say(sup, "haan")
    sent = json.loads(places(repo)[0][5])
    assert sent == [{"warehouse_id": 12, "qty": 2.0, "unit_price": 100.0},
                    {"warehouse_id": 36, "qty": 3.0, "unit_price": 104.0}]


def test_status_and_cancel_after_yes():
    sup, repo, _ = build()
    out = say(sup, "my orders")
    assert "#501 (PF-000501): 5 boxes of Santoor Soap 43 gm, Rs 520.00, pending approval." in out["text"]
    out = say(sup, "order 501 status")
    assert "Waiting" not in out["text"] and "MP-Jhabua-Kishanpuri: 5 boxes, waiting for approval." in out["text"]
    out = say(sup, "cancel my order")
    assert "Cancel order #501" in out["text"] and not [c for c in repo.calls if c[0] == "cancel"]
    out = say(sup, "yes")
    assert [c for c in repo.calls if c[0] == "cancel"] == [("cancel", 29, 501)]
    assert "cancelled and its stock released" in out["text"]


def test_dispatched_order_cannot_be_cancelled():
    sup, repo, _ = build()
    repo.status = "dispatched"
    out = say(sup, "cancel order 501")
    assert "can't be cancelled: it is dispatched" in out["text"]


def test_planning_questions_go_to_the_planning_agents_without_the_model():
    sup, repo, model = build()
    repo.planning_inputs = lambda: ([], [dict(warehouse_id=12, name="GJ-Dahod", district="Dahod", state="Gujarat",
                                              state_code="GJ", latitude=22.8, longitude=74.2)],
                                    [dict(as_of="2026-12-04", history_days=90, history_from=None, history_to=None,
                                          aged_stock_days=90, demand_horizon_days=7, max_delivery_km=D(300),
                                          enabled_states="GJ,MP")])
    repo.aged_stock = lambda wid=None: []
    out = sup.turn("p", "aged stock", 29, "Gujarat", 12)
    assert agents(out) == ["Supervisor", "Aged-stock", "Supervisor"]
    assert "has no sellable stock older than 90 days" in out["text"]
    assert out["text"].endswith("Based on generated demand and stock dates.")
    out = sup.turn("p", "likely shortages next week", 29, "Gujarat", 12)
    assert agents(out)[1] == "Demand planning" and "No likely shortages at GJ-Dahod in the next 7 days" in out["text"]
    assert model.calls == []


# ---- a yes/no answers only the newest question ----------------------------------------------------

def cancels(repo):
    return [c for c in repo.calls if isinstance(c, tuple) and c[0] == "cancel"]


def test_yes_to_a_new_did_you_mean_never_books_the_waiting_order():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm", "book option 2")           # booking waits for yes
    out = say(sup, "horliks 5 rs 2 dabba")                           # new request: "Did you mean ...?"
    assert "Did you mean Horlicks 5/- (SKU 1030)?" in out["text"]
    assert out["notice"]["code"] == "book_dropped" and out["text"].startswith(out["notice"]["text"])
    assert "nothing was booked" in out["notice"]["text"]
    out = say(sup, "haan")                                           # answers the product question
    assert places(repo) == [] and out["kind"] == "quote" and out["resolution"]["sku_code"] == "1030"
    assert "notice" not in out
    out = say(sup, "yes")                                            # nothing is waiting any more
    assert places(repo) == []


def test_yes_with_a_product_named_is_a_new_request_not_a_booking():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm", "book option 2")
    out = say(sup, "haan horliks 5 rs")
    assert places(repo) == [] and out["notice"]["code"] == "book_dropped"
    assert agents(out)[:2] == ["Supervisor", "Product Resolver"]


def test_plain_yes_still_books_the_waiting_order():
    sup, repo, _ = build()
    out = say(sup, "5 box santoor soap 43 gm", "book option 2", "yes")
    assert len(places(repo)) == 1 and "notice" not in out


def test_yes_to_a_new_question_never_cancels_the_waiting_order():
    sup, repo, _ = build()
    say(sup, "my orders")
    out = say(sup, "cancel my order")
    assert "Cancel order #501" in out["text"]
    out = say(sup, "horliks 5 rs 2 dabba")
    assert out["notice"]["code"] == "cancel_dropped" and "order #501 is not cancelled" in out["notice"]["text"]
    say(sup, "haan")
    say(sup, "yes")
    assert cancels(repo) == []


def test_any_other_message_drops_the_waiting_cancel():
    sup, repo, _ = build()
    say(sup, "cancel order 501")
    out = say(sup, "hello")
    assert out["kind"] == "help" and out["notice"]["code"] == "cancel_dropped"
    say(sup, "yes")
    assert cancels(repo) == []


def test_a_booking_question_replaces_an_open_did_you_mean():
    sup, repo, _ = build()
    say(sup, "5 box santoor soap 43 gm")
    out = say(sup, "horliks 5 rs 2 dabba")
    assert "Did you mean" in out["text"]
    say(sup, "book option 1")                                        # the newest question: book Santoor?
    out = say(sup, "yes")
    assert len(places(repo)) == 1 and out["card"]["event"] == "booked"
    out = say(sup, "haan")                                           # the Horlicks question is gone
    assert out["kind"] != "quote" and "Horlicks" not in out["text"]
    assert len({p[2] for p in places(repo)}) == 1                    # same request key: nothing new booked
