"""Agent 3: Supervisor (LangGraph). Routes each officer message and gives one short reply.

Routes: Product Resolver (then Procurement and Policy in parallel), Order (book after yes, status,
cancel), help, or a polite refusal for unrelated requests.

  supervise ─┬─> resolver ─┬─> procurement ─┐
             │             │                ├─> policy_review ─> compose
             │             └─> policy ──────┘                     ^
             └──────────────────────────────────────────────────>┘ (refusal, help, a question)

  - Routing: an answer to the Order agent's yes/no question, and order wording ("book option 2",
    "my orders", "cancel order 12"), go to the Order agent by fixed rules. Short follow-ups to an
    open product question go straight to the Product Resolver. Anything else is classified by the
    model (product / order / greeting / other); "other" is refused only if the product search finds
    nothing either. If the model fails, the message goes to the Product Resolver.
  - The model only picks a route. It never writes reply text: every word of stock, price and
    warehouse text comes from the agents' results, and the rest is fixed wording here.
  - The officer's id and home state come from the signed-in session (turn() arguments), never
    from the message or the model.
  - Procurement and Policy run in parallel once the product is resolved.
  - Conversation context (last product and quote status) is kept per chat by the checkpointer.
  - Each turn records which agents ran and how long each took (`runs`), for the screen.
  - Models come only from app/models.py; this module names no provider and no model.
"""
import contextvars
import re
import time
from typing import Annotated, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

import cards
import matcher
from agents.order import Order, read_message
from agents.planning import Planning
from agents.policy import Policy
from agents.procurement import Procurement, booking_hint
from agents.product_resolver import ORDINALS, YES, NO, QTY_WORDS, follow_up
from extraction import parse_json
from text import normalize, quantity_before_unit

OPEN_STAGES = ("choose_product", "choose_pack", "confirm_product", "need_qty", "resolved")

ORDER_PATTERNS = [re.compile(p, re.I) for p in (
    r"\b(place|placing|confirm|confirming|book|booking|reserve|finali[sz]e|submit|dispatch|cancel|track)\b.{0,30}\border",
    r"\border\b.{0,25}\b(place|confirm|book|kar\s*do|kardo|karo|kar\s*dijiye|laga\s*do|lagao|pakka|final|status|"
    r"cancel|dispatch)\b",
    r"\b(book|reserve|dispatch)\s+(it|this|that|them|kar\s*do|karo|kardo|kar\s*dijiye)\b",
    r"\b(go ahead|proceed with|buy it|buy this|purchase it|deliver it|bhej\s*do\s+abhi)\b",
)]
ORDER_WORDS = {"place", "placing", "confirm", "book", "reserve", "finalise", "finalize", "submit", "dispatch",
               "cancel", "track", "order", "orders", "kar", "do", "karo", "kardo", "dijiye", "laga", "lagao",
               "pakka", "final", "status", "it", "this", "that", "them", "go", "ahead", "proceed", "with", "buy",
               "purchase", "deliver", "abhi", "please", "pls", "the", "my", "an", "a", "now"}
ORDER_ONLY = {"order", "orders", "place", "placing", "confirm", "confirming", "book", "booking", "reserve",
              "dispatch", "finalise", "finalize", "submit", "karo", "kardo", "lagao", "pakka"}
ORDER_PHRASES = re.compile(r"\b(kar\s*do|kar\s*dijiye|laga\s*do|go\s+ahead|proceed\s+with|buy\s+it|buy\s+this)\b", re.I)
AGED_WORDS = {"aged", "old", "purana", "purani", "purane", "ageing", "aging", "slow", "dead"}
SHORT_WORDS = {"shortage", "shortages", "short", "kami", "kam", "stockout", "demand", "forecast", "planning", "khatam"}
PLAN_FILLER = {"stock", "stocks", "items", "item", "list", "show", "me", "my", "at", "in", "of", "the", "what", "which",
               "is", "are", "any", "hai", "kya", "kaun", "sa", "se", "warehouse", "godown", "next", "week", "days",
               "likely", "7", "products", "product", "please", "pls", "report", "mere", "mera", "ka", "ki", "ke",
               "hamare", "our", "here", "yahan", "batao", "bata", "do", "dikhao", "plan", "aane", "wale", "agle",
               "hafte", "out", "of", "running"}
