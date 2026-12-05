"""Evaluate agent 1 (Product Resolver) against real products, for one or more models.

  .venv/bin/python tests/eval_resolver.py [--models qwen2.5-coder:3b,qwen2.5-coder:7b,gemma4:e2b] [--json out.json]

Models come from app/models.py with the configured provider; only the model name is swapped.
Read-only: the resolver only reads the product index and packs (no quotes are made here).

When the agent asks, the harness answers as an officer would:
  list of products/packs -> picks the expected one by its position, in varied wording
                            ("2", "the second one", "doosra wala", "option 2");
  "Did you mean X?"      -> "haan" if X is the expected product, else "nahi" (and the case fails);
  "How many?"            -> the case's quantity.
A case fails if the expected product or pack is never offered, a wrong product is resolved,
it resolves when it should ask, or it has not resolved within 6 turns.
"""
import argparse
import json
import statistics
import sys
import time
import warnings
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "db")]
warnings.filterwarnings("ignore")

import config  # noqa: E402
from agents.product_resolver import ProductResolver  # noqa: E402
from models import make_chat_model  # noqa: E402
from repo import Repo  # noqa: E402

OFFICER = 29          # Anand, home GJ-Dahod: only used to show home stock in pack lists
PICK_STYLES = ["{n}", "the {en} one", "{hi} wala", "option {n}"]
EN = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth"}
HI = {1: "pehla", 2: "doosra", 3: "teesra", 4: "chautha", 5: "paanchva", 6: "sixth"}

# (turns, expected) — expected = (sku, uom, pack, qty) or "ask" (must not resolve) or "not_found".
CASES = [
    (["5 box chik shampoo 1/-"], ("371", "bx", 960, 5)),
    (["mujhe 10 dabba parle g 5 rupee wala chahiye"], ("2242", "bx", 144, 10)),
    (["lifeboy soap 40 rs ke 3 box"], ("538", "bx", 54, 3)),
    (["colgate paste 20 waala 100 piece chahiye"], ("395", "pcs", 0, 100)),
    (["nihar shanti oil 10rs 200 pcs"], ("1278", "pcs", 0, 200)),
    (["2 peti dove daily shine shampoo"], ("1446", "bx", 960, 2)),
    (["send 20 pieces of dettol soap original 4x100"], ("2688", "pcs", 0, 20)),
    (["Godrej no 1 lime aloe vera 45 gm 3 box"], ("1454", "bx", 54, 3)),
    (["dant kranti 10 rs 50 nag"], ("1293", "pcs", 0, 50)),
    (["clinik plus regular 1 rupee 4 dabbe"], ("1285", "bx", 960, 4)),
    (["happy happy biscut 5 rs ke 2 box"], ("501", "bx", 144, 2)),
    (["surf excel 10 rupee wala 5 bag"], ("1207", "bag", 120, 5)),
    (["comfort blue 4/- teen peti"], ("912", "bx", 720, 3)),
    (["I need 4 boxes of Vim bar mrp 10"], ("1706", "bx", 108, 4)),
    (["horliks 5 rs 2 dabba"], ("1030", "bx", 720, 2)),
    (["suhas basmati rice 1 kg 10 packet"], ("2948", "pcs", 0, 10)),
    (["boost 5/- ek box"], ("351", "bx", 720, 1)),
    (["dabur red paste 10/- 100 pcs bhejo"], ("407", "pcs", 0, 100)),
    (["santoor soap 41"], ("669", "bx", 168, 4)),
    (["Do you have Rin bar 10 rs? need 6 boxes"], ("1380", "bx", 84, 6)),
    (["sugar s30 50 kg 600 bori"], ("1197", "gunny bag", 0, 600)),
    (["lifebuoy 10rs 20000 piece"], ("1288", "pcs", 0, 20000)),
    (["santoor soap 41 box of 90, 3 dabba"], ("669", "bx", 90, 3)),
    (["colgate 200grm", "mujhe 2 chahiye"], ("1323", "bx", 144, 2)),
    (["2 box Horlicks 5/-", "make it 10"], ("1030", "bx", 720, 10)),
    (["amul pure ghee 500 ml pouch 3 piece", "20 kar do"], ("1441", "pcs", 0, 20)),
    (["1030", "3"], ("1030", "bx", 720, 3)),
    (["ek peti boost 5 rupaye wala"], ("351", "bx", 720, 1)),
    (["parachute coconut oil 175 ml 115 mrp 2 piece"], ("1127", "pcs", 0, 2)),
    (["ruchi coriander powdr 100 gm 2 pieces"], ("3178", "pcs", 0, 2)),
    (["bahut badiya atta 500 gm 2 bag"], ("1524", "bag", 50, 2)),
    (["rin detergent powder 10rs do box"], ("2925", "bx", 60, 2)),
    (["lux"], "ask"),
    (["soap chahiye 5 box"], "ask"),
    (["horliks 5 rs 2 dabba", "nahi"], "ask"),
    (["xyzqwe tablet 5 box"], "not_found"),
]


