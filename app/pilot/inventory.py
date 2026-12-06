"""Pilot stock and order logic. All stock numbers, quote ids and order ids come from here (code and
SQLite), never from a model.

  search_sku_and_stock(query, quantity)
      LOGIC_MODEL cleans the noisy query (structured JSON) -> EMBED_MODEL finds the closest SKUs ->
      code checks all 3 warehouses and suggests the nearest that has the full quantity, or a split.
      An uncertain match returns up to 3 options and no quote. A clear match with a quantity returns
      a quote id valid 15 minutes.
  place_confirmed_order(sku, quantity, warehouse_id)
      Only against a matching, current quote of this conversation, after the agent read it back and
      the caller said yes in a LATER turn (Conversation.gate). Stock is deducted in one transaction;
      a split is all-or-nothing; stock never goes negative; one order per quote.
  get_order_status(order_id)
"""
import datetime as dt
import json
import re
import secrets
import sqlite3

import config
import gemini
from pilot import db, embeddings
from pilot.broadcast import hub

QUOTE_MINUTES = 15
MIN_SCORE = 0.62          # embedding cosine below this: not sure enough (tunable here)
MIN_MARGIN = 0.04         # best must beat the second by this much
LEXICAL_MIN = 0.55

CLEAN_PROMPT = """You clean up what a warehouse caller said on a noisy outdoor phone call (Hindi, English,
Telugu, or a mix; may be transliterated, misheard or contain filler words) into a product search.
Return JSON only. Rules:
- "product": the product words only, in English or common Indian product words (e.g. "toor dal 1 kg",
  "sunflower oil 1 litre pouch", "sona masoori rice 25 kg"). Keep brand and pack size if said. Do not add
  a brand, size or product that was not said.
- "quantity": the number of units/packs/bags asked for, as an integer, only if clearly said
  (e.g. "teen bori" -> 3, "padi" (Telugu ten) -> 10, "pachas" -> 50); otherwise null. Never guess.
- "unclear": true if the words are too garbled to know the product."""

CLEAN_SCHEMA = {"type": "object", "properties": {
    "product": {"type": "string"}, "quantity": {"type": ["integer", "null"]}, "unclear": {"type": "boolean"}},
    "required": ["product", "quantity", "unclear"]}


def clean_query(text):
    """-> {"product", "quantity", "unclear", "cleaned_by"}. Falls back to the raw words."""
    try:
        from google.genai import types
        resp = gemini.client().models.generate_content(
            model=config.gemini().logic_model, contents=text[:300],
            config=types.GenerateContentConfig(system_instruction=CLEAN_PROMPT,
                                               response_mime_type="application/json",
                                               response_json_schema=CLEAN_SCHEMA))
        data = json.loads(resp.text or "{}")
        product = " ".join(str(data.get("product") or "").split())[:120]
        qty = data.get("quantity")
        qty = qty if isinstance(qty, int) and 0 < qty < 100000 else None
        return {"product": product or text, "quantity": qty, "unclear": bool(data.get("unclear")),
                "cleaned_by": "logic_model"}
    except Exception:
        return {"product": text, "quantity": None, "unclear": False, "cleaned_by": "none"}


# ---------------------------------------------------------------- reading

def warehouses(con):
    return {r["warehouse_id"]: dict(r) for r in con.execute("SELECT warehouse_id, name, area FROM warehouse")}


def distances(con, home):
    return {r["to_id"]: r["km"] for r in con.execute("SELECT to_id, km FROM distance WHERE from_id = ?", (home,))}


def stock_rows(con, sku):
    return {r["warehouse_id"]: r["qty"] for r in con.execute("SELECT warehouse_id, qty FROM stock WHERE sku = ?",
                                                             (sku,))}


def snapshot():
    """Everything the dashboard shows. Demo data only."""
    con = db.connect()
    try:
        whs = warehouses(con)
        skus = [dict(r) for r in con.execute("SELECT sku, name, pack, unit, low_level FROM sku ORDER BY category, name")]
        stock = {}
        for r in con.execute("SELECT warehouse_id, sku, qty FROM stock"):
            stock.setdefault(r["sku"], {})[r["warehouse_id"]] = r["qty"]
        orders = [order_view(con, r["order_id"]) for r in
                  con.execute("SELECT order_id FROM orders ORDER BY order_id DESC LIMIT 25")]
        label = con.execute("SELECT value FROM meta WHERE key = 'label'").fetchone()
        return {"label": label["value"] if label else "DEMO DATA", "warehouses": list(whs.values()),
                "skus": [{**s, "stock": stock.get(s["sku"], {})} for s in skus], "orders": orders}
    finally:
        con.close()