GREETING = {"hi", "hello", "hey", "namaste", "namaskar", "thanks", "thank", "thankyou", "dhanyavad", "shukriya",
            "help", "good", "morning", "evening", "afternoon", "you", "ji", "sir", "bhai", "ok", "okay"}

ROUTE = """You route messages in a warehouse stock chat used by field officers.
The assistant finds products, gives stock and price quotes, books an option from a quote after the
officer confirms, reports order status, cancels orders, and lists aged stock and likely shortages.
Earlier in this chat: {context}
Classify the officer's message. Messages may be English, Hindi or Hinglish and may be misspelled.
Return ONLY a JSON object: {{"route": "product" | "order" | "planning" | "greeting" | "other"}}
  "product":  asks about a product, its stock, price or quantity, or answers the assistant's question
  "order":    asks to book, place or confirm an order, asks for order status, or to cancel an order
  "planning": asks about old or aged stock, or likely shortages or demand at the warehouse
  "greeting": hello, thanks, or asks what the assistant can do
  "other":    anything else (weather, cricket, news, jokes, personal or general questions)"""

HELP = ("Tell me the product and how many you need, for example \"5 boxes of Santoor soap 43 gm\" or "
        "\"teen bori atta\". After a quote, say \"book option 1\" and reply yes to book. "
        "Say \"my orders\" for order status.")
REFUSE_OTHER = "Sorry, I can only help with stock and prices of our products. Tell me the product and how many you need."
ORDER_NOTE = "Here is the quote first; nothing is booked until you pick an option and reply yes."
YES_FILLER = {"it", "this", "that", "please", "pls", "plz", "kar", "karo", "kardo", "do", "de", "dijiye", "go", "ahead",
              "sure", "done", "right", "theek", "thik", "hai", "h", "na", "ho", "gaya", "yaar"}
DROPPED = {"book": "The booking that was waiting for your yes is dropped; nothing was booked. Book again from the quote "
                   "if you still need it.",
           "cancel": "The cancel that was waiting for your yes is dropped; order #{order_id} is not cancelled."}
ORDER_NOTE_ASK = "Let's find the product first; nothing is booked until you pick an option and reply yes."


def merge_runs(old, new):
    """Reducer for `runs`: "reset" starts a new turn; lists are appended (parallel agents)."""
    if new == "reset":
        return []
    return (old or []) + (new or [])


class State(TypedDict, total=False):
    message: str
    user_id: int
    home_state: str
    t0: float
    route: str
    order_note: bool
    resolver_out: dict | None
    procurement: dict | None
    policy: dict | None
    order_out: dict | None
    home_warehouse_id: int | None
    plan_what: str | None
    dropped: dict | None        # the booking/cancel that was waiting for yes, dropped this turn
    reply: dict
    context: dict
    runs: Annotated[list, merge_runs]
    route_hint: str | None      # "product": the voice model already chose find_product_and_quote


def _is_order_request(message):
    return any(p.search(message) for p in ORDER_PATTERNS)


def without_order_words(message):
    """The message with order wording taken out, so only the product request reaches the Resolver."""
    text = ORDER_PHRASES.sub(" ", message)
    return " ".join(w for w in text.split() if normalize(w) == [] or normalize(w)[0] not in ORDER_ONLY).strip()


def _product_words_left(message, words_to_drop):
    toks = [t for t in normalize(message) if t not in words_to_drop and not t.isdigit()]
    return [t for t in toks if t not in YES | NO | QTY_WORDS and t not in ORDINALS]


