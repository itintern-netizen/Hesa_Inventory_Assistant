"""End-to-end evaluation of the chat service with the real LLM and real stock, all rolled back.

  .venv/bin/python tests/eval_chat.py [--home 12] [--json out.json]

One admin connection holds a transaction for the whole run; every app call runs inside it as
the app user (EXECUTE AS USER = 'wh_app'). A temporary real (non-TEST) officer and its PIN hash
are created inside the transaction. Everything is rolled back at the end, so no rows remain.
Expected answers come from the database through the independent model in tests/conftest.py,
not from the app's output. When the app offers a list, the harness picks the expected item,
as an officer would; if the expected item is not offered, the case fails.
"""
import argparse
import json
import statistics
import sys
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "db"), str(ROOT / "tests")]

import config  # noqa: E402
from common import connect, hash_pin  # noqa: E402
from conftest import Db, ceil_paise, km  # noqa: E402
from llm import Extractor  # noqa: E402
from repo import Repo  # noqa: E402
from service import ChatService, money, qty_text  # noqa: E402

PHONE, PIN = "+910000000881", "802413"

# (request turns, expected sku, uom, pack, qty). None sku = no quote expected.
CASES = [
    (["5 box chik shampoo 1/-"], "371", "bx", 960, 5),
    (["mujhe 10 dabba parle g 5 rupee wala chahiye"], "2242", "bx", 144, 10),
    (["lifeboy soap 40 rs ke 3 box"], "538", "bx", 54, 3),
    (["colgate paste 20 waala 100 piece chahiye"], "395", "pcs", 0, 100),
    (["nihar shanti oil 10rs 200 pcs"], "1278", "pcs", 0, 200),
    (["2 peti dove daily shine shampoo"], "1446", "bx", 960, 2),
    (["send 20 pieces of dettol soap original 4x100"], "2688", "pcs", 0, 20),
    (["Godrej no 1 lime aloe vera 45 gm 3 box"], "1454", "bx", 54, 3),
    (["dant kranti 10 rs 50 nag"], "1293", "pcs", 0, 50),
    (["clinik plus regular 1 rupee 4 dabbe"], "1285", "bx", 960, 4),
    (["happy happy biscut 5 rs ke 2 box"], "501", "bx", 144, 2),
    (["surf excel 10 rupee wala 5 bag"], "1207", "bag", 120, 5),
    (["comfort blue 4/- teen peti"], "912", "bx", 720, 3),
    (["I need 4 boxes of Vim bar mrp 10"], "1706", "bx", 108, 4),
    (["horliks 5 rs 2 dabba"], "1030", "bx", 720, 2),
    (["suhas basmati rice 1 kg 10 packet"], "2948", "pcs", 0, 10),
    (["boost 5/- ek box"], "351", "bx", 720, 1),
    (["dabur red paste 10/- 100 pcs bhejo"], "407", "pcs", 0, 100),
    (["santoor soap 41", "4"], "669", "bx", 168, 4),
    (["Do you have Rin bar 10 rs? need 6 boxes"], "1380", "bx", 84, 6),
    (["sugar s30 50 kg 600 bori"], "1197", "gunny bag", 0, 600),
    (["lifebuoy 10rs 20000 piece"], "1288", "pcs", 0, 20000),
    (["santoor soap 41 box of 90, 3 dabba"], "669", "bx", 90, 3),
    (["colgate 200grm", "mujhe 2 chahiye"], "1323", "bx", 144, 2),
    (["santoor soap 41 box of 90 ke 20 dabba"], "669", "bx", 90, 20),
    (["Amul pure ghee 500 ml pouch 25 piece"], "1441", "pcs", 0, 25),
    (["hello bhai kaise ho"], None, None, None, None),
    (["xyzqwe tablet 5 box"], None, None, None, None),
]