def order_view(con, order_id):
    o = con.execute("SELECT o.*, s.name, s.pack, s.unit FROM orders o JOIN sku s ON s.sku = o.sku "
                    "WHERE o.order_id = ?", (order_id,)).fetchone()
    if not o:
        return None
    whs = warehouses(con)
    lines = [{"warehouse_id": r["warehouse_id"], "warehouse": whs[r["warehouse_id"]]["name"], "qty": r["qty"]}
             for r in con.execute("SELECT warehouse_id, qty FROM order_line WHERE order_id = ? ORDER BY qty DESC",
                                  (order_id,))]
    return {"order_id": o["order_code"], "status": o["status"], "sku": o["sku"], "product": o["name"],
            "pack": o["pack"], "unit": o["unit"], "quantity": o["qty"], "kind": o["kind"], "lines": lines,
            "created_at": o["created_at"], "channel": o["channel"]}


# ---------------------------------------------------------------- planning

def plan(con, sku, qty, home):
    """Options from code: every warehouse with the full quantity, nearest first; else a split from
    the nearest warehouses (all-or-nothing) if the total covers it."""
    whs, km, stock = warehouses(con), distances(con, home), stock_rows(con, sku)
    order = sorted(whs, key=lambda w: (km.get(w, 9e9), w))
    singles = [{"warehouse_id": w, "warehouse": whs[w]["name"], "distance_km": km[w], "available": stock.get(w, 0),
                "is_home": w == home} for w in order if stock.get(w, 0) >= qty]
    split = None
    total = sum(stock.get(w, 0) for w in order)
    if not singles and total >= qty:
        left, parts = qty, []
        for w in order:
            take = min(left, stock.get(w, 0))
            if take > 0:
                parts.append({"warehouse_id": w, "warehouse": whs[w]["name"], "distance_km": km[w], "qty": take})
                left -= take
            if left == 0:
                break
        split = {"parts": parts}
    return {"home": {"warehouse_id": home, "name": whs[home]["name"]},
            "stock": [{"warehouse_id": w, "warehouse": whs[w]["name"], "distance_km": km[w], "available": stock.get(w, 0)}
                      for w in order],
            "total_available": total, "options": singles, "recommended": singles[0]["warehouse_id"] if singles
            else ("SPLIT" if split else None), "split": split}


# ---------------------------------------------------------------- tools

def search_sku_and_stock(conversation, query, quantity=None):
    query = " ".join(str(query or "").split())[:300]
    if not query:
        return {"status": "need_product", "say": "Ask the caller which product they need."}
    cleaned = clean_query(query)
    if cleaned["unclear"]:
        return {"status": "unclear", "heard": query,
                "say": "The words were not clear. Ask the caller to repeat the product name slowly."}
    qty = quantity if isinstance(quantity, int) and quantity > 0 else None
    if qty is None and isinstance(quantity, float) and quantity.is_integer() and quantity > 0:
        qty = int(quantity)
    if qty is None:
        qty = cleaned["quantity"]
    method, hits = embeddings.search(cleaned["product"], limit=3)
    if not hits:
        return {"status": "not_found", "say": "No product matched. Ask the caller to say the product again."}
    best = hits[0][0]
    second = hits[1][0] if len(hits) > 1 else 0.0
    sure = (method == "exact" or (method == "embedding" and best >= MIN_SCORE and best - second >= MIN_MARGIN)
            or (method == "lexical" and best >= LEXICAL_MIN and best - second >= 0.1))
    con = db.connect()
    try:
        if not sure:
            return {"status": "uncertain", "match_method": method, "cleaned_query": cleaned["product"],
                    "options": [{"sku": r["sku"], "product": r["name"], "pack": r["pack"],
                                 "total_available": sum(stock_rows(con, r["sku"]).values())} for _, r in hits[:3]],
                    "say": ("Not sure which product. Read these options to the caller (name and pack) and ask "
                            "which one; then search again with the chosen SKU code.")}
        r = hits[0][1]
        base = {"sku": r["sku"], "product": r["name"], "pack": r["pack"], "unit": r["unit"],
                "match_method": method, "cleaned_query": cleaned["product"]}
        if qty is None:
            p = plan(con, r["sku"], 1, conversation.home)
            return {**base, "status": "need_quantity", "stock": p["stock"],
                    "say": "Ask the caller how many they need. Do not guess the quantity."}
        p = plan(con, r["sku"], qty, conversation.home)
        if not p["options"] and not p["split"]:
            return {**base, "status": "not_enough_stock", "quantity": qty, "stock": p["stock"],
                    "total_available": p["total_available"],
                    "say": (f"Not enough stock in all three warehouses together ({p['total_available']} {r['unit']}). "
                            "Tell the caller the available amount and ask if they want a smaller quantity.")}
        now = db.now()
        quote_id = "Q-" + secrets.token_hex(3).upper()
        expires = now + dt.timedelta(minutes=QUOTE_MINUTES)
        con.execute("INSERT INTO quote VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (quote_id, conversation.id, r["sku"], qty, conversation.home, json.dumps(p), db.iso(now),
                     db.iso(expires)))
        conversation.quote_made(quote_id)
        return {**base, "status": "quoted", "quote_id": quote_id, "quantity": qty, "expires_at": db.iso(expires),
                "valid_minutes": QUOTE_MINUTES, "home_warehouse": p["home"]["name"], "stock": p["stock"],
                "options": p["options"], "recommended_warehouse_id": p["recommended"], "split": p["split"],
                "say": ("Tell the caller the stock and the suggested warehouse (or the split). Before ordering, read "
                        "back SKU/product, quantity and warehouse, and wait for a clear yes in their next turn.")}
    finally:
        con.close()


