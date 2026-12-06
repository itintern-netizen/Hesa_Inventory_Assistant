"""Noisy product names -> real catalog products, with EMBED_MODEL (gemini-embedding-2, from .env).

Only Gujarat and Madhya Pradesh catalog products (products with a stock lot in a GJ or MP warehouse)
are embedded. Vectors are built ahead of time, in batches and within rate limits, by
  .venv/bin/python app/build_product_embeddings.py
and cached in data/cache/product_vectors.json (keyed by model, dimension and a hash of each product's
text). The app never builds vectors itself.

What is sent to the model: product name, SKU and aliases only. Never stock, prices (floor or selling),
warehouses or officers.

At run time (app/agents/product_resolver.py):
  - Until the cache is complete for the configured model, nothing here is used (ready() is False) and
    the existing word matching (app/matcher.py) works alone.
  - When ready, the officer's product words are embedded (one call) and the nearest cached products
    are added as candidates. They are never picked silently: the resolver always shows them as a
    "Did you mean ...?" or a numbered list, as with any spelling-tolerant match.
  - Any error (no key, network, quota) -> no candidates from here; word matching still works.

Per the gemini-embedding-2 docs: no task_type; prompt prefixes instead ("task: search result |
query: ..." for queries, "title: ... | text: ..." for documents). Each document is its own
types.Content (a list of plain strings would be merged into one embedding).
"""
import hashlib
import json
import logging
import math
import threading
from pathlib import Path

import config

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache" / "product_vectors.json"
DIM = 768                       # documented sizes: 768, 1536, 3072
STATES = ("Gujarat", "Madhya Pradesh")

log = logging.getLogger("product_vectors")
_lock = threading.Lock()
_mem = None                     # (mtime, cache dict)


def doc_text(p):
    aliases = (p.get("aliases") or "").strip()
    also = f" Also called: {aliases}." if aliases else ""
    return f"title: {p['name']} | text: {p['name']}. SKU {p['sku_code']}.{also}"


def query_text(words):
    return f"task: search result | query: {words}"


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def normalise(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def load_cache():
    """The cache file as a dict, or None. Re-read only when the file changes."""
    global _mem
    try:
        mtime = CACHE.stat().st_mtime
    except OSError:
        return None
    with _lock:
        if _mem and _mem[0] == mtime:
            return _mem[1]
        try:
            data = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        _mem = (mtime, data)
        return data


def save_cache(data):
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(CACHE)


def ready():
    """True only when the builder finished for the configured model and dimension."""
    c = load_cache()
    return bool(c and c.get("complete") and c.get("model") == config.gemini().embed_model
                and c.get("dim") == DIM and c.get("items"))


def embed_documents(texts):
    """One API call for a batch of documents -> normalised vectors (builder only)."""
    import gemini
    from google.genai import types
    resp = gemini.client().models.embed_content(
        model=config.gemini().embed_model,
        contents=[types.Content(parts=[types.Part(text=t)]) for t in texts],
        config=types.EmbedContentConfig(output_dimensionality=DIM))
    vecs = [list(e.values) for e in resp.embeddings]
    if len(vecs) != len(texts):
        raise RuntimeError(f"expected {len(texts)} embeddings, got {len(vecs)}")
    return [normalise(v) for v in vecs]


_query_cache = {}               # words -> vector (the same words again cost no call)


def _embed_query(words):
    key = " ".join(words.lower().split())
    if key in _query_cache:
        return _query_cache[key]
    v = _embed_query_call(words)
    if len(_query_cache) > 256:
        _query_cache.clear()
    _query_cache[key] = v
    return v


def _embed_query_call(words):
    import gemini
    from google.genai import types
    resp = gemini.client().models.embed_content(
        model=config.gemini().embed_model,
        contents=[types.Content(parts=[types.Part(text=query_text(words))])],
        config=types.EmbedContentConfig(output_dimensionality=DIM))
    return normalise(list(resp.embeddings[0].values))


def min_score():
    try:
        return float(config.setting("EMBED_MIN_SCORE") or 0.6)
    except ValueError:
        return 0.6


def nearest(words, index, limit=5):
    """-> [(score, product)] from `index` (app.usp_product_search_index rows), best first.
    Only products whose cached text still matches the database; [] when not ready or on any error."""
    if not words or not ready():
        return []
    cache = load_cache()
    items = cache["items"]
    usable = [p for p in index
              if (it := items.get(str(p["product_id"]))) and it.get("hash") == text_hash(doc_text(p))]
    if not usable:
        return []
    try:
        qv = _embed_query(words[:200])
    except Exception as e:                     # no key, network, quota: word matching still works
        log.warning("product embedding search skipped: %s", type(e).__name__)
        return []
    floor = min_score()
    scored = []
    for p in usable:
        v = items[str(p["product_id"])]["vector"]
        s = sum(a * b for a, b in zip(qv, v))
        if s >= floor:
            scored.append((round(s, 4), p))
    scored.sort(key=lambda x: -x[0])
    return scored[:limit]