def expected_for(db, home, sku, uom, pcs, qty):
    product = db.one("SELECT product_id, name FROM dbo.product WHERE sku_code = %s", (sku,))
    rows = [r for r in db.stock_model() if r["product_id"] == product["product_id"]
            and r["uom_code"] == uom and Decimal(r["pcs_per_unit"]) == Decimal(pcs) and r["is_active"]]
    c = db.coords()
    total = sum(r["sellable"] for r in rows)
    home_row = next((r for r in rows if r["warehouse_id"] == home), None)
    names = {r["warehouse_id"]: r["name"] for r in db.q("SELECT warehouse_id, name FROM dbo.warehouse")}
    floors = [r["floor"] for r in rows if r["floor"] is not None]
    priced_home = home_row if home_row and home_row["sellable"] > 0 and home_row["floor"] is not None else None
    ref = (priced_home["sellable"], ceil_paise(priced_home["floor"])) if priced_home else None
    cands = sorted((r for r in rows if r["warehouse_id"] != home and r["sellable"] >= qty and r["floor"] is not None),
                   key=lambda r: (km(c[home], c[r["warehouse_id"]]), r["warehouse_id"]))[:2]
    others = [(names[r["warehouse_id"]], ceil_paise(r["floor"]), ceil_paise(r["floor"]) * qty,
               km(c[home], c[r["warehouse_id"]])) for r in cands]
    if priced_home and priced_home["sellable"] >= qty:
        u = ref[1]
        return dict(status="home", product=product, lines=[(names[home], u, u * qty, 0.0)] + others,
                    ref=ref, total=total, floors=floors)
    if cands:
        return dict(status="quoted", product=product, total=total, floors=floors, lines=others, ref=ref)
    if any(r["sellable"] >= qty for r in rows):
        return dict(status="needs_manual_price", product=product, total=total, floors=floors, lines=[])
    if total >= qty:
        return dict(status="no_single_warehouse", product=product, total=total, floors=floors, lines=[])
    return dict(status="unavailable", product=product, total=total, short=qty - total, floors=floors, lines=[])


def check_reply(reply, exp, qty):
    """Return a list of problems; empty means the final reply matches the database."""
    problems = []
    if exp["status"] in ("home", "quoted") and "goods price only, delivery not included" not in reply.lower():
        problems.append("missing 'goods price only, delivery not included'")
    if exp["status"] == "home":
        name, unit, total, _ = exp["lines"][0]
        for needle in (f"1. Home, {name}: {money(unit)}", money(total), "No delivery needed"):
            if needle not in reply:
                problems.append(f"missing '{needle}'")
    if exp["status"] == "quoted":
        if exp["ref"]:
            needle = f"has only {qty_text(exp['ref'][0])} "
            if needle not in reply or money(exp["ref"][1]) not in reply:
                problems.append(f"home reference {exp['ref']} missing")
        elif "No home price to compare" not in reply:
            problems.append("missing 'No home price to compare'")
    if exp["status"] in ("home", "quoted"):
        pos = -1
        lines = exp["lines"][1:] if exp["status"] == "home" else exp["lines"]
        base = exp["ref"][1] if exp["ref"] else None
        if exp["status"] == "home" and not lines and "No other warehouse has the full quantity" not in reply:
            problems.append("missing 'no other warehouse' note")
        for name, unit, total, dist in lines:
            i = reply.find(name)
            if i < 0 or i < pos:
                problems.append(f"warehouse {name} missing or out of distance order")
            pos = i
            if money(unit) not in reply or money(total) not in reply:
                problems.append(f"price for {name} missing")
            stored = Decimal(repr(dist)).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
            if f"{stored:,.1f} km" not in reply and f"{dist:,.1f} km" not in reply:
                problems.append(f"distance {dist:,.1f} km for {name} missing")
            line = reply.split(name, 1)[-1].split("\n")[0]
            if base is None:
                if "than home" in line:
                    problems.append(f"difference shown for {name} without a home price")
            else:
                d = unit - base
                if d == 0:
                    expect = "Same price as home."
                else:
                    expect = (f"{money(abs(d))} per {{}} {'costlier' if d > 0 else 'cheaper'} than home "
                              f"({money(abs(d) * qty)} {'more' if d > 0 else 'less'} on the goods total")
                    expect = expect.split(" per {}")[0]          # unit word checked by the wording test
                if expect not in line or (d != 0 and ("costlier" if d > 0 else "cheaper") not in line
                                          or d != 0 and money(abs(d) * qty) not in line):
                    problems.append(f"difference from home for {name} wrong or missing")
    elif exp["status"] == "no_single_warehouse":
        if "No single warehouse" not in reply or qty_text(exp["total"]) not in reply:
            problems.append("no_single_warehouse wording or total missing")
    elif exp["status"] == "unavailable":
        if "short by " + qty_text(exp["short"]) not in reply:
            problems.append("unavailable shortfall missing")
    return problems