class Supervisor:
    """Build once per app; call turn() for each message."""

    def __init__(self, repo, model, resolver, checkpointer=None):
        self.repo = repo
        self.model = model
        self.resolver = resolver
        self.procurement = Procurement(repo)
        self.policy = Policy(repo)
        self.order = Order(repo)
        self.planning = Planning(repo)
        self.graph = self._build().compile(checkpointer=checkpointer or InMemorySaver())

    # ------------------------------------------------------------------ public

    def turn(self, thread_id, message, user_id, home_state, home_warehouse_id=None, route_hint=None):
        """One officer message -> {"kind", "text", "choices", "resolution", "runs", "seconds"}.
        user_id and home_state must come from the signed-in session."""
        t0 = time.perf_counter()
        out = self.graph.invoke({"message": (message or "").strip()[:500], "user_id": user_id,
                                 "home_state": home_state, "home_warehouse_id": home_warehouse_id,
                                 "t0": t0, "runs": "reset", "route_hint": route_hint},
                                config={"configurable": {"thread_id": thread_id}})
        reply = dict(out["reply"])
        reply["runs"] = out.get("runs", [])
        reply["seconds"] = round(time.perf_counter() - t0, 2)
        return reply

    # ------------------------------------------------------------------ graph

    def _build(self):
        g = StateGraph(State)
        g.add_node("supervise", self._supervise)
        g.add_node("resolver", self._resolve)
        g.add_node("procurement", self._procure)
        g.add_node("policy", self._policy)
        g.add_node("policy_review", self._policy_review)
        g.add_node("order", self._order)
        g.add_node("planning", self._plan)
        g.add_node("compose", self._compose)
        g.add_edge(START, "supervise")
        g.add_conditional_edges("supervise",
                                lambda s: s["route"] if s["route"] in ("resolver", "order", "planning") else "compose",
                                ["resolver", "order", "planning", "compose"])
        g.add_edge("order", "compose")
        g.add_edge("planning", "compose")
        g.add_conditional_edges("resolver", self._after_resolver, ["procurement", "policy", "compose"])
        g.add_edge(["procurement", "policy"], "policy_review")
        g.add_edge("policy_review", "compose")
        g.add_edge("compose", END)
        return g

    @staticmethod
    def _run(s, agent, t_start, **extra):
        return [{"agent": agent, "start": round(t_start - s["t0"], 3),
                 "seconds": round(time.perf_counter() - t_start, 3), **extra}]

    # ---- supervise: pick a route

    def _resolver_stage(self, thread_id):
        try:
            snap = self.resolver.graph.get_state({"configurable": {"thread_id": thread_id}})
            return (snap.values or {}).get("stage") or "idle", snap.values or {}
        except Exception:
            return "idle", {}

    def _supervise(self, s, config):
        t = time.perf_counter()
        msg = s["message"]
        base = {"resolver_out": None, "procurement": None, "policy": None, "order_note": False, "order_out": None,
                "plan_what": None, "dropped": None}
        stage, rstate = self._resolver_stage(config["configurable"]["thread_id"])
        offered = len(rstate.get("candidates") or []) if stage == "choose_product" else len(rstate.get("packs") or [])

        thread_id = config["configurable"]["thread_id"]
        pending, last_key = self.order.pending(thread_id)

        def done(route, how, **kw):
            # A yes/no answers only the newest question: anything not for the Order agent drops
            # the booking or cancel that was waiting for yes, and the reply says so.
            dropped = self.order.drop_pending(thread_id) if pending and route != "order" else None
            return {**base, **kw, "route": route, "dropped": dropped,
                    "runs": self._run(s, "Supervisor", t, step="route", how=how)}

        if not msg:
            return done("help", "rule")
        toks = normalize(msg)
        yes_no = bool(toks) and len(toks) <= 4 and bool(set(toks) & (YES | NO))
        if pending and yes_no and not self._names_product(msg):
            return done("order", "rule: answer to the order question")
        if read_message(msg)[0]:
            return done("order", "rule: order wording")
        if _is_order_request(msg):
            if _product_words_left(msg, ORDER_WORDS):
                return done("resolver", "rule: order wording, product named", order_note=True,
                            message=without_order_words(msg))
            return done("order", "rule: order request")
        if yes_no and last_key and stage != "confirm_product":
            return done("order", "rule: yes after a booking")
        words = set(toks)
        if words & (AGED_WORDS | SHORT_WORDS) and not words - AGED_WORDS - SHORT_WORDS - PLAN_FILLER:
            return done("planning", "rule: planning words", plan_what="aged" if words & AGED_WORDS else "shortages")
        if stage in OPEN_STAGES and follow_up(msg, stage, offered)[0]:
            return done("resolver", "rule: follow-up")
        if re.fullmatch(r"\d{1,10}", msg):
            return done("resolver", "rule: number")
        toks = normalize(msg)
        if toks and set(toks) <= GREETING:
            return done("help", "rule: greeting")
        if s.get("route_hint") == "product":
            # Live call: the voice model chose the product tool, and voice_tools.message_for already sent
            # yes/no, booking, cancel and status words elsewhere. Skip the routing model (one round trip).
            return done("resolver", "voice tool: product")

        ctx = s.get("context") or {}
        context = ("nothing yet" if not ctx.get("product") else
                   f"the officer asked about {ctx['product']}" + (f"; quote status {ctx['status']}" if ctx.get("status") else ""))
        if stage in OPEN_STAGES and stage != "resolved":
            context += "; the assistant has just asked the officer a question about the product"
        route = None
        try:
            raw = self.model.invoke([SystemMessage(ROUTE.format(context=context)), HumanMessage(msg)]).content
            data = parse_json(raw if isinstance(raw, str) else str(raw)) or {}
            route = data.get("route") if data.get("route") in ("product", "order", "planning", "greeting",
                                                               "other") else None
        except Exception:
            route = None
        how = f"model: {route}" if route else "model failed: default to resolver"
        if route in ("other", "greeting", "order", "planning"):
            # Never refuse a message that names a product or a quantity with a unit.
            if quantity_before_unit(msg) or any(h.full for h in matcher.search(msg, self.repo.search_index(), limit=3)):
                return done("resolver", how + ", but the product search matched")
            return done({"other": "refuse_other", "greeting": "help", "order": "order", "planning": "planning"}[route],
                        how, plan_what="aged" if set(toks) & AGED_WORDS else "shortages")
        return done("resolver", how)

    @staticmethod
    def _names_product(msg):
        """True when a short yes/no message also carries other words, such as a product
        ("haan horliks 5 rs"): that is a new request, not an answer to the waiting question."""
        return bool(_product_words_left(msg, ORDER_WORDS | GREETING | YES_FILLER))

    # ---- agents

    def _plan(self, s):
        t = time.perf_counter()
        wid = s.get("home_warehouse_id")
        what = s.get("plan_what") or "shortages"
        try:
            report = self.planning.run(wid)
            text = Planning.chat_text(report, wid, what)
        except Exception:
            text = "Sorry, the planning data could not be read just now."
        out = {"kind": "planning", "text": text, "choices": [], "resolution": None,
               "links": [{"text": "Open the planning page", "href": "/planning"}]}
        return {"order_out": out, "runs": self._run(s, "Aged-stock" if what == "aged" else "Demand planning", t)}

    def _order(self, s, config):
        t = time.perf_counter()
        ctx = s.get("context") or {}
        thread_id = config["configurable"]["thread_id"]
        out = contextvars.Context().run(self.order.turn, thread_id, s["message"], s["user_id"], ctx.get("quote"))
        if self.order.pending(thread_id)[0]:
            self.resolver.drop_yes_no_question(thread_id)     # the booking/cancel is now the newest question
        return {"order_out": out, "runs": self._run(s, "Order", t)}

    def _resolve(self, s, config):
        t = time.perf_counter()
        # A fresh context so the resolver's own graph doesn't inherit this graph's run config.
        out = contextvars.Context().run(self.resolver.turn, config["configurable"]["thread_id"],
                                        s["message"], s["user_id"], s.get("home_warehouse_id"),
                                        s.get("route_hint") == "product")      # only a live call's tool sets this hint
        models = [x for x in out.get("trace", []) if x.get("step") in ("interpret", "rank")]
        return {"resolver_out": out,
                "runs": self._run(s, "Product Resolver", t, model_calls=len(models))}

    @staticmethod
    def _after_resolver(s):
        out = s.get("resolver_out") or {}
        return ["procurement", "policy"] if out.get("kind") == "resolved" else "compose"

    def _procure(self, s):
        t = time.perf_counter()
        res = self.procurement.run(s["user_id"], s["resolver_out"]["resolution"])
        extra = {"error": res["error"]} if res.get("error") else {}
        return {"procurement": res, "runs": self._run(s, "Procurement", t, **extra)}

    def _policy(self, s):
        t = time.perf_counter()
        extra = {}
        try:
            res = self.policy.check(s["resolver_out"]["resolution"])
        except Exception as e:              # settings unreadable: say so, never assume values
            res, extra = None, {"error": type(e).__name__}
        return {"policy": res, "runs": self._run(s, "Policy", t, step="check", **extra)}

    def _policy_review(self, s):
        t = time.perf_counter()
        res = s.get("policy")
        if res is not None:
            res = self.policy.review(res, s["procurement"], s.get("home_state"))
        return {"policy": res, "runs": self._run(s, "Policy", t, step="review")}

    # ---- compose: one reply, from fixed wording and agent text only

    def _compose(self, s):
        t = time.perf_counter()
        route = s["route"]
        ctx = dict(s.get("context") or {})
        if route == "help":
            reply = {"kind": "help", "text": HELP, "choices": [], "resolution": None}
        elif route == "refuse_other":
            reply = {"kind": "refused", "text": REFUSE_OTHER, "choices": [], "resolution": None}
        elif route in ("order", "planning"):
            reply = dict(s["order_out"])
            reply["card"] = cards.add_actions(reply.get("card"))
        else:
            r = s["resolver_out"]
            if r.get("kind") != "resolved":
                text = r["text"]
                reply = {"kind": r["kind"], "text": text, "choices": r.get("choices") or [], "resolution": None,
                         "card": cards.question(r)}
            else:
                proc, pol = s.get("procurement") or {}, s.get("policy")
                parts = [proc.get("text") or "Sorry, I couldn't get a quote for that."]
                if pol is not None and proc.get("status") != "error":
                    parts.append(Policy.text(pol))
                elif pol is None:
                    parts.append("Policy settings could not be read just now.")
                reply = {"kind": "quote", "text": "\n".join(p for p in parts if p), "choices": [],
                         "resolution": r["resolution"], "status": proc.get("status"),
                         "quote_id": proc.get("quote_id")}
                reply["card"] = cards.quote(proc, r["resolution"], Policy.text(pol) if pol is not None else None)
                hint = booking_hint(proc)
                if hint:
                    reply["text"] += "\n" + hint
                ctx.update(product=r["resolution"]["product"], status=proc.get("status"),
                           quote={k: proc.get(k) for k in ("quote_id", "status", "expires_at", "product", "sku_code",
                                                           "uom_code", "pcs_per_unit", "qty", "options", "split_parts",
                                                           # the Order agent needs these to show the delivered
                                                           # price (home delivery is Rs 0, not "not available")
                                                           "delivery_mode", "home_warehouse")}
                           if proc.get("quote_id") else None)
            if s.get("order_note"):
                reply["text"] = (ORDER_NOTE if reply["kind"] == "quote" else ORDER_NOTE_ASK) + "\n" + reply["text"]
        dropped = s.get("dropped")
        if dropped:
            note = DROPPED[dropped["kind"]].format(order_id=dropped.get("order_id"))
            reply["text"] = note + "\n" + reply["text"]
            reply["notice"] = {"code": dropped["kind"] + "_dropped", "text": note}
        return {"reply": reply, "context": ctx, "runs": self._run(s, "Supervisor", t, step="reply")}