def place_confirmed_order(conversation, sku, quantity, warehouse_id, channel):
    sku = str(sku or "").strip().upper()
    wid = str(warehouse_id or "").strip().upper()
    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        return {"status": "refused", "say": "Quantity is missing. Ask the caller."}
    con = db.connect()
    try:
        whs = warehouses(con)
        if wid not in whs and wid != "SPLIT":
            return {"status": "refused", "say": "Unknown warehouse. Use a warehouse_id from the quote, or SPLIT."}
        now_s = db.iso(db.now())
        q = con.execute("SELECT * FROM quote WHERE conversation_id = ? AND sku = ? AND qty = ? "
                        "ORDER BY created_at DESC LIMIT 1", (conversation.id, sku, qty)).fetchone()
        if not q:
            return {"status": "refused", "say": ("No matching quote for this SKU and quantity in this call. Search "
                                                 "again, read it back, and get a yes.")}
        existing = con.execute("SELECT order_id FROM orders WHERE quote_id = ?", (q["quote_id"],)).fetchone()
        if existing:
            return {"status": "already_placed", "order": order_view(con, existing["order_id"]),
                    "say": "This order was already placed; no new order was made. Give the caller the same Order ID."}
        if q["expires_at"] <= now_s:
            return {"status": "refused", "say": "The quote has expired (15 minutes). Search again for a fresh quote."}
        p = json.loads(q["plan_json"])
        if wid == "SPLIT":
            if not p.get("split"):
                return {"status": "refused", "say": "This quote has no split. Use a warehouse from the options."}
            lines = [(x["warehouse_id"], x["qty"]) for x in p["split"]["parts"]]
        else:
            if wid not in {o["warehouse_id"] for o in p["options"]}:
                return {"status": "refused", "say": "That warehouse is not an option in the quote."}
            lines = [(wid, qty)]
        why = conversation.gate(q["quote_id"])
        if why:
            return {"status": "refused", "say": why}
        # One transaction: every line or none. qty >= ? in the UPDATE plus CHECK (qty >= 0) keep stock >= 0.
        con.execute("BEGIN IMMEDIATE")
        try:
            for w, n in lines:
                cur = con.execute("UPDATE stock SET qty = qty - ?, updated_at = ? WHERE warehouse_id = ? AND sku = ? "
                                  "AND qty >= ?", (n, now_s, w, sku, n))
                if cur.rowcount != 1:
                    con.execute("ROLLBACK")
                    return {"status": "stock_changed", "say": (f"Stock at {whs[w]['name']} changed and is no longer "
                                                               "enough. Nothing was ordered. Search again.")}
            cur = con.execute("INSERT INTO orders (quote_id, sku, qty, kind, channel, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                              (q["quote_id"], sku, qty, "split" if wid == "SPLIT" else "single", channel, now_s))
            oid = cur.lastrowid
            con.execute("UPDATE orders SET order_code = ? WHERE order_id = ?", (f"PO-{1000 + oid}", oid))
            for w, n in lines:
                con.execute("INSERT INTO order_line VALUES (?, ?, ?)", (oid, w, n))
            con.execute("COMMIT")
        except sqlite3.IntegrityError:
            con.execute("ROLLBACK")
            existing = con.execute("SELECT order_id FROM orders WHERE quote_id = ?", (q["quote_id"],)).fetchone()
            if existing:
                return {"status": "already_placed", "order": order_view(con, existing["order_id"]),
                        "say": "This order was already placed; no new order was made."}
            return {"status": "error", "say": "The order could not be saved. Nothing was ordered."}
        except Exception:
            con.execute("ROLLBACK")
            raise
        order = order_view(con, oid)
        conversation.order_placed(q["quote_id"])
        hub.publish({"type": "order", "order": order, "stock": {sku: stock_rows(con, sku)}})
        return {"status": "placed", "order": order,
                "say": f"Order placed. Tell the caller the Order ID {order['order_id']} exactly as given."}
    finally:
        con.close()


def get_order_status(order_id):
    m = re.search(r"(\d+)", str(order_id or ""))
    if not m:
        return {"status": "refused", "say": "Ask the caller for the Order ID, for example PO-1001."}
    n = int(m.group(1))
    n = n - 1000 if n > 1000 else n
    con = db.connect()
    try:
        o = order_view(con, n)
        if not o:
            return {"status": "not_found", "say": "No order with that ID. Ask the caller to repeat it."}
        return {"status": "found", "order": o}
    finally:
        con.close()