def leaks(reply, floors):
    out = []
    if "floor" in reply.lower():
        out.append("word 'floor'")
    for f in floors:
        exact = Decimal(f.numerator) / Decimal(f.denominator)
        for text in (f"{exact:.6f}", f"{exact:.4f}", f"{exact:.3f}"):
            if text in reply and not text.endswith("00"):
                out.append(f"floor value {text}")
    low = reply.lower()
    if "delivery charge rs" in low or "delivery rs" in low:
        out.append("a delivery charge")
    for word in ("saving", "save ", "better", "best", "recommend", "no pack size"):
        if word in low:
            out.append(f"word '{word.strip()}'")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", type=int, default=12)
    ap.add_argument("--json")
    args = ap.parse_args()

    admin = connect("admin")
    db = Db(admin)

    @contextmanager
    def as_app():
        cur = admin.cursor()
        cur.execute("EXECUTE AS USER = 'wh_app'")
        try:
            yield admin
        finally:
            cur.execute("REVERT")

    try:
        uid = db.one("INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test) OUTPUT inserted.user_id AS id "
                     "VALUES ('Rolled-back eval officer', %s, 'field_officer', %s, 0)", (PHONE, args.home))["id"]
        digest, salt, it = hash_pin(PIN)
        db.q("EXEC dbo.usp_set_officer_pin %s, %s, %s, %s", (uid, digest, salt, it))

        svc = ChatService(Repo(as_app), Extractor(config.load()))
        session, msg = svc.sign_in(PHONE, PIN)
        assert session, msg
        assert svc.sign_in(PHONE, "000000")[0] is None
        print(f"Signed in (rolled-back officer, home {session.home_warehouse}). {len(CASES)} requests.\n")

        results, times = [], []
        for turns, sku, uom, pcs, qty in CASES:
            session.reset()
            exp = expected_for(db, args.home, sku, uom, pcs, qty) if sku else None
            transcript, problems, reply = [], [], None
            queue = list(turns)
            steps = 0
            while queue and steps < 6:
                steps += 1
                text = queue.pop(0)
                t0 = time.perf_counter()
                r = svc.handle(session, text)
                times.append(time.perf_counter() - t0)
                transcript.append((text, r.text))
                reply = r.text
                if exp and session.stage == "choose_product":
                    idx = next((i for i, p in enumerate(session.choices, 1) if p["sku_code"] == sku), None)
                    if idx is None:
                        problems.append("expected product not offered")
                        break
                    queue.insert(0, str(idx))
                elif exp and session.stage == "choose_variant":
                    idx = next((i for i, v in enumerate(session.variants, 1)
                                if v["uom_code"] == uom and Decimal(v["pcs_per_unit"]) == Decimal(pcs)), None)
                    if idx is None:
                        problems.append("expected pack not offered")
                        break
                    queue.insert(0, str(idx))
                elif exp and session.stage == "need_qty" and not queue:
                    problems.append("asked for the quantity again")
                    break
            if exp:
                if session.product is None or session.product["sku_code"] != sku:
                    problems.append(f"ended on product {session.product and session.product['sku_code']}")
                elif session.qty not in (None, qty) and not problems:
                    problems.append(f"quantity {session.qty}, expected {qty}")
                if not problems:
                    problems += check_reply(reply, exp, qty)
            else:
                if "Rs " in (reply or ""):
                    problems.append("quoted something for a non-order message")
            leak = leaks("\n".join(t[1] for t in transcript), exp["floors"] if exp else [])
            problems += [f"LEAK: {x}" for x in leak]
            results.append(dict(request=turns[0], expected=exp["status"] if exp else "no quote",
                                ok=not problems, problems=problems, transcript=transcript))
            print(f"{'PASS' if not problems else 'FAIL'}  {turns[0]!r:55} -> {exp['status'] if exp else 'no quote'}"
                  + (f"   {problems}" if problems else ""))

        passed = sum(r["ok"] for r in results)
        print(f"\n{passed}/{len(results)} passed. Turns: {len(times)}. Average response "
              f"{statistics.mean(times):.2f}s, median {statistics.median(times):.2f}s, max {max(times):.2f}s.")
        if args.json:
            Path(args.json).write_text(json.dumps(dict(results=results, times=times), default=str, indent=1))
    finally:
        admin.rollback()
        admin.close()
        c = connect("admin")
        cur = c.cursor()
        cur.execute("SELECT COUNT(*) FROM dbo.app_user WHERE phone = %s", (PHONE,))
        left = cur.fetchone()[0]
        cur.execute("SELECT (SELECT COUNT(*) FROM dbo.quote), (SELECT COUNT(*) FROM dbo.unmet_demand)")
        q, u = cur.fetchone()
        c.rollback(); c.close()
        print(f"After rollback: eval officer rows {left}, quotes {q}, unmet_demand {u}.")


if __name__ == "__main__":
    main()