def _qty_in(message, qty):
    from text import NUMBER_WORDS, normalize
    return any(t == str(qty) or NUMBER_WORDS.get(t) == qty for t in normalize(message))


def state_of(agent, thread):
    return agent.graph.get_state({"configurable": {"thread_id": thread}}).values


def drive(agent, thread, turns, expected, style_seed=0, user_id=OFFICER, turn_fn=None):
    """Run one case. Returns (ok, problems, transcript, seconds_per_turn)."""
    turn_fn = turn_fn or (lambda text: agent.turn(thread, text, user_id))
    queue, transcript, times, problems = list(turns), [], [], []
    picks = 0
    out = None
    while queue and len(transcript) < 6:
        text = queue.pop(0)
        t0 = time.perf_counter()
        out = turn_fn(text)
        times.append(time.perf_counter() - t0)
        transcript.append((text, out["text"] if isinstance(out, dict) else out.text))
        kind = out["kind"] if isinstance(out, dict) else None
        st = state_of(agent, thread)
        stage = st.get("stage")
        if kind == "resolved" or (kind is None and st.get("stage") == "resolved"):
            continue
        if not isinstance(expected, tuple) or queue:
            continue
        sku, uom, pcs, qty = expected
        if stage == "choose_product":
            pos = next((i for i, c in enumerate(st["candidates"], 1) if c["sku_code"] == sku), None)
            if pos is None:
                problems.append("expected product not offered")
                break
            queue.append(PICK_STYLES[(style_seed + picks) % 4].format(n=pos, en=EN.get(pos, pos), hi=HI.get(pos, pos)))
            picks += 1
        elif stage == "confirm_product":
            if st["candidates"][0]["sku_code"] == sku:
                queue.append("haan")
            else:
                problems.append(f"suggested {st['candidates'][0]['sku_code']} instead")
                break
        elif stage == "choose_pack":
            pos = next((i for i, p in enumerate(st["packs"], 1)
                        if p["uom_code"] == uom and Decimal(p["pcs_per_unit"]) == Decimal(pcs)), None)
            if pos is None:
                problems.append("expected pack not offered")
                break
            queue.append(PICK_STYLES[(style_seed + picks) % 4].format(n=pos, en=EN.get(pos, pos), hi=HI.get(pos, pos)))
            picks += 1
        elif stage == "need_qty":
            queue.append(str(qty))
    st = state_of(agent, thread)
    if isinstance(expected, tuple):
        sku, uom, pcs, qty = expected
        if not problems:
            if st.get("stage") != "resolved":
                problems.append(f"not resolved (stage {st.get('stage')})")
            else:
                got = (st["product"]["sku_code"], st["pack"]["uom_code"], Decimal(st["pack"]["pcs_per_unit"]), st["qty"])
                if got != (sku, uom, Decimal(pcs), qty):
                    problems.append(f"resolved {got}, expected {(sku, uom, pcs, qty)}")
    elif expected == "ask":
        if st.get("stage") == "resolved":
            problems.append(f"resolved {st['product']['sku_code']} when it should have asked")
    elif expected == "not_found":
        if not out or out["kind"] != "not_found":
            problems.append(f"expected not_found, got {out and out['kind']}")
    return not problems, problems, transcript, times


