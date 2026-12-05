"""Build the product vectors for gemini-embedding-2 (EMBED_MODEL in .env) and cache them in
data/cache/product_vectors.json. Run it yourself; the app never builds vectors.

  .venv/bin/python app/build_product_embeddings.py --dry-run     # counts and time estimate, no API call
  .venv/bin/python app/build_product_embeddings.py               # build (needs GEMINI_API_KEY)
  .venv/bin/python app/build_product_embeddings.py --force       # rebuild every vector

Which products: those with a stock lot in a Gujarat or Madhya Pradesh warehouse (real catalog,
read-only SELECT). Text sent per product: name, SKU, aliases (exactly as app.usp_product_search_index
returns them). Nothing else: no stock, prices or warehouses.

Rate limits: one request per --batch products (default 20), at most --rpm requests a minute (default
20). A 429 or 5xx answer waits and retries (30 s, 60 s, 120 s ...; 6 tries). The cache is saved after
every batch, so a stopped run continues where it stopped. The app uses the vectors only once the
cache is marked complete; until then it uses the existing word matching.
"""
import argparse
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))

import config  # noqa: E402  (also puts db/ on the path)
import product_vectors as pv  # noqa: E402
from common import connect  # noqa: E402
from repo import Repo  # noqa: E402


def target_products():
    """Real GJ and MP catalog products, with the same text the app searches."""
    con = connect("admin")
    try:
        cur = con.cursor()
        placeholders = ", ".join(["%s"] * len(pv.STATES))
        cur.execute(f"""SELECT DISTINCT l.product_id FROM dbo.stock_lot l
                        JOIN dbo.warehouse w ON w.warehouse_id = l.warehouse_id
                        WHERE w.state IN ({placeholders})""", pv.STATES)
        ids = {r[0] for r in cur.fetchall()}
    finally:
        con.close()
    index = Repo().search_index()
    return [p for p in index if p["product_id"] in ids]


def is_retryable(e):
    text = f"{type(e).__name__} {e}".lower()
    return any(k in text for k in ("429", "resource_exhausted", "rate", "quota", "500", "502", "503", "504",
                                   "unavailable", "deadline", "timeout"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="count and estimate only; no API call")
    ap.add_argument("--force", action="store_true", help="re-embed every product")
    ap.add_argument("--batch", type=int, default=20, help="products per request (default 20, max 100)")
    ap.add_argument("--rpm", type=float, default=20, help="max requests per minute (default 20)")
    a = ap.parse_args()
    a.batch = max(1, min(a.batch, 100))
    model = config.gemini().embed_model

    products = target_products()
    cache = None if a.force else pv.load_cache()
    if not cache or cache.get("model") != model or cache.get("dim") != pv.DIM:
        cache = {"model": model, "dim": pv.DIM, "states": list(pv.STATES), "items": {}, "complete": False}
    wanted = {str(p["product_id"]) for p in products}
    for k in list(cache["items"]):          # products no longer in GJ/MP stock
        if k not in wanted:
            del cache["items"][k]
    todo = [p for p in products
            if cache["items"].get(str(p["product_id"]), {}).get("hash") != pv.text_hash(pv.doc_text(p))]
    batches = (len(todo) + a.batch - 1) // a.batch
    gap = 60.0 / a.rpm
    est = max(0.0, (batches - 1) * gap) + batches * 1.5
    print(f"Model {model}, {pv.DIM} dims. GJ+MP products: {len(products)}; to embed: {len(todo)} "
          f"in {batches} request(s) of up to {a.batch}; at most {a.rpm:g} requests/min.")
    print(f"Estimated time: about {est / 60:.1f} min (more if the API asks us to wait).")
    if a.dry_run:
        print("Dry run: nothing sent.")
        return
    import gemini
    if not gemini.key_set():
        raise SystemExit(gemini.KEY_MISSING_TEXT + ": add GEMINI_API_KEY to .env first.")

    cache["complete"] = False
    last = 0.0
    for b in range(batches):
        chunk = todo[b * a.batch:(b + 1) * a.batch]
        texts = [pv.doc_text(p) for p in chunk]
        wait, tries = 30, 0
        while True:
            sleep = gap - (time.monotonic() - last)
            if sleep > 0:
                time.sleep(sleep)
            last = time.monotonic()
            try:
                vecs = pv.embed_documents(texts)
                break
            except Exception as e:
                tries += 1
                if tries >= 6 or not is_retryable(e):
                    pv.save_cache(cache)
                    raise SystemExit(f"Stopped at request {b + 1}/{batches}: {type(e).__name__}. "
                                     "Progress is saved; run the command again to continue.")
                print(f"  request {b + 1}: {type(e).__name__}; waiting {wait} s, then retrying")
                time.sleep(wait)
                wait = min(wait * 2, 300)
        for p, t, v in zip(chunk, texts, vecs):
            cache["items"][str(p["product_id"])] = {"hash": pv.text_hash(t), "sku": p["sku_code"],
                                                    "vector": [round(x, 6) for x in v]}
        pv.save_cache(cache)
        print(f"  {b + 1}/{batches}: {min((b + 1) * a.batch, len(todo))} of {len(todo)} embedded")
    cache["complete"] = all(str(p["product_id"]) in cache["items"] for p in products)
    pv.save_cache(cache)
    print(f"Done. {len(cache['items'])} products cached in {pv.CACHE}; "
          f"{'ready: the app will use them' if cache['complete'] else 'NOT complete; run again'}.")


if __name__ == "__main__":
    main()
