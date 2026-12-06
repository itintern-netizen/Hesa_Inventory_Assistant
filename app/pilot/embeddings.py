"""Fuzzy SKU search with EMBED_MODEL (default gemini-embedding-2).

SKU embeddings are made once and cached in app/pilot/cache/sku_embeddings.json, keyed by model,
dimension and a hash of each SKU's text; only new or changed SKUs are embedded again.
Build ahead of time with: .venv/bin/python app/pilot/build_embeddings.py (needs GEMINI_API_KEY).

Per the current docs for gemini-embedding-2: no task_type; use prompt prefixes instead
("task: search result | query: ..." for queries, "title: ... | text: ..." for documents). A list of
plain strings would be merged into ONE embedding, so each SKU is sent as its own types.Content.
Truncated outputs are normalised by the model; we normalise again anyway for cosine similarity.

If embeddings cannot be used (no key, API error), search falls back to a plain word match and
says so ("method": "lexical"), so the result is never presented as an embedding match.
"""
import difflib
import hashlib
import json
import math
import re
import threading
from pathlib import Path

import config
import gemini
from pilot import db

CACHE = Path(__file__).resolve().parent / "cache" / "sku_embeddings.json"
DIM = 768                     # recommended sizes: 768, 1536, 3072
BATCH = 20
_lock = threading.Lock()
_mem = None


def doc_text(r):
    return (f"title: {r['name']} | text: {r['name']}. Brand {r['brand']}. Category {r['category']}. "
            f"Pack {r['pack']}. Also called: {r['aliases']}. SKU {r['sku']}.")


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _embed(texts):
    from google.genai import types
    model = config.gemini().embed_model
    out = []
    for i in range(0, len(texts), BATCH):
        chunk = texts[i:i + BATCH]
        resp = gemini.client().models.embed_content(
            model=model, contents=[types.Content(parts=[types.Part(text=t)]) for t in chunk],
            config=types.EmbedContentConfig(output_dimensionality=DIM))
        vecs = [e.values for e in resp.embeddings]
        if len(vecs) != len(chunk):
            raise RuntimeError(f"expected {len(chunk)} embeddings, got {len(vecs)}")
        out.extend(_norm(list(v)) for v in vecs)
    return out


def _load_cache():
    try:
        data = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return None
    return data


def skus():
    con = db.connect()
    try:
        return [dict(r) for r in con.execute("SELECT sku, name, brand, category, pack, unit, aliases FROM sku")]
    finally:
        con.close()


def build(force=False):
    """Embed the SKUs that are new or changed, and save the cache. Returns (embedded, total)."""
    global _mem
    model = config.gemini().embed_model
    with _lock:
        rows = skus()
        cache = None if force else _load_cache()
        if not cache or cache.get("model") != model or cache.get("dim") != DIM:
            cache = {"model": model, "dim": DIM, "items": {}}
        todo = [r for r in rows if cache["items"].get(r["sku"], {}).get("hash") != _hash(doc_text(r))]
        if todo:
            vecs = _embed([doc_text(r) for r in todo])
            for r, v in zip(todo, vecs):
                cache["items"][r["sku"]] = {"hash": _hash(doc_text(r)), "vector": [round(x, 6) for x in v]}
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = CACHE.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache))
            tmp.replace(CACHE)
        _mem = cache
        return len(todo), len(rows)


def cached_count():
    c = _mem or _load_cache()
    return len(c["items"]) if c and c.get("model") == config.gemini().embed_model else 0


def _vectors():
    """The cached vectors, building any that are missing (needs the key)."""
    global _mem
    model = config.gemini().embed_model
    rows = skus()
    c = _mem or _load_cache()
    fresh = c and c.get("model") == model and c.get("dim") == DIM and all(
        c["items"].get(r["sku"], {}).get("hash") == _hash(doc_text(r)) for r in rows)
    if not fresh:
        build()
        c = _mem
    _mem = c
    return rows, c["items"]


WORD = re.compile(r"[a-z0-9]+")


def _lexical(query, rows, limit):
    q = set(WORD.findall(query.lower()))
    scored = []
    for r in rows:
        words = set(WORD.findall(f"{r['name']} {r['brand']} {r['aliases']} {r['sku']}".lower()))
        overlap = len(q & words) / max(1, len(q))
        ratio = difflib.SequenceMatcher(None, query.lower(), r["name"].lower()).ratio()
        scored.append((0.7 * overlap + 0.3 * ratio, r))
    scored.sort(key=lambda x: -x[0])
    return [(round(s, 3), r) for s, r in scored[:limit]]


def search(query, limit=3):
    """-> (method, [(score, sku_row)]) best first. method: "exact", "embedding" or "lexical"."""
    rows = skus()
    q = query.strip()
    exact = [r for r in rows if q.upper() == r["sku"] or q.lower() == r["name"].lower()]
    if exact:
        return "exact", [(1.0, exact[0])]
    try:
        rows, items = _vectors()
        from google.genai import types
        resp = gemini.client().models.embed_content(
            model=config.gemini().embed_model,
            contents=[types.Content(parts=[types.Part(text=f"task: search result | query: {q}")])],
            config=types.EmbedContentConfig(output_dimensionality=DIM))
        qv = _norm(list(resp.embeddings[0].values))
        scored = sorted(((sum(a * b for a, b in zip(qv, items[r["sku"]]["vector"])), r) for r in rows
                         if r["sku"] in items), key=lambda x: -x[0])
        return "embedding", [(round(s, 3), r) for s, r in scored[:limit]]
    except Exception:
        return "lexical", _lexical(q, rows, limit)