def run_model(model_name, repo):
    settings = config.load().with_model(model_name)
    agent = ProductResolver(repo, make_chat_model(settings, json_output=True))
    agent.turn("warmup", "lux soap 2 box", OFFICER)            # load the model; not timed
    results, times, model_times = [], [], []
    m = {"interpret_calls": 0, "interpret_json": 0, "qty_cases": 0, "qty_right": 0,
         "rank_calls": 0, "rank_json": 0, "rank_cases": 0, "rank_top_right": 0, "failures": 0}
    for i, (turns, expected) in enumerate(CASES):
        thread = f"{model_name}-{i}"
        traces = []

        def turn(text, thread=thread, traces=traces):
            out = agent.turn(thread, text, OFFICER)
            traces.append(out["trace"])
            return out
        ok, problems, transcript, t = drive(agent, thread, turns, expected, style_seed=i, turn_fn=turn)
        times += t
        for n, tr in enumerate(traces):
            for step in tr:
                if step["step"] in ("interpret", "rank") and "seconds" in step:
                    model_times.append(step["seconds"])
                    m["failures"] += not step.get("ok", True)
                if step["step"] == "interpret_checked":
                    m["interpret_calls"] += 1
                    m["interpret_json"] += bool(step["model_json"])
                    if n == 0 and isinstance(expected, tuple) and _qty_in(turns[0], expected[3]):
                        m["qty_cases"] += 1
                        m["qty_right"] += step["model_quantity"] == expected[3]
                if step["step"] == "rank_checked":
                    m["rank_calls"] += 1
                    m["rank_json"] += bool(step["model_json"])
                    if isinstance(expected, tuple) and expected[0] in step["candidate_skus"]:
                        m["rank_cases"] += 1
                        m["rank_top_right"] += step["model_top_sku"] == expected[0]
        results.append({"request": " / ".join(turns), "expected": expected if isinstance(expected, str) else expected[0],
                        "ok": ok, "problems": problems, "turns": len(transcript), "transcript": transcript})
    return {"model": model_name, "results": results, "times": times, "model_times": model_times, "m": m,
            "passed": sum(r["ok"] for r in results), "total": len(results)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="qwen2.5-coder:3b,qwen2.5-coder:7b,gemma4:e2b")
    ap.add_argument("--json")
    args = ap.parse_args()
    repo = Repo()
    runs = []
    for m in args.models.split(","):
        t0 = time.perf_counter()
        run = run_model(m.strip(), repo)
        run["wall"] = time.perf_counter() - t0
        runs.append(run)
        print(f"\n== {run['model']}: {run['passed']}/{run['total']} correct; "
              f"turn time avg {statistics.mean(run['times']):.2f}s, median {statistics.median(run['times']):.2f}s, "
              f"max {max(run['times']):.2f}s; turns {len(run['times'])}")
        for r in run["results"]:
            if not r["ok"]:
                print(f"   FAIL {r['request']!r} -> {r['expected']}: {r['problems']}")
                for u, b in r["transcript"]:
                    print(f"        > {u}\n          {b[:160].replace(chr(10), ' | ')}")
    print("\n| Model | Correct (final) | Avg turn | Median turn | Max turn | Avg model call | Valid JSON | "
          "Quantity read right (raw) | Top-ranked = right product | Model errors |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for run in runs:
        m = run["m"]
        js = (m["interpret_json"] + m["rank_json"]) / max(1, m["interpret_calls"] + m["rank_calls"])
        print(f"| {run['model']} | {run['passed']}/{run['total']} | "
              f"{statistics.mean(run['times']):.2f}s | {statistics.median(run['times']):.2f}s | "
              f"{max(run['times']):.2f}s | {statistics.mean(run['model_times']):.2f}s | {100 * js:.0f}% | "
              f"{m['qty_right']}/{m['qty_cases']} | {m['rank_top_right']}/{m['rank_cases']} | {m['failures']} |")
    if args.json:
        Path(args.json).write_text(json.dumps(runs, default=str, indent=1))


if __name__ == "__main__":
    main()
